"""Batched BEFORE product audit, contradiction detection, and grounded AFTER enrichment."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Callable

from darkdata_scraper.extraction.brand_utils import resolve_product_brand, strip_site_suffix
from darkdata_scraper.phase2.llm_client import Phase2LLMClient, call_phase2_json
from darkdata_scraper.phase2.models import (
    AfterAttributeState,
    AuditedProduct,
    BrandApprovalItem,
    CategorySchema,
    TodayAttributeState,
)
from darkdata_scraper.phase2.qa_validator import is_internal_schema_note

_ALLOWED_TODAY_ST = frozenset({"filter", "page", "name", "na", "nap"})

_ELECTRIC_ATTR_RE = re.compile(
    r"\b(?:battery|watt|wh\b|volt|ah\b|amp|charging|charge\s*time|motor|assist|e-?bike|cordless|run\s*time|range\s+per\s+charge)\b",
    re.I,
)
_ELECTRIC_PRODUCT_RE = re.compile(
    r"\b(?:electric|e-?bike|e-?mtb|pedelec|ebike|cordless|lithium|li-?ion|battery|batteries|charger|charging|mah|\d+\s*wh|\d+\s*v\b|brushless|motorised|motorized|hub\s+motor|mid-?drive)\b",
    re.I,
)
_NON_ELECTRIC_PRODUCT_RE = re.compile(
    r"\b(?:non-?electric|mechanical|manual|push\s+mower|hand\s+push|petrol|gasoline|2-?stroke|4-?stroke|corded|mains[\s-]powered)\b",
    re.I,
)
_CONFLICT_WORD_RE = re.compile(r"\b(?:conflict|contradict|mismatch|wrong|disagree|versus|\bvs\.?\b)\b", re.I)

_AUDIT_SYSTEM_PROMPT = """You are auditing e-commerce Product Detail Pages (PDPs) for Dark Data.
You will receive a CategorySchema (existing `filter_attrs` and target `decision_attrs` with allowed canonical values), Page-1 `listing_filters`, and a batch of scraped products.

Return ONLY a valid JSON object matching this schema. For EACH product in the batch, return an entry in `"products"` matched by `"n"`:
{
  "products": [
    {
      "n": 1,
      "subtype": "Canonical concise 1-3 word plural category subtype (e.g. 'Ankle boots', 'Knee-high boots', 'Puffer & Down', 'Tote bags' — NEVER full sentences, conflict descriptions, or extra adjectives)",
      "today": {
        "<attr_name>": {
          "st": "filter | page | name | na | nap",
          "ev": "Verbatim filter value, spec key/value, bullet, or description quote from the PDP (empty string if na)"
        }
      },
      "after": {
        "<attr_name>": {
          "v": "Clean canonical value from allowed_values (or comma-joined if multi_value). For filter_attrs keep filter value or enriched value. For silent/contradictory decision_attrs MUST be 'Need brand approval'. If st=='nap', MUST be 'Not applicable'.",
          "status": "Added | Derived | Clarified | Unchanged | In review | Need brand approval | Not applicable",
          "src": "Concise provenance (e.g. 'Shopper filter', 'Description', 'Composition panel', 'Derived from dimensions', 'Name vs description · conflict flagged', 'Only generic text; brand to confirm', 'Not applicable')",
          "ev": "Exact evidence string from the PDP justifying this value",
          "conf": 0.95,
          "nba": false,
          "nap": false
        }
      },
      "issues": ["Concise contradiction or data quality issue found on this PDP (empty list if clean)"],
      "fixes": [["Field", "Concrete fix or correction note, e.g. 'Product type should be Suit jacket'"]]
    }
  ],
  "listing_issues": ["Optional retailer-site catalog/listing problems noticed across this batch (NEVER schema/taxonomy notes)"],
  "schema_notes": ["Optional internal audit-schema/taxonomy observations (kept internal, never shown to client)"]
}

