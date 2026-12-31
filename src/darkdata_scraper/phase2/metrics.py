"""Pure deterministic metrics engine mirroring every formula of the Phase 2 Dashboard."""

from __future__ import annotations

from typing import Any

from darkdata_scraper.phase2.models import AuditedProduct, CategorySchema, SearchQueryResult


def pct(num: int, denom: int) -> int:
    """Integer-rounded percentage safe against zero denominator."""
    if denom <= 0:
        return 0
    return int(round((num / denom) * 100.0))


def is_applicable(product: AuditedProduct, attr_name: str) -> bool:
    t = product.today.get(attr_name)
    a = product.after.get(attr_name)
    if t and t.st == "nap":
        return False
    if a and a.nap:
        return False
    return True


def is_in_filter(product: AuditedProduct, attr_name: str) -> bool:
    if not is_applicable(product, attr_name):
        return False
    t = product.today.get(attr_name)
    return bool(t and t.st == "filter")


def is_dark_data(product: AuditedProduct, attr_name: str) -> bool:
    if not is_applicable(product, attr_name):
        return False
    t = product.today.get(attr_name)
    return bool(t and t.st in {"page", "name"})


def is_enriched(product: AuditedProduct, attr_name: str) -> bool:
    if not is_applicable(product, attr_name):
        return False
    a = product.after.get(attr_name)
    return bool(a and not a.nba and not a.nap and bool(a.v))


def is_nba(product: AuditedProduct, attr_name: str) -> bool:
    if not is_applicable(product, attr_name):
        return False
    a = product.after.get(attr_name)
    return bool(a and a.nba and not a.nap)


def tally_queries(queries: list[SearchQueryResult]) -> dict[str, int]:
    scorable = [q for q in queries if getattr(q, "capture_status", "ok") == "ok"]
    failed_capture = sum(1 for q in queries if getattr(q, "capture_status", "ok") == "failed_capture")
    high_unconfirmed = sum(1 for q in queries if getattr(q, "capture_status", "ok") == "high_unconfirmed")
    c = {"M": 0, "N": 0, "W": 0}
    for q in scorable:
        for row in q.rows:
            if row.verdict in c:
                c[row.verdict] += 1
    total = c["M"] + c["N"] + c["W"]
    return {
        "M": c["M"],
        "N": c["N"],
        "W": c["W"],
        "total": total,
        "match_pct": pct(c["M"], total),
        "not_confirmed_pct": pct(c["N"], total),
        "wrong_pct": pct(c["W"], total),
        "not_matching_pct": pct(c["N"] + c["W"], total),
        "scorable_queries": len(scorable),
        "flagged_queries": len(queries) - len(scorable),
        "failed_capture_queries": failed_capture,
        "high_unconfirmed_queries": high_unconfirmed,
    }


def compute_attribute_breakdown(
    products: list[AuditedProduct],
    attr_name: str,
) -> dict[str, Any]:
    ap_products = [p for p in products if is_applicable(p, attr_name)]
    ap_n = len(ap_products)
    nap_n = len(products) - ap_n
    f_cnt = sum(1 for p in ap_products if is_in_filter(p, attr_name))
    dark_cnt = sum(1 for p in ap_products if is_dark_data(p, attr_name))
    na_cnt = sum(1 for p in ap_products if (p.today.get(attr_name) and p.today[attr_name].st == "na"))
    after_cnt = sum(1 for p in ap_products if is_enriched(p, attr_name))
    nba_cnt = sum(1 for p in ap_products if is_nba(p, attr_name))

    return {
        "name": attr_name,
        "applicable": ap_n,
        "not_applicable": nap_n,
        "in_filter_today": f_cnt,
        "dark_data_on_page": dark_cnt,
        "not_available_today": na_cnt,
        "after_enrichment": after_cnt,
        "need_brand_approval": nba_cnt,
        "today_pct": pct(f_cnt, ap_n),
        "dark_pct": pct(dark_cnt, ap_n),
        "after_pct": pct(after_cnt, ap_n),
    }


