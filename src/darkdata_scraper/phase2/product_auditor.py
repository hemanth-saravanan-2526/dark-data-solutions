"""Batched BEFORE product audit, contradiction detection, and grounded AFTER enrichment."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Callable

from darkdata_scraper.phase2.llm_client import Phase2LLMClient, call_phase2_json
from darkdata_scraper.phase2.models import (
    AfterAttributeState,
    AuditedProduct,
    BrandApprovalItem,
    CategorySchema,
    TodayAttributeState,
)

_ALLOWED_TODAY_ST = frozenset({"filter", "page", "name", "na", "nap"})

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
  "listing_issues": ["Optional catalog/listing-level issues noticed across this batch"]
}

STRICT GROUNDING RULES (NEVER HALLUCINATE):
1. Provide entries in BOTH `today` and `after` for EVERY attribute in `filter_attrs` AND `decision_attrs`.
2. Never invent a value that is not stated or directly derivable from the scraped PDP text/specs/measurements. When a decision attribute is silent or contradictory (`st == "na"` with no derivable rule), set `nba: true`, `v: "Need brand approval"`, `status: "Need brand approval"`, `conf: null`.
3. If an attribute's `applicability_note` excludes this product's subtype (e.g. laptop fit on a clutch), set `today[attr].st = "nap"`, `after[attr].nap = true`, `after[attr].nba = false`, `after[attr].v = "Not applicable"`.
4. If a filter value carries zero information (flagged in zero_info_specs, e.g., same dummy string across >80% of items), mark `today[attr].st = "page"` or `"na"` rather than `"filter"`.
5. Keep `ev` short, factual, and verbatim from the PDP.
6. For EVERY attribute in `filter_attrs` (which already exists as a storefront filter on the category page), whenever the product has a known value (and it is not listed in `zero_info_specs`), you MUST set `today[attr].st = "filter"` rather than `"page"` or `"name"`.
7. Determine `"subtype"` strictly from the product's primary identity in `product_name`/title and main description — NEVER from an included accessory (e.g., "includes battery charger" does NOT make a lawnmower "Battery chargers") or a mis-tagged `retailer_product_type`/breadcrumb. If `retailer_product_type` clearly contradicts `product_name`, assign the true subtype from `product_name` and record the mismatch in both `"issues"` and `"fixes"`."""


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


def audit_and_enrich_products(
    schema: CategorySchema,
    raw_products: list[dict[str, Any]],
    listing_filters: list[dict[str, Any]],
    llm_client: Phase2LLMClient,
    *,
    batch_size: int = 4,
    on_event: Callable[[str], None] | None = None,
) -> tuple[list[AuditedProduct], list[BrandApprovalItem], list[str]]:
    """Run deterministic contradiction checks + batched LLM audit & enrichment."""
    zero_info = _detect_zero_info_specs(raw_products)
    zero_info_keys = {pair.split("=", 1)[0].strip().lower() for pair in zero_info if "=" in pair}
    filter_summary = [
        {"name": f.get("name"), "options": (f.get("options") or [])[:15]}
        for f in listing_filters
    ]
    schema_dict = {
        "retailer_name": schema.retailer_name,
        "category_name": schema.category_name,
        "filter_attrs": [a.model_dump() for a in schema.filter_attrs],
        "decision_attrs": [a.model_dump() for a in schema.decision_attrs],
    }

    audited_by_n: dict[int, dict[str, Any]] = {}
    listing_issues: list[str] = []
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
        for li in resp.get("listing_issues") or []:
            li_str = str(li).strip()
            if li_str and li_str not in listing_issues:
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
        avail_cols = p_raw.get("available_colours") or []
        col_str = p_raw.get("colour") or (", ".join(avail_cols[:4]) if avail_cols else None)
        subtype = str(llm_item.get("subtype") or p_raw.get("retailer_product_type") or "Other").strip()

        brand_val = str(p_raw.get("brand") or "").strip()
        _bad_brands = {"unbranded", "generic", "n/a", "na", "none", "unknown", "-", "need brand approval", "not applicable"}
        if not brand_val or brand_val.lower() in _bad_brands:
            for attr_k in ("Brand", "brand"):
                a_br = after_map.get(attr_k)
                t_br = today_map.get(attr_k)
                for cand_br in (a_br.v if a_br and not a_br.nba and not a_br.nap else "", t_br.ev if t_br else ""):
                    cb = str(cand_br or "").strip()
                    if cb and len(cb) <= 60 and cb.lower() not in _bad_brands:
                        brand_val = cb
                        break
                if brand_val and brand_val.lower() not in _bad_brands:
                    break
        if not brand_val or brand_val.lower() in _bad_brands:
            _br_keys = {"brand", "brand name", "manufacturer", "manufacturer name", "make", "designer", "marke", "marca", "marque", "merk"}
            for pair in p_raw.get("kv_pairs") or []:
                if "=" not in str(pair):
                    continue
                kp, vp = str(pair).split("=", 1)
                if kp.strip().lower() in _br_keys:
                    cv = vp.strip()
                    if cv and len(cv) <= 60 and cv.lower() not in _bad_brands:
                        brand_val = cv
                        break
        if brand_val.lower() in _bad_brands:
            brand_val = ""

        prod = AuditedProduct(
            n=n,
            rank=p_raw.get("rank") or p_raw.get("sample_index") or n,
            seg=str(p_raw.get("segment") or "Long tail"),
            sku=p_raw.get("sku"),
            brand=brand_val,
            name=str(p_raw.get("product_name") or p_raw.get("title") or p_raw.get("source_url")),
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

        # Build Brand Approval queue entries from missing (`nba=true`) and fix items
        for attr_spec in schema.decision_attrs:
            a_st = after_map[attr_spec.name]
            if a_st.nba and not a_st.nap:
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
            approval_queue.append(
                BrandApprovalItem(
                    product_n=n,
                    brand=prod.brand,
                    product_name=prod.name,
                    sku=prod.sku,
                    attribute=fx[0],
                    action_type="fix_contradiction",
                    current_page_evidence=fx[1],
                    reason="Contradiction or misclassification flagged for confirmation",
                    url=prod.url,
                )
            )

    _normalize_subtypes(audited_products)
    return audited_products, approval_queue, listing_issues


def _normalize_subtypes(products: list[AuditedProduct]) -> None:
    """Collapse singular/plural variants and strip verbose conflict clauses in product subtypes."""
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

    # Map lowercase forms -> preferred display label (preferring plural when both 'X' and 'Xs' appear)
    counts = Counter(s.lower() for s in cleaned_raw)
    canonical_display: dict[str, str] = {}
    for s in cleaned_raw:
        low = s.lower()
        if low not in canonical_display:
            canonical_display[low] = s[:1].upper() + s[1:] if s else "Other"

    plural_merge: dict[str, str] = {}
    for low in list(counts):
        if not low.endswith("s") and f"{low}s" in counts:
            plural_merge[low] = canonical_display[f"{low}s"]
        else:
            plural_merge[low] = canonical_display[low]

    for p, sub in zip(products, cleaned_raw):
        p.subtype = plural_merge.get(sub.lower(), sub)
