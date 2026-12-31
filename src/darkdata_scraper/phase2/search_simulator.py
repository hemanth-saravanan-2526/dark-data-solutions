"""Dual-mode Search Discovery Audit & Offline Simulation Engine."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Callable
from urllib.parse import quote_plus, urljoin, urlparse

from darkdata_scraper.config import DiscoverySettings, OrchestratorConfig
from darkdata_scraper.discovery.listing_crawler import _extract_page_items, _extract_total_count
from darkdata_scraper.discovery.pdp_classifier import PdpClassifier, extract_product_id
from darkdata_scraper.orchestrator.client import OrchestratorClient
from darkdata_scraper.phase2.llm_client import Phase2LLMClient, call_phase2_json, resolve_brain_model
from darkdata_scraper.phase2.models import (
    AuditedProduct,
    CategorySchema,
    ProductSearchRef,
    SearchQueryResult,
    SearchResultRow,
    VerdictCode,
)

_TOKEN_RE = re.compile(r"[a-z0-9]+", re.I)
_STOPWORDS = frozenset({"the", "a", "an", "for", "with", "in", "on", "of", "and", "or", "to", "that", "fits"})
_GENDER_NOISE_TOKENS = frozenset({"men", "mens", "women", "womens", "unisex", "ladies", "girls", "boys"})

_QUERY_GEN_PROMPT = """You are designing a Shopper Search Discovery benchmark for an e-commerce Dark Data audit.
Given the CategorySchema (decision_attrs and their canonical allowed_values), `attribute_value_counts`, `observed_combinations`, and `product_subtypes`, generate 12 to 14 realistic shopper search queries covering BOTH:
- Short keywords (1–3 words targeting a single decision attribute or product need, e.g. "warm winter jacket", "small tote bag", "summer suit")
- Detailed queries (4–8 words combining 2+ attributes or negative constraints, e.g. "waterproof hooded jacket for minus 10", "jacket without hood", "tote bag that fits 13 inch laptop")

Return ONLY a valid JSON object:
{
  "queries": [
    {
      "id": "Q1",
      "attr": "Exact decision attribute name from decision_attrs, or 'Combination'",
      "q": "The realistic shopper search query string",
      "kind": "Short | Detailed",
      "required_criteria": {
        "<decision_attr_name>": ["Allowed value 1", "Allowed value 2"]
      },
      "excluded_criteria": {
        "<decision_attr_name>": ["Contradicting value"]
      },
      "subtype_filter": []
    }
  ]
}