STRICT GROUNDING RULES (NEVER HALLUCINATE):
1. Provide entries in BOTH `today` and `after` for EVERY attribute in `filter_attrs` AND `decision_attrs`.
2. Never invent a value that is not stated or directly derivable from the scraped PDP text/specs/measurements. When a decision attribute is silent or contradictory (`st == "na"` with no derivable rule), set `nba: true`, `v: "Need brand approval"`, `status: "Need brand approval"`, `conf: null`.
3. If an attribute's `applicability_note` excludes this product's subtype or power/propulsion type (e.g. laptop fit on a clutch, battery capacity on a non-electric/mechanical bike, engine size on an electric mower), set `today[attr].st = "nap"`, `after[attr].nap = true`, `after[attr].nba = false`, `after[attr].v = "Not applicable"`.
4. If a filter value carries zero information (flagged in zero_info_specs, e.g., same dummy string across >80% of items), mark `today[attr].st = "page"` or `"na"` rather than `"filter"`.
5. Keep `ev` short, factual, and verbatim from the PDP.
6. For EVERY attribute in `filter_attrs` (which already exists as a storefront filter on the category page), whenever the product has a known value (and it is not listed in `zero_info_specs`), you MUST set `today[attr].st = "filter"` rather than `"page"` or `"name"`.
7. Determine `"subtype"` strictly from the product's primary identity in `product_name`/title and main description — NEVER from an included accessory (e.g., "includes battery charger" does NOT make a lawnmower "Battery chargers") or a mis-tagged `retailer_product_type`/breadcrumb. If `retailer_product_type` clearly contradicts `product_name`, assign the true subtype from `product_name` and record the mismatch in both `"issues"` and `"fixes"`.
8. NEVER use a third-party marketplace seller name (see `seller_names`) as the product brand.
9. In `listing_issues`, report ONLY real problems on the retailer's website (wrong category items, missing specs, contradictory text). Put any notes about allowed values, supplied lists, or taxonomy limitations strictly in `schema_notes`."""


def _detect_zero_info_specs(products: list[dict[str, Any]]) -> list[str]:
    """Identify spec key=value strings repeated identically on >80% of items."""
    if len(products) < 5:
        return []
    counts: Counter[str] = Counter()
    for p in products:
        seen_on_p = set(p.get("kv_pairs") or [])
        for pair in seen_on_p:
            counts[pair] += 1
    threshold = int(len(products) * 0.8)
    return [pair for pair, c in counts.items() if c >= threshold and "=" in pair]


def _compact_product_for_audit(p: dict[str, Any], n: int) -> dict[str, Any]:
    dd = p.get("dark_data") or {}
    return {
        "n": n,
        "rank": p.get("rank") or n,
        "segment": p.get("segment") or "Long tail",
        "brand": p.get("brand") or "",
        "seller_names": (dd.get("seller_names") or [])[:5],
        "product_name": p.get("product_name") or p.get("title") or "",
        "retailer_product_type": p.get("retailer_product_type") or "",
        "price": p.get("price"),
        "colour": p.get("colour") or "",
        "available_colours": (p.get("available_colours") or [])[:8],
        "sizes": (p.get("sizes") or [])[:12],
        "breadcrumbs": (p.get("breadcrumbs") or [])[:5],
        "kv_pairs": (p.get("kv_pairs") or [])[:25],
        "composition": p.get("composition") or {},
        "measurements": (p.get("measurements") or [])[:6],
        "fit_and_sizing_notes": (p.get("fit_and_sizing_notes") or [])[:4],
        "duplicate_spec_keys": p.get("duplicate_spec_keys") or {},
        "bullets": (dd.get("product_bullets") or [])[:10],
        "description": (p.get("description") or dd.get("description_text") or "")[:700],
        "extracted_evidence_fields": {
            k: v
            for k, v in (p.get("extracted_fields") or {}).items()
            if k.endswith("_evidence") and v
        },
    }


def _default_today(attr_name: str, p_raw: dict[str, Any], is_filter_group: bool) -> TodayAttributeState:
    low = attr_name.lower()
    if low == "brand" and p_raw.get("brand"):
        return TodayAttributeState(st="filter" if is_filter_group else "page", ev=str(p_raw["brand"]))
    if low in {"colour", "color"} and (p_raw.get("colour") or p_raw.get("available_colours")):
        val = p_raw.get("colour") or ", ".join(p_raw.get("available_colours") or [])
        return TodayAttributeState(st="filter" if is_filter_group else "page", ev=str(val))
    if low == "size" and p_raw.get("sizes"):
        return TodayAttributeState(st="filter" if is_filter_group else "page", ev=", ".join(p_raw["sizes"][:8]))
    return TodayAttributeState(st="na", ev="")