def compute_summary_metrics(
    schema: CategorySchema,
    products: list[AuditedProduct],
    queries: list[SearchQueryResult],
) -> dict[str, Any]:
    """Compute all Executive KPIs, per-attribute stats, subtype gaps, and search simulation totals."""
    dec_names = schema.decision_names
    per_attr = {a.name: compute_attribute_breakdown(products, a.name) for a in schema.all_attrs}

    t_dec = sum(per_attr[a]["in_filter_today"] for a in dec_names)
    e_dec = sum(per_attr[a]["after_enrichment"] for a in dec_names)
    d_dec = sum(per_attr[a]["applicable"] for a in dec_names)

    # Dynamically pick top 2 decision attributes by lift (e - f), tie-break dark_data_on_page
    ranked_dec = sorted(
        dec_names,
        key=lambda a: (
            per_attr[a]["after_enrichment"] - per_attr[a]["in_filter_today"],
            per_attr[a]["dark_data_on_page"],
        ),
        reverse=True,
    )

    all_tally = tally_queries(queries)
    short_tally = tally_queries([q for q in queries if q.kind == "Short"])
    detailed_tally = tally_queries([q for q in queries if q.kind == "Detailed"])

    # Pilot retrieval lift: total relevant pairs, found today (<=20), findable after
    pilot_total_pairs = 0
    pilot_found_today = 0
    pilot_found_after = 0
    pilot_by_attr: dict[str, dict[str, int]] = {}
    for q in queries:
        bucket = pilot_by_attr.setdefault(q.attr, {"total": 0, "today": 0, "after": 0})
        for p_n in q.rel:
            pilot_total_pairs += 1
            bucket["total"] += 1
            pos_val = q.pos.get(str(p_n))
            if pos_val is not None and pos_val <= 72:
                pilot_found_today += 1
                bucket["today"] += 1
            if p_n in q.after_found:
                pilot_found_after += 1
                bucket["after"] += 1

    # Subtype coverage breakdown + top-2 main gaps
    subtype_groups: dict[str, list[AuditedProduct]] = {}
    for p in products:
        subtype_groups.setdefault(p.subtype or "Other", []).append(p)

    per_subtype: list[dict[str, Any]] = []
    for st_name, group in sorted(subtype_groups.items(), key=lambda kv: -len(kv[1])):
        tot_ap = sum(len([p for p in group if is_applicable(p, a)]) for a in dec_names)
        f_tot = sum(sum(1 for p in group if is_in_filter(p, a)) for a in dec_names)
        e_tot = sum(sum(1 for p in group if is_enriched(p, a)) for a in dec_names)
        gap_scores = [
            (
                a,
                sum(1 for p in group if is_nba(p, a))
                + 0.01 * sum(1 for p in group if is_applicable(p, a) and not is_in_filter(p, a)),
            )
            for a in dec_names
        ]
        gap_scores.sort(key=lambda x: -x[1])
        main_gaps = [a for a, sc in gap_scores if sc > 0][:2]
        per_subtype.append(
            {
                "name": st_name,
                "count": len(group),
                "today_pct": pct(f_tot, tot_ap),
                "after_pct": pct(e_tot, tot_ap),
                "main_gaps": main_gaps,
            }
        )

    filters_today_count = sum(1 for a in schema.all_attrs if per_attr[a.name]["in_filter_today"] > 0)
    filters_after_count = sum(1 for a in schema.all_attrs if per_attr[a.name]["after_enrichment"] > 0)

    return {
        "kpi1": {
            "today_pct": pct(t_dec, d_dec),
            "after_pct": pct(e_dec, d_dec),
            "today_count": t_dec,
            "after_count": e_dec,
            "denom": d_dec,
        },
        "kpi2_attr": per_attr[ranked_dec[0]] if len(ranked_dec) >= 1 else None,
        "kpi3_attr": per_attr[ranked_dec[1]] if len(ranked_dec) >= 2 else None,
        "filters_today_count": filters_today_count,
        "filters_after_count": filters_after_count,
        "search": {
            "query_count": len(queries),
            "all": all_tally,
            "short": short_tally,
            "detailed": detailed_tally,
        },
        "pilot_lift": {
            "total_pairs": pilot_total_pairs,
            "found_today": pilot_found_today,
            "found_after": pilot_found_after,
            "by_attr": pilot_by_attr,
        },
        "per_attribute": per_attr,
        "per_subtype": per_subtype,
        "issues_total": sum(len(p.issues) for p in products),
    }