Rules:
- Every attribute key in `required_criteria` and `excluded_criteria` MUST match a `name` in `decision_attrs`!
- Every value in `required_criteria` and `excluded_criteria` MUST come from that attribute's `allowed_values`!
- Write every query `q` the way a real shopper types into a search bar (e.g. "mower with 50 litre grass box", "40cm cordless lawnmower", "3 seater velvet sofa") — NEVER copy filter-range bucket strings or range dashes like "45–54L", "30-40cm", "100–140mm", en-dashes (–), or em-dashes (—). Keep `required_criteria` mapped to the matching canonical `allowed_values` bucket.
- Include at least 1 Short query per decision_attr (choosing values well-represented in `attribute_value_counts` whenever non-empty).
- Every Detailed Combination query MUST combine attribute values that actually co-occur in `observed_combinations` / `attribute_value_counts` (so the query matches >= 1 product in the audited sample rather than returning empty intersections), plus at least 1 negative-constraint query using `excluded_criteria` if applicable."""


_QUERY_RANGE_RE = re.compile(
    r"\b(\d+(?:\.\d+)?)\s*[-–—]\s*(\d+(?:\.\d+)?)\s*(litres?|liters?|l|ml|cm|mm|m|in(?:ch(?:es)?)?|\"|w|kw|v|kg|g|db|seater|seaters|ah|wh|ft)?\b",
    re.I,
)


def _sanitize_shopper_query(raw_q: str) -> str:
    """Convert filter-range bucket strings (e.g. '45–54L grass box') into natural shopper queries."""
    text = re.sub(r"\s+", " ", (raw_q or "")).strip()
    if not text:
        return text

    def _replace_range(m: re.Match[str]) -> str:
        low_s, high_s, unit = m.group(1), m.group(2), m.group(3) or ""
        try:
            low_f = float(low_s)
            high_f = float(high_s)
        except ValueError:
            return m.group(0)
        if low_f > high_f:
            low_f, high_f = high_f, low_f
        mid = (low_f + high_f) / 2.0
        if unit.lower() in {"seater", "seaters"}:
            num_str = str(int(low_f))
        elif abs(mid - round(mid)) < 0.05 or (high_f - low_f) >= 2:
            rounded = int(round(mid))
            # Snap clean multiples of 5 when spanning >= 8 (e.g. 45-54L -> 50L)
            if (high_f - low_f) >= 8 and rounded >= 10:
                rounded = int(round(rounded / 5.0) * 5)
            num_str = str(rounded)
        else:
            num_str = f"{mid:.1f}".rstrip("0").rstrip(".")
        if not unit:
            return num_str
        if unit.lower() in {"seater", "seaters", "litre", "litres", "liter", "liters"}:
            return f"{num_str} {unit}"
        return f"{num_str}{unit}"

    text = _QUERY_RANGE_RE.sub(_replace_range, text)
    text = re.sub(r"\s*[–—]\s*", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _detect_round_search_caps(
    live_entries: list[tuple[SearchQueryResult, list[str], int]],
    on_event: Callable[[str], None] | None = None,
) -> list[str]:
    """Detect suspiciously uniform round-number live search result counts (e.g. all = 50)."""
    warnings: list[str] = []
    if len(live_entries) < 3:
        return warnings
    counts = Counter(q.n_results for q, _, _ in live_entries if q.n_results >= 20 and q.n_results % 10 == 0)
    if not counts:
        return warnings
    top_cap, top_freq = counts.most_common(1)[0]
    if (top_freq / len(live_entries)) >= 0.80:
        msg = (
            f"Round-number search result cap: {top_freq}/{len(live_entries)} live queries "
            f"returned exactly {top_cap} results."
        )
        warnings.append(msg)
        if on_event is not None:
            on_event(f"[WARN] {msg}")
    return warnings


def _flag_search_capture_issues(
    results: list[SearchQueryResult],
    live_meta_by_id: dict[str, tuple[list[str], int]],
    on_event: Callable[[str], None] | None = None,
) -> list[SearchQueryResult]:
    """Flag failed live captures (#15) and >50% unconfirmed queries (#16)."""
    if not results:
        return results

    # 1. Detect identical result sets across >= 3 live queries (search parameter likely ignored)
    failed_identical_ids: set[str] = set()
    live_ids = [q.id for q in results if not q.simulated and q.id in live_meta_by_id]
    live_by_id = {q.id: q for q in results if not q.simulated}
    if len(live_ids) >= 3:
        for i, qid_a in enumerate(live_ids):
            urls_a = set(live_meta_by_id[qid_a][0][:5])
            if len(urls_a) < 2:
                continue
            cluster = {qid_a}
            n_a = live_by_id[qid_a].n_results
            for qid_b in live_ids[i + 1 :]:
                urls_b = set(live_meta_by_id[qid_b][0][:5])
                if len(urls_b) < 2:
                    continue
                jacc = len(urls_a & urls_b) / max(1, len(urls_a | urls_b))
                same_n = n_a > 0 and n_a == live_by_id[qid_b].n_results
                if jacc >= 0.70 or (same_n and jacc >= 0.50):
                    cluster.add(qid_b)
            if len(cluster) >= 3:
                failed_identical_ids.update(cluster)

    flagged_out: list[SearchQueryResult] = []
    for q in results:
        total_rows = len(q.rows)
        n_count = sum(1 for r in q.rows if r.verdict == "N")
        m_count = sum(1 for r in q.rows if r.verdict == "M")
        unconf_pct = int(round((n_count / total_rows) * 100.0)) if total_rows > 0 else 0

        status: str = "ok"
        warning: str | None = None

        if q.id in failed_identical_ids:
            status = "failed_capture"
            warning = "Live search returned identical results across different queries (search parameter likely ignored)"
        elif not q.simulated and q.id in live_meta_by_id:
            _, off_cat_count = live_meta_by_id[q.id]
            pilot_hits = sum(1 for r in q.rows if r.pilot_n is not None)
            if total_rows >= 5 and (off_cat_count / total_rows) >= 0.70 and m_count == 0 and pilot_hits == 0:
                status = "failed_capture"
                warning = "Live search returned off-category or generic fallback results"

        if status == "ok" and total_rows > 0 and (n_count / total_rows) > 0.50:
            status = "high_unconfirmed"
            warning = f"{n_count} of {total_rows} results unconfirmed ({unconf_pct}%) — match rate withheld"

        if status != "ok" and on_event is not None:
            on_event(f"[WARN] Search query '{q.q}' flagged ({status}): {warning}")

        flagged_out.append(
            q.model_copy(
                update={
                    "capture_status": status,
                    "capture_warning": warning,
                    "unconfirmed_pct": unconf_pct,
                }
            )
        )
    return flagged_out


def _tokenize(text: str, *, drop_stopwords: bool = True) -> list[str]:
    tokens = _TOKEN_RE.findall(text.lower())
    if drop_stopwords:
        return [t for t in tokens if t not in _STOPWORDS and len(t) > 1]
    return tokens


def _today_searchable_text(product: AuditedProduct, schema: CategorySchema) -> str:
    """Build text visible to a retailer's TODAY keyword + existing-filter search index (NO dark data)."""
    parts: list[str] = [
        product.name,
        product.brand,
        product.retailer_type or "",
        product.col or "",
    ]
    for attr_spec in schema.all_attrs:
        t_st = product.today.get(attr_spec.name)
        if t_st and t_st.st == "filter" and t_st.ev:
            parts.append(t_st.ev)
    return " ".join(parts)


def _norm_tokens(text: str) -> set[str]:
    return {t for t in _TOKEN_RE.findall(text.lower()) if len(t) > 1}


def _value_matches_candidates(actual_value: str, targets: list[str]) -> bool:
    act_low = actual_value.strip().lower()
    if not act_low:
        return False
    act_parts = {p.strip().lower() for p in re.split(r"[,;/]+", act_low) if p.strip()}
    for target in targets:
        t_low = target.strip().lower()
        if not t_low:
            continue
        if act_low == t_low or t_low in act_parts:
            return True
        if t_low in act_low or act_low in t_low:
            return True
    return False


def grade_product_against_query(
    product: AuditedProduct,
    query: SearchQueryResult,
) -> tuple[VerdictCode, str]:
    """
    Strictly grade whether a product satisfies a query's structured criteria.
    Returns ('M' | 'N' | 'W', reason_text).
    """
    if query.subtype_filter:
        sub_low = (product.subtype or "").lower()
        rt_low = (product.retailer_type or "").lower()
        allowed_subs = [s.lower() for s in query.subtype_filter]
        if not any(s in sub_low or s in rt_low for s in allowed_subs):
            return "W", f"Product subtype '{product.subtype}' does not match query target"

    for attr_name, excl_vals in query.excluded_criteria.items():
        if not excl_vals:
            continue
        a_st = product.after.get(attr_name)
        if a_st and not a_st.nba and not a_st.nap and a_st.v:
            if _value_matches_candidates(a_st.v, excl_vals):
                return "W", f"{attr_name} is '{a_st.v}' — contradicts query requirement"

    unconfirmed_reasons: list[str] = []
    match_evidences: list[str] = []
    for attr_name, req_vals in query.required_criteria.items():
        if not req_vals:
            continue
        a_st = product.after.get(attr_name)
        if a_st is None or a_st.nap:
            return "W", f"{attr_name} not applicable to {product.subtype}"
        if a_st.nba:
            t_ev = (product.today.get(attr_name).ev if product.today.get(attr_name) else "") or ""
            unconfirmed_reasons.append(
                f"{attr_name} not confirmed on page" + (f" ({t_ev})" if t_ev else "")
            )
            continue
        if _value_matches_candidates(a_st.v, req_vals):
            match_evidences.append(f"{attr_name}: {a_st.v}")
        else:
            return "W", f"{attr_name} is '{a_st.v}' (query needs {' / '.join(req_vals)})"

    if unconfirmed_reasons:
        return "N", "; ".join(unconfirmed_reasons)

    return "M", "; ".join(match_evidences) or "Confirmed across required attributes"


def _bm25_scores(docs_tokens: list[list[str]], query_tokens: list[str]) -> list[float]:
    if not docs_tokens or not query_tokens:
        return [0.0] * len(docs_tokens)
    n_docs = len(docs_tokens)
    avgdl = sum(len(d) for d in docs_tokens) / max(1, n_docs)
    df: Counter[str] = Counter()
    for d in docs_tokens:
        for tok in set(d):
            df[tok] += 1

    k1, b = 1.2, 0.75
    scores: list[float] = []
    for doc in docs_tokens:
        tf = Counter(doc)
        dl = len(doc) or 1
        sc = 0.0
        for qt in query_tokens:
            f = tf.get(qt, 0)
            if f == 0:
                # Soft prefix overlap for singular/plural variations
                f = sum(cnt for term, cnt in tf.items() if len(term) >= 4 and (term.startswith(qt) or qt.startswith(term)))
            if f > 0:
                idf = math.log(1.0 + (n_docs - df.get(qt, 0) + 0.5) / (df.get(qt, 0) + 0.5))
                denom = f + k1 * (1.0 - b + b * dl / max(1.0, avgdl))
                sc += idf * (f * (k1 + 1.0)) / denom
        scores.append(sc)
    return scores


def _is_found_by_today_search(
    product: AuditedProduct,
    query: SearchQueryResult,
    schema: CategorySchema,
) -> bool:
    """
    Determine whether a relevant product is genuinely findable by TODAY's lexical + filter index.

    Naive keyword search fails negated queries ('without ...'), ignores dark data buried in
    descriptions/specs, and relies on non-filter title/brand/colour tokens or active filter values.
    """
    if query.excluded_criteria:
        return False

    if query.required_criteria and all(
        (product.today.get(attr_name) is not None and product.today[attr_name].st == "filter")
        for attr_name in query.required_criteria
    ):
        return True

    cat_tokens = set(_tokenize(schema.category_name, drop_stopwords=True)) | _GENDER_NOISE_TOKENS
    cat_stems = {t.rstrip("s") for t in cat_tokens if len(t) > 2}
    spec_tokens = [
        t
        for t in _tokenize(query.q, drop_stopwords=True)
        if t not in cat_tokens and t.rstrip("s") not in cat_stems
    ]
    if not spec_tokens:
        return False

    today_tokens = set(_tokenize(_today_searchable_text(product, schema), drop_stopwords=True))
    for qt in spec_tokens:
        if qt in today_tokens:
            continue
        if any(
            (len(qt) >= 3 and tt.startswith(qt)) or (len(tt) >= 4 and qt.startswith(tt))
            for tt in today_tokens
        ):
            continue
        return False
    return True


def _summarize_top_rows_reason(rows: list[SearchResultRow]) -> str:
    """Summarize the dominant failure reason from a graded top-10 result list."""
    bad_whys = [r.why for r in rows if r.verdict != "M" and r.why]
    if not bad_whys:
        return "All top results confirmed"
    if len(bad_whys) == 1:
        return bad_whys[0]
    unconf = sum(1 for r in rows if r.verdict == "N")
    wrong = sum(1 for r in rows if r.verdict == "W")
    if wrong >= unconf:
        return next((r.why for r in rows if r.verdict == "W" and r.why), bad_whys[0])
    return next((r.why for r in rows if r.verdict == "N" and r.why), bad_whys[0])


def simulate_single_query(
    query: SearchQueryResult,
    products: list[AuditedProduct],
    schema: CategorySchema,
    total_catalog: int = 100,
) -> SearchQueryResult:
    """Run deterministic TODAY lexical index vs AFTER enriched index simulation on one query."""
    # Note: Naive keyword index keeps negation targets ("without hood" -> ["hood", "without"])
    q_tokens = _tokenize(query.q, drop_stopwords=True)
    docs = [_tokenize(_today_searchable_text(p, schema), drop_stopwords=True) for p in products]
    scores = _bm25_scores(docs, q_tokens)

    # Sort descending by TODAY lexical score, tie-break by inverse catalog rank (best sellers first)
    ranked_indices = sorted(
        range(len(products)),
        key=lambda idx: (-round(scores[idx], 6), products[idx].rank or products[idx].n),
    )

    rel_list: list[int] = []
    after_found_list: list[int] = []
    pos_map: dict[str, int | None] = {}
    top_rows: list[SearchResultRow] = []

    for rank_pos, idx in enumerate(ranked_indices, start=1):
        prod = products[idx]
        verdict, why = grade_product_against_query(prod, query)
        if verdict == "M":
            rel_list.append(prod.n)
            after_found_list.append(prod.n)
            if _is_found_by_today_search(prod, query, schema):
                pos_map[str(prod.n)] = rank_pos

        if len(top_rows) < 10 and (scores[idx] > 0.0 or len(top_rows) < min(5, len(products))):
            top_rows.append(
                SearchResultRow(
                    rank=len(top_rows) + 1,
                    product_name=f"{prod.brand} {prod.name}".strip() if prod.brand and prod.brand.lower() not in prod.name.lower() else prod.name,
                    verdict=verdict,
                    why=why,
                    pilot_n=prod.n,
                )
            )

    matched_count = sum(1 for s in scores if s > 0.0)
    scale = max(1.0, total_catalog / max(1, len(products)))
    est_results = max(matched_count, int(round(matched_count * scale)))
    summary_reason = _summarize_top_rows_reason(top_rows)

    return query.model_copy(
        update={
            "n_results": est_results,
            "rows": top_rows,
            "rel": rel_list,
            "pos": pos_map,
            "after_found": after_found_list,
            "reason": summary_reason,
            "simulated": True,
        }
    )


def _try_live_search_with_meta(
    query: SearchQueryResult,
    schema: CategorySchema,
    products: list[AuditedProduct],
    llm_client: Phase2LLMClient,
    orch_client: OrchestratorClient,
    run_id: str,
) -> tuple[SearchQueryResult, list[str], int] | None:
    """Attempt live site search via Orchestrator; return (result, top_urls, off_category_count) or None."""
    if not schema.search_url_template or "{q}" not in schema.search_url_template:
        return None
    from bs4 import BeautifulSoup

    search_url = schema.search_url_template.replace("{q}", quote_plus(query.q))
    res = orch_client.fetch_url(search_url, run_id=f"{run_id}-search")
    if not res.ok or not res.html_content:
        return None

    disc_settings = DiscoverySettings()
    classifier = PdpClassifier(search_url, disc_settings)
    rejected_dummy: list[Any] = []
    live_items, soup = _extract_page_items(
        res.html_content,
        search_url,
        1,
        classifier,
        disc_settings,
        rejected_dummy,
    )

    candidates: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for it in live_items:
        norm_u = it.url.split("#")[0]
        if norm_u in seen_urls:
            continue
        seen_urls.add(norm_u)
        pid = (it.product_id or extract_product_id(norm_u)).lower()
        candidates.append(
            {
                "title": (it.title or norm_u)[:140],
                "url": norm_u,
                "pid": pid,
            }
        )

    # Same-host fallback only if PdpClassifier yielded < 3 cards on an unusual URL layout
    if len(candidates) < 3:
        search_host = (urlparse(search_url).netloc or "").lower().removeprefix("www.")
        for a in soup.find_all("a", href=True):
            if a.find_parent(["nav", "header", "footer"]):
                continue
            raw_href = str(a["href"]).strip()
            if not raw_href or raw_href.startswith(("#", "javascript:", "mailto:", "tel:")):
                continue
            abs_u = urljoin(search_url, raw_href).split("#")[0]
            cand_host = (urlparse(abs_u).netloc or "").lower().removeprefix("www.")
            if not cand_host or (cand_host != search_host and not cand_host.endswith("." + search_host)):
                continue
            low_path = urlparse(abs_u).path.lower()
            if any(tok in low_path for tok in ("/search", "/cart", "/login", "/account", "/cookie", "/help")):
                continue
            txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True)).strip()
            if len(txt) < 8 or abs_u in seen_urls:
                continue
            seen_urls.add(abs_u)
            candidates.append(
                {
                    "title": txt[:140],
                    "url": abs_u,
                    "pid": extract_product_id(abs_u).lower(),
                }
            )
            if len(candidates) >= 24:
                break

    if len(candidates) < 3:
        return None

    sim = simulate_single_query(query, products, schema, total_catalog=max(len(products), 50))
    grade_resp = call_phase2_json(
        llm_client,
        (
            "Grade top-10 live e-commerce search results for a query as 'M' (Match), 'N' (Not confirmed), or 'W' (Wrong). "
            "Set 'off_category': true when the product belongs to an unrelated category. "
            "Return ONLY JSON: {\"rows\": [{\"rank\": 1, \"product_name\": \"...\", \"verdict\": \"M|N|W\", \"why\": \"...\", \"off_category\": false}]}"
        ),
        {
            "category": schema.category_name,
            "query": query.q,
            "required_criteria": query.required_criteria,
            "excluded_criteria": query.excluded_criteria,
            "candidates": [{"title": c["title"], "url": c["url"]} for c in candidates[:10]],
        },
        step_key="search_stress_test",
        operation=f"search_result_grading_{query.id}",
    )

    pilot_by_id = {extract_product_id(p.url).lower(): p.n for p in products}
    pilot_by_slug = {
        p.url.split("#")[0].split("?")[0].rstrip("/").split("/")[-1].lower(): p.n
        for p in products
    }
    products_by_n = {p.n: p for p in products}

    live_pos_map: dict[str, int] = {}
    cand_pilot_by_rank: dict[int, int | None] = {}
    for rank_idx, cand in enumerate(candidates[:72], start=1):
        slug = cand["url"].split("#")[0].split("?")[0].rstrip("/").split("/")[-1].lower()
        p_n = pilot_by_id.get(cand["pid"]) or pilot_by_slug.get(slug)
        cand_pilot_by_rank[rank_idx] = p_n
        if p_n is not None and str(p_n) not in live_pos_map:
            live_pos_map[str(p_n)] = rank_idx

    rows: list[SearchResultRow] = []
    off_category_count = 0
    for idx, r in enumerate(grade_resp.get("rows") or [], start=1):
        if not isinstance(r, dict):
            continue
        v = str(r.get("verdict") or "N").strip().upper()
        if v not in {"M", "N", "W"}:
            v = "N"
        why_txt = str(r.get("why") or "")
        if bool(r.get("off_category")):
            off_category_count += 1
        row_rank = int(r.get("rank") or idx)
        pilot_n = cand_pilot_by_rank.get(row_rank)
        # Ground-truth override: use full audited PDP specs instead of title-only guessing (#16)
        if pilot_n is not None and pilot_n in products_by_n:
            gt_v, gt_why = grade_product_against_query(products_by_n[pilot_n], query)
            v = gt_v
            why_txt = gt_why
        rows.append(
            SearchResultRow(
                rank=row_rank,
                product_name=str(r.get("product_name") or (candidates[idx - 1]["title"] if idx - 1 < len(candidates) else ""))[:140],
                verdict=v,  # type: ignore[arg-type]
                why=why_txt,
                pilot_n=pilot_n,
            )
        )
    if not rows:
        return None

    merged_pos: dict[str, int | None] = dict(sim.pos)
    for k, v in live_pos_map.items():
        merged_pos[k] = v

    live_total = _extract_total_count(soup, min_count=max(2, len(candidates))) or max(len(candidates), sim.n_results)
    live_reason = _summarize_top_rows_reason(rows[:10])

    result_obj = sim.model_copy(
        update={
            "n_results": live_total,
            "rows": rows[:10],
            "pos": merged_pos,
            "reason": live_reason,
            "simulated": False,
        }
    )
    return result_obj, [c["url"] for c in candidates[:10]], off_category_count