def _default_after(attr_name: str, today_state: TodayAttributeState, is_filter_group: bool) -> AfterAttributeState:
    if today_state.st == "nap":
        return AfterAttributeState(
            v="Not applicable",
            status="Not applicable",
            src="Not applicable",
            ev=today_state.ev,
            conf=1.0,
            nba=False,
            nap=True,
        )
    if is_filter_group and today_state.st == "filter" and today_state.ev:
        return AfterAttributeState(
            v=today_state.ev,
            status="Unchanged",
            src="Shopper filter",
            ev=today_state.ev,
            conf=1.0,
            nba=False,
            nap=False,
        )
    return AfterAttributeState(
        v="Need brand approval",
        status="Need brand approval",
        src="Not stated on page",
        ev=today_state.ev,
        conf=None,
        nba=True,
        nap=False,
    )


def _resolve_filter_value(
    attr_name: str,
    today_ev: str,
    after_v: str,
    p_raw: dict[str, Any] | None = None,
    sizes: list[str] | None = None,
    brand: str | None = None,
    col: str | None = None,
    retailer_type: str | None = None,
    price: Any = None,
) -> str:
    """Resolve a concrete storefront filter value from PDP evidence or structured product fields."""
    if today_ev.strip():
        return today_ev.strip()
    low = attr_name.lower()
    if low == "brand":
        val = (p_raw.get("brand") if p_raw else None) or brand
        if val:
            return str(val).strip()
    if low in {"colour", "color"}:
        val = (
            (p_raw.get("colour") if p_raw else None)
            or (", ".join(p_raw.get("available_colours") or []) if p_raw and p_raw.get("available_colours") else None)
            or col
        )
        if val:
            return str(val).strip()
    if "size" in low:
        sz_list = (p_raw.get("sizes") if p_raw else None) or sizes or []
        if sz_list:
            return ", ".join(str(s) for s in sz_list[:8]).strip()
    if "product type" in low or low in {"type", "category"}:
        rt = (p_raw.get("retailer_product_type") if p_raw else None) or retailer_type
        if rt:
            return str(rt).strip()
    if low == "price":
        pr = (p_raw.get("price") if p_raw else None) if p_raw and p_raw.get("price") is not None else price
        if pr is not None and str(pr).strip():
            return str(pr).strip()
    if after_v and after_v.strip().lower() not in {"need brand approval", "not applicable"}:
        return after_v.strip()
    return ""


def normalize_filter_attr_pair(
    attr_name: str,
    today_state: TodayAttributeState,
    after_state: AfterAttributeState,
    *,
    p_raw: dict[str, Any] | None = None,
    sizes: list[str] | None = None,
    brand: str | None = None,
    col: str | None = None,
    retailer_type: str | None = None,
    price: Any = None,
    zero_info_keys: set[str] | None = None,
) -> tuple[TodayAttributeState, AfterAttributeState]:
    """Deterministically promote confirmed storefront filter_attrs with values to st='filter'."""
    if today_state.st == "nap" or after_state.nap:
        return today_state, after_state
    if zero_info_keys and attr_name.lower() in zero_info_keys:
        return today_state, after_state

    resolved_ev = _resolve_filter_value(
        attr_name,
        today_state.ev,
        after_state.v,
        p_raw=p_raw,
        sizes=sizes,
        brand=brand,
        col=col,
        retailer_type=retailer_type,
        price=price,
    )
    if not resolved_ev:
        return today_state, after_state

    norm_today = TodayAttributeState(st="filter", ev=resolved_ev)
    if after_state.nba or not after_state.v or after_state.v.lower() == "need brand approval":
        norm_after = AfterAttributeState(
            v=resolved_ev,
            status="Unchanged",
            src="Shopper filter",
            ev=resolved_ev,
            conf=1.0,
            nba=False,
            nap=False,
        )
    else:
        norm_after = after_state
    return norm_today, norm_after


def _should_force_not_applicable(
    attr_spec: Any,
    prod_text_blob: str,
    title_blob: str,
    after_map: dict[str, AfterAttributeState],
) -> bool:
    """Deterministically catch N/A attributes erroneously queued for review (e.g. battery on mechanical bikes)."""
    attr_label = f"{attr_spec.name} {attr_spec.label} {attr_spec.applicability_note or ''}"
    if _ELECTRIC_ATTR_RE.search(attr_label):
        # Check explicit propulsion/power decision attributes first
        for k, st in after_map.items():
            if any(tok in k.lower() for tok in ("power", "propulsion", "fuel", "assist", "motor", "drive")):
                if st and not st.nba and not st.nap and _NON_ELECTRIC_PRODUCT_RE.search(st.v):
                    if not _ELECTRIC_PRODUCT_RE.search(title_blob):
                        return True
        if _NON_ELECTRIC_PRODUCT_RE.search(title_blob) and not _ELECTRIC_PRODUCT_RE.search(title_blob):
            return True
        # If the applicability note explicitly says electric/e-bike only and product lacks electric signals
        note = (attr_spec.applicability_note or "").lower()
        if ("only" in note or "e-bike" in note or "electric" in note or "cordless" in note) and not _ELECTRIC_PRODUCT_RE.search(prod_text_blob):
            return True
    return False