def _try_live_search_for_query(
    query: SearchQueryResult,
    schema: CategorySchema,
    products: list[AuditedProduct],
    llm_client: Phase2LLMClient,
    orch_client: OrchestratorClient,
    run_id: str,
) -> SearchQueryResult | None:
    """Backward-compatible wrapper returning SearchQueryResult or None."""
    out = _try_live_search_with_meta(query, schema, products, llm_client, orch_client, run_id)
    return out[0] if out is not None else None


def generate_and_run_search_audit(
    schema: CategorySchema,
    audited_products: list[AuditedProduct],
    llm_client: Phase2LLMClient,
    *,
    search_mode: str = "simulated",
    total_catalog: int = 100,
    run_id: str = "phase2-search",
    on_event: Callable[[str], None] | None = None,
) -> tuple[list[SearchQueryResult], str]:
    """Generate dynamic shopper queries and run offline simulation (plus optional live search)."""
    if on_event:
        on_event("Generating category-specific shopper search queries...")

    subtypes = sorted({p.subtype for p in audited_products if p.subtype})
    attr_value_counts: dict[str, dict[str, int]] = {
        a.name: {} for a in schema.decision_attrs
    }
    combo_counts: Counter[tuple[tuple[str, str], ...]] = Counter()
    for prod in audited_products:
        pairs: list[tuple[str, str]] = []
        for a in schema.decision_attrs:
            st = prod.after.get(a.name)
            if st and not st.nba and not st.nap and st.v and st.v not in {"Need brand approval", "Not applicable"}:
                parts = [v.strip() for v in st.v.split(",") if v.strip()] if a.multi_value else [st.v.strip()]
                for part in parts:
                    attr_value_counts[a.name][part] = attr_value_counts[a.name].get(part, 0) + 1
                if parts:
                    pairs.append((a.name, parts[0]))
        if len(pairs) >= 2:
            combo_counts[tuple(pairs[:3])] += 1
    observed_combos = [
        {"attributes": dict(k), "count": cnt}
        for k, cnt in combo_counts.most_common(12)
    ]
    raw = call_phase2_json(
        llm_client,
        _QUERY_GEN_PROMPT,
        {
            "retailer_name": schema.retailer_name,
            "category_name": schema.category_name,
            "decision_attrs": [a.model_dump() for a in schema.decision_attrs],
            "product_subtypes": subtypes,
            "attribute_value_counts": attr_value_counts,
            "observed_combinations": observed_combos,
        },
        step_key="search_stress_test",
        operation="search_query_generation",
        model_override=resolve_brain_model(llm_client),
    )

    valid_attr_names = {a.name for a in schema.decision_attrs}
    generated: list[SearchQueryResult] = []
    for idx, item in enumerate(raw.get("queries") or [], start=1):
        if not isinstance(item, dict) or not item.get("q"):
            continue
        attr_lbl = str(item.get("attr") or "Combination").strip()
        if attr_lbl not in valid_attr_names and attr_lbl != "Combination":
            attr_lbl = "Combination"
        kind_raw = str(item.get("kind") or "Short").strip().lower()
        kind = "Detailed" if "det" in kind_raw else "Short"
        req_clean = {
            str(k): [str(v) for v in vs]
            for k, vs in (item.get("required_criteria") or {}).items()
            if str(k) in valid_attr_names and isinstance(vs, list) and vs
        }
        excl_clean = {
            str(k): [str(v) for v in vs]
            for k, vs in (item.get("excluded_criteria") or {}).items()
            if str(k) in valid_attr_names and isinstance(vs, list) and vs
        }
        if not req_clean and not excl_clean:
            continue
        generated.append(
            SearchQueryResult(
                id=str(item.get("id") or f"Q{idx}"),
                attr=attr_lbl,
                q=_sanitize_shopper_query(str(item["q"]).strip()),
                kind=kind,  # type: ignore[arg-type]
                required_criteria=req_clean,
                excluded_criteria=excl_clean,
                subtype_filter=[str(s) for s in (item.get("subtype_filter") or []) if str(s).strip()],
            )
        )

    # Guarantee at least one fallback query per decision attribute if model returned sparse set
    if not generated:
        for idx, spec in enumerate(schema.decision_attrs, start=1):
            val = spec.allowed_values[0] if spec.allowed_values else "Confirmed"
            generated.append(
                SearchQueryResult(
                    id=f"Q{idx}",
                    attr=spec.name,
                    q=f"{val.lower()} {schema.category_name.lower()}",
                    kind="Short",
                    required_criteria={spec.name: [val]},
                )
            )

    if on_event:
        mode_lbl = "Live Site Search + Simulator fallback" if search_mode == "live" else "Offline Dual-Index Simulator"
        on_event(f"Running search audit across {len(generated)} queries ({mode_lbl})...")

    orch_client = OrchestratorClient(OrchestratorConfig()) if search_mode == "live" else None
    results: list[SearchQueryResult] = []
    live_entries: list[tuple[SearchQueryResult, list[str], int]] = []
    live_meta_by_id: dict[str, tuple[list[str], int]] = {}
    live_hits = 0
    sim_hits = 0

    for q_obj in generated:
        live_out = None
        if orch_client is not None:
            try:
                live_out = _try_live_search_with_meta(
                    q_obj, schema, audited_products, llm_client, orch_client, run_id
                )
            except Exception:
                live_out = None
        if live_out is not None:
            live_res, top_urls, off_cat_cnt = live_out
            results.append(live_res)
            live_entries.append((live_res, top_urls, off_cat_cnt))
            live_meta_by_id[live_res.id] = (top_urls, off_cat_cnt)
            live_hits += 1
        else:
            results.append(simulate_single_query(q_obj, audited_products, schema, total_catalog=total_catalog))
            sim_hits += 1

    # Detect round-number live search caps (#2) — backend log warning only
    _detect_round_search_caps(live_entries, on_event=on_event)
    # Flag failed captures (#15) and >50% unconfirmed queries (#16)
    results = _flag_search_capture_issues(results, live_meta_by_id, on_event=on_event)

    # Populate per-product cross-links (product.sr)
    for prod in audited_products:
        prod.sr = []
        p_key = str(prod.n)
        for q_res in results:
            is_rel = prod.n in q_res.rel
            pos_val = q_res.pos.get(p_key)
            if is_rel or pos_val is not None:
                prod.sr.append(
                    ProductSearchRef(
                        id=q_res.id,
                        q=q_res.q,
                        attr=q_res.attr,
                        rel=is_rel,
                        pos=pos_val,
                        after_found=(prod.n in q_res.after_found),
                    )
                )

    actual_mode = "live" if (live_hits > 0 and sim_hits == 0) else ("hybrid" if live_hits > 0 else "simulated")
    return results, actual_mode