def audit_and_enrich_products(
    schema: CategorySchema,
    raw_products: list[dict[str, Any]],
    listing_filters: list[dict[str, Any]],
    llm_client: Phase2LLMClient,
    *,
    batch_size: int = 4,
    on_event: Callable[[str], None] | None = None,
    schema_notes_out: list[str] | None = None,
) -> tuple[list[AuditedProduct], list[BrandApprovalItem], list[str]]:
    """Run deterministic contradiction checks + batched LLM audit & enrichment."""
    zero_info = _detect_zero_info_specs(raw_products)
    zero_info_keys = {pair.split("=", 1)[0].strip().lower() for pair in zero_info if "=" in pair}
    filter_summary = [
        {"name": f.get("name"), "options": (f.get("options") or [])[:15]}
        for f in listing_filters
    ]
    known_filter_brands: list[str] = []
    for f in listing_filters:
        fn = str(f.get("name") or "").lower()
        if any(tok in fn for tok in ("brand", "marke", "marca", "marque", "merk")):
            for opt in f.get("options") or []:
                s = str(opt).strip()
                if len(s) >= 2:
                    known_filter_brands.append(s)

    schema_dict = {
        "retailer_name": schema.retailer_name,
        "category_name": schema.category_name,
        "filter_attrs": [a.model_dump() for a in schema.filter_attrs],
        "decision_attrs": [a.model_dump() for a in schema.decision_attrs],
    }

    audited_by_n: dict[int, dict[str, Any]] = {}
    listing_issues: list[str] = []
    internal_schema_notes: list[str] = []
    total_batches = (len(raw_products) + batch_size - 1) // batch_size

    for b_idx, start in enumerate(range(0, len(raw_products), batch_size), start=1):
        chunk = raw_products[start : start + batch_size]
        if on_event:
            on_event(f"Auditing & enriching products batch {b_idx}/{total_batches} ({len(chunk)} items)...")
        compact_batch = [
            _compact_product_for_audit(p, start + idx + 1)
            for idx, p in enumerate(chunk)
        ]
        resp = call_phase2_json(
            llm_client,
            _AUDIT_SYSTEM_PROMPT,
            {
                "schema": schema_dict,
                "listing_filters": filter_summary,
                "zero_info_specs": zero_info,
                "products": compact_batch,
            },
            step_key="enrichment",
            operation=f"product_audit_enrich_batch_{b_idx}",
        )
        for item in resp.get("products") or []:
            if isinstance(item, dict) and item.get("n") is not None:
                try:
                    audited_by_n[int(item["n"])] = item
                except (TypeError, ValueError):
                    continue
        for sn in resp.get("schema_notes") or []:
            sn_str = str(sn).strip()
            if sn_str and sn_str not in internal_schema_notes:
                internal_schema_notes.append(sn_str)
        for li in resp.get("listing_issues") or []:
            li_str = str(li).strip()
            if not li_str:
                continue
            if is_internal_schema_note(li_str):
                if li_str not in internal_schema_notes:
                    internal_schema_notes.append(li_str)
            elif li_str not in listing_issues:
                listing_issues.append(li_str)

    audited_products: list[AuditedProduct] = []
    approval_queue: list[BrandApprovalItem] = []

    for idx, p_raw in enumerate(raw_products):
        n = idx + 1
        llm_item = audited_by_n.get(n, {})
        raw_today = llm_item.get("today") or {}
        raw_after = llm_item.get("after") or {}

        today_map: dict[str, TodayAttributeState] = {}
        after_map: dict[str, AfterAttributeState] = {}

        for attr_spec in schema.all_attrs:
            aname = attr_spec.name
            is_filt = attr_spec.group == "filter"

            t_raw = raw_today.get(aname) if isinstance(raw_today, dict) else None
            if isinstance(t_raw, dict):
                st_val = str(t_raw.get("st") or "na").strip().lower()
                if st_val not in _ALLOWED_TODAY_ST:
                    st_val = "na"
                today_state = TodayAttributeState(
                    st=st_val,  # type: ignore[arg-type]
                    ev=str(t_raw.get("ev") or "").strip(),
                )
            else:
                today_state = _default_today(aname, p_raw, is_filt)
            today_map[aname] = today_state

            a_raw = raw_after.get(aname) if isinstance(raw_after, dict) else None
            if isinstance(a_raw, dict):
                is_nap = bool(a_raw.get("nap")) or today_state.st == "nap"
                is_nba = bool(a_raw.get("nba")) and not is_nap
                v_str = str(a_raw.get("v") or "").strip()
                if is_nap:
                    v_str = "Not applicable"
                elif is_nba or not v_str or v_str.lower() == "need brand approval":
                    is_nba = True
                    v_str = "Need brand approval"
                raw_conf = a_raw.get("conf")
                conf_val: float | None = None
                if not is_nba and raw_conf is not None:
                    try:
                        conf_val = max(0.0, min(1.0, float(raw_conf)))
                    except (TypeError, ValueError):
                        conf_val = 0.8
                after_state = AfterAttributeState(
                    v=v_str,
                    status=str(
                        a_raw.get("status")
                        or ("Not applicable" if is_nap else "Need brand approval" if is_nba else "Added")
                    ).strip(),
                    src=str(a_raw.get("src") or "").strip(),
                    ev=str(a_raw.get("ev") or today_state.ev or "").strip(),
                    conf=conf_val,
                    nba=is_nba,
                    nap=is_nap,
                )
            else:
                after_state = _default_after(aname, today_state, is_filt)

            if is_filt:
                today_state, after_state = normalize_filter_attr_pair(
                    aname,
                    today_state,
                    after_state,
                    p_raw=p_raw,
                    zero_info_keys=zero_info_keys,
                )
                today_map[aname] = today_state

            after_map[aname] = after_state

        issues: list[str] = []
        for iss in llm_item.get("issues") or []:
            s = str(iss).strip()
            if s and s not in issues:
                issues.append(s)

        # Deterministically append Phase 1 duplicate_spec_keys contradictions if not already noted
        for dk, dvals in (p_raw.get("duplicate_spec_keys") or {}).items():
            note = f"Conflicting '{dk}' values on page: {', '.join(str(x) for x in dvals)}"
            if not any(dk.lower() in existing.lower() for existing in issues):
                issues.append(note)

        fixes: list[list[str]] = []
        for fx in llm_item.get("fixes") or []:
            if isinstance(fx, (list, tuple)) and len(fx) >= 2:
                fixes.append([str(fx[0]).strip(), str(fx[1]).strip()])

        dd = p_raw.get("dark_data") or {}
        seller_names = list(dd.get("seller_names") or [])
        avail_cols = p_raw.get("available_colours") or []
        col_str = p_raw.get("colour") or (", ".join(avail_cols[:4]) if avail_cols else None)
        subtype = str(llm_item.get("subtype") or p_raw.get("retailer_product_type") or "Other").strip()

        clean_name = strip_site_suffix(
            str(p_raw.get("product_name") or p_raw.get("title") or p_raw.get("source_url")),
            url=str(p_raw.get("source_url") or ""),
            retailer_name=schema.retailer_name,
        ) or str(p_raw.get("product_name") or p_raw.get("title") or p_raw.get("source_url"))

        # Deterministic N/A enforcement for clearly non-applicable decision attrs (#21)
        title_blob = f"{clean_name} {subtype} {p_raw.get('retailer_product_type') or ''}"
        prod_text_blob = " ".join(
            [
                title_blob,
                str(p_raw.get("description") or ""),
                " ".join(str(x) for x in (p_raw.get("kv_pairs") or [])[:25]),
                " ".join(str(x) for x in (dd.get("product_bullets") or [])[:10]),
            ]
        )
        for attr_spec in schema.decision_attrs:
            a_st = after_map.get(attr_spec.name)
            if a_st and a_st.nba and not a_st.nap:
                if _should_force_not_applicable(attr_spec, prod_text_blob, title_blob, after_map):
                    today_map[attr_spec.name] = TodayAttributeState(st="nap", ev="")
                    after_map[attr_spec.name] = AfterAttributeState(
                        v="Not applicable",
                        status="Not applicable",
                        src="Not applicable",
                        ev="",
                        conf=1.0,
                        nba=False,
                        nap=True,
                    )

        brand_raw_cand = str(p_raw.get("brand") or "").strip()
        _bad_brands = {"unbranded", "generic", "n/a", "na", "none", "unknown", "-", "need brand approval", "not applicable"}
        if not brand_raw_cand or brand_raw_cand.lower() in _bad_brands:
            for attr_k in ("Brand", "brand"):
                a_br = after_map.get(attr_k)
                t_br = today_map.get(attr_k)
                for cand_br in (a_br.v if a_br and not a_br.nba and not a_br.nap else "", t_br.ev if t_br else ""):
                    cb = str(cand_br or "").strip()
                    if cb and len(cb) <= 60 and cb.lower() not in _bad_brands:
                        brand_raw_cand = cb
                        break
                if brand_raw_cand and brand_raw_cand.lower() not in _bad_brands:
                    break
        if not brand_raw_cand or brand_raw_cand.lower() in _bad_brands:
            _br_keys = {"brand", "brand name", "manufacturer", "manufacturer name", "make", "designer", "marke", "marca", "marque", "merk"}
            for pair in p_raw.get("kv_pairs") or []:
                if "=" not in str(pair):
                    continue
                kp, vp = str(pair).split("=", 1)
                if kp.strip().lower() in _br_keys:
                    cv = vp.strip()
                    if cv and len(cv) <= 60 and cv.lower() not in _bad_brands:
                        brand_raw_cand = cv
                        break

        brand_val = (
            resolve_product_brand(
                brand_raw_cand or None,
                product_name=clean_name,
                url=str(p_raw.get("source_url") or ""),
                known_brands=known_filter_brands,
                retailer_name=schema.retailer_name,
                seller_names=seller_names,
            )
            or ""
        )
        if brand_val.lower() in _bad_brands:
            brand_val = ""

        prod = AuditedProduct(
            n=n,
            rank=p_raw.get("rank") or p_raw.get("sample_index") or n,
            seg=str(p_raw.get("segment") or "Long tail"),
            sku=p_raw.get("sku"),
            brand=brand_val,
            name=clean_name,
            price=p_raw.get("price"),
            original_price=p_raw.get("original_price"),
            currency=str(p_raw.get("currency") or schema.currency_code),
            url=str(p_raw.get("source_url")),
            img=p_raw.get("primary_image_url"),
            col=col_str,
            sizes=list(p_raw.get("sizes") or []),
            retailer_type=p_raw.get("retailer_product_type"),
            subtype=subtype,
            description=p_raw.get("description"),
            kv_pairs=list(p_raw.get("kv_pairs") or []),
            bullets=list(dd.get("product_bullets") or []),
            today=today_map,
            after=after_map,
            issues=issues,
            fixes=fixes,
            sr=[],
        )
        audited_products.append(prod)

        # Build clean, deduplicated Brand Approval queue (#21: no N/A, no already-on-page values, no schema notes)
        queued_pairs: set[tuple[int, str]] = set()
        filter_attr_names_low = {a.name.lower() for a in schema.filter_attrs}
        for attr_spec in schema.decision_attrs:
            a_st = after_map[attr_spec.name]
            if a_st.nba and not a_st.nap:
                pair_key = (n, attr_spec.name.strip().lower())
                if pair_key not in queued_pairs:
                    queued_pairs.add(pair_key)
                    approval_queue.append(
                        BrandApprovalItem(
                            product_n=n,
                            brand=prod.brand,
                            product_name=prod.name,
                            sku=prod.sku,
                            attribute=attr_spec.name,
                            action_type="missing_value",
                            current_page_evidence=today_map[attr_spec.name].ev or a_st.ev,
                            reason=a_st.src or "Attribute silent or unconfirmed on page",
                            url=prod.url,
                        )
                    )
        for fx in fixes:
            fx_attr = fx[0].strip()
            fx_note = fx[1].strip()
            fx_low = fx_attr.lower()
            if not fx_attr or not fx_note or is_internal_schema_note(fx_note):
                continue
            # Skip Brand fixes when brand is already populated and no contradiction is cited
            if fx_low == "brand" and prod.brand and not _CONFLICT_WORD_RE.search(fx_note):
                continue
            # Skip confirmed filter attributes unless a real contradiction is cited
            if fx_low in filter_attr_names_low:
                matched_key = next((k for k in after_map if k.lower() == fx_low), None)
                if matched_key:
                    t_f = today_map.get(matched_key)
                    a_f = after_map.get(matched_key)
                    if t_f and t_f.st == "filter" and a_f and not a_f.nba and not a_f.nap and not _CONFLICT_WORD_RE.search(fx_note):
                        continue
            pair_key = (n, fx_low)
            if pair_key in queued_pairs:
                continue
            queued_pairs.add(pair_key)
            approval_queue.append(
                BrandApprovalItem(
                    product_n=n,
                    brand=prod.brand,
                    product_name=prod.name,
                    sku=prod.sku,
                    attribute=fx_attr,
                    action_type="fix_contradiction",
                    current_page_evidence=fx_note,
                    reason="Contradiction or misclassification flagged for confirmation",
                    url=prod.url,
                )
            )

    if schema_notes_out is not None and internal_schema_notes:
        schema_notes_out.extend(internal_schema_notes)

    _normalize_subtypes(audited_products)
    return audited_products, approval_queue, listing_issues


def _canonical_subtype_key(text: str) -> str:
    """Space/hyphen/plural-insensitive key so 'Cordless lawnmowers' == 'Cordless lawn mowers' (#12)."""
    low = re.sub(r"[^a-z0-9]+", "", (text or "").lower())
    if not low:
        return "other"
    if low.endswith("ies") and len(low) > 5:
        return low[:-3] + "y"
    if re.search(r"(?:ches|shes|xes|sses|zes)$", low) and len(low) > 5:
        return low[:-2]
    if low.endswith("s") and not low.endswith("ss") and len(low) > 4:
        return low[:-1]
    return low


def _normalize_subtypes(products: list[AuditedProduct]) -> None:
    """Collapse spacing, hyphenation, and singular/plural variants into one spelling per product type (#12)."""
    if not products:
        return

    cleaned_raw: list[str] = []
    for p in products:
        sub = re.sub(r"\s+", " ", (p.subtype or "Other")).strip()
        sub = re.split(r"\s+(?:with|conflicting|where|featuring)\b", sub, maxsplit=1, flags=re.I)[0].strip(" ,;-")
        if len(sub) > 35:
            words = sub.split()
            sub = " ".join(words[:3]).strip()
        cleaned_raw.append(sub or "Other")

    # Group variants by space/hyphen/plural-insensitive canonical key
    group_variants: dict[str, Counter[str]] = {}
    for sub in cleaned_raw:
        disp = sub[:1].upper() + sub[1:] if sub else "Other"
        ckey = _canonical_subtype_key(disp)
        group_variants.setdefault(ckey, Counter())[disp] += 1

    winner_by_key: dict[str, str] = {}
    for ckey, counter in group_variants.items():
        # Prefer plural form when tied, most frequent overall, then fewer tokens
        best = sorted(
            counter.items(),
            key=lambda kv: (-kv[1], 0 if kv[0].lower().endswith("s") else 1, len(kv[0].split()), kv[0].lower()),
        )[0][0]
        winner_by_key[ckey] = best

    for p, sub in zip(products, cleaned_raw):
        ckey = _canonical_subtype_key(sub)
        p.subtype = winner_by_key.get(ckey, sub)
