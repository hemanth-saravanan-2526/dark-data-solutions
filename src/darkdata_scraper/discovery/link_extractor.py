"""Stage 1 coordinator: resolves sorting, saves full list, runs eligibility 5a-5e, writes Rule 6 audit."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from bs4 import BeautifulSoup

from darkdata_scraper.config import LLMConfig, RunContext, SiteProfile
from darkdata_scraper.discovery.category_relevance import analyze_catalog_category_relevance
from darkdata_scraper.discovery.eligibility import select_eligible_25
from darkdata_scraper.discovery.listing_crawler import crawl_and_sample_listing
from darkdata_scraper.discovery.page_fetcher import ListingPageFetcher
from darkdata_scraper.discovery.pdp_classifier import PdpClassifier
from darkdata_scraper.discovery.sort_resolver import resolve_sorted_url
from darkdata_scraper.models import (
    CategoryFullListSnapshot,
    CategoryPollutionSummary,
    CategoryScope,
    DiscoveryResult,
    ListingFilterFacet,
    SortResolution,
)
from darkdata_scraper.orchestrator.batch_runner import FetchClientProtocol
from darkdata_scraper.orchestrator.fallback import emit_fallback_log


def discover_pdp_links(
    input_url: str,
    run_ctx: RunContext,
    fetcher: ListingPageFetcher,
    profile: SiteProfile,
    expected_text: str | None = None,
    on_event: Callable[[str], None] | None = None,
    *,
    core_product_types: list[str] | None = None,
    pdp_verifier_client: FetchClientProtocol | None = None,
    from_full_list: Path | None = None,
    llm_config: LLMConfig | None = None,
    cost_tracker: Any = None,
    enable_auto_category_relevance: bool = True,
    category_scope: CategoryScope | None = None,
) -> DiscoveryResult:
    """
    Execute Stage 1 end-to-end:
      Rules 1-3: Sort resolution, full sorted list snapshot (date/time), dedup by product ID (rank 1..N)
      Rules 4-6: Existing N/C/25 formula + eligibility checks 5a-5e + sampling_audit.json
    """
    def _emit(msg: str) -> None:
        if on_event is not None:
            on_event(msg)

    run_ctx.ensure_dirs()
    settings = profile.discovery.model_copy(deep=True)
    if core_product_types is not None:
        settings.core_product_types = [t.strip() for t in core_product_types if t and t.strip()]

    effective_scope: CategoryScope | None = None
    if category_scope is not None and not category_scope.is_empty():
        effective_scope = category_scope
        if effective_scope.include_types and not settings.core_product_types:
            settings.core_product_types = [t.strip() for t in effective_scope.include_types if t and t.strip()]
    else:
        cfg_note = (getattr(settings, "category_scope_note", "") or "").strip()
        cfg_exc = [t.strip() for t in (getattr(settings, "exclude_product_types", None) or []) if t and t.strip()]
        if cfg_note or cfg_exc or settings.core_product_types:
            candidate_scope = CategoryScope(
                scope_note=cfg_note,
                include_types=list(settings.core_product_types),
                exclude_types=cfg_exc,
            )
            if not candidate_scope.is_empty():
                effective_scope = candidate_scope

    filters: list[ListingFilterFacet] = []
    rejected_count = 0
    page1_h1: str | None = None
    page1_title: str | None = None
    page1_breadcrumbs: list[str] = []
    expected_catalog_count: int | None = None
    crawl_coverage_pct: float | None = None
    crawl_warnings: list[str] = []

    if from_full_list is not None:
        snapshot = CategoryFullListSnapshot.model_validate_json(
            from_full_list.read_text(encoding="utf-8")
        )
        sort_res = SortResolution(
            input_url=snapshot.input_url,
            resolved_url=snapshot.resolved_sorted_url,
            sort_source=snapshot.sort_source,
            detected_label=snapshot.detected_sort_label,
        )
        full_catalog_items = snapshot.items
        sponsored_items = []
        raw_items_count = snapshot.raw_items_count
        duplicates_removed = snapshot.duplicates_removed
        pages_fetched = snapshot.pages_fetched
        traversal_mode = "full_list"
        if effective_scope is None and snapshot.category_scope is not None and not snapshot.category_scope.is_empty():
            effective_scope = snapshot.category_scope
        expected_catalog_count = snapshot.expected_catalog_count
        crawl_coverage_pct = snapshot.crawl_coverage_pct
        crawl_warnings = list(snapshot.crawl_warnings or [])
        filters_sibling = from_full_list.parent / "listing_filters.json"
        if filters_sibling.exists():
            filters = [
                ListingFilterFacet.model_validate(f)
                for f in json.loads(filters_sibling.read_text(encoding="utf-8"))
            ]
        _emit(
            f"Reusing saved full list ({snapshot.captured_at}): N={len(full_catalog_items)} unique products"
        )
    else:
        _emit(f"Fetching initial listing page: {input_url}")
        p1_resp = fetcher.fetch_page(input_url, expected_text=expected_text)
        if not p1_resp.ok:
            raise RuntimeError(
                f"Failed to fetch initial listing page {input_url}: {p1_resp.error or p1_resp.status_code}"
            )

        def _crawl_from_p1(resp_p1: Any):
            is_t2 = str(getattr(resp_p1, "strategy", "") or "").startswith("tier2_fallback:")
            if is_t2:
                emit_fallback_log(
                    run_ctx.run_id,
                    "Tier 1 unavailable/blocked; using Tier 2 fallback (Bright Data) for this run",
                    level="info",
                )
            s_res = resolve_sorted_url(input_url, resp_p1.text, settings)
            _emit(f"Sort resolved ({s_res.sort_source}): {s_res.resolved_url}")
            p_extra = 0
            s_html = resp_p1.text
            s_final = resp_p1.final_url or input_url
            if s_res.resolved_url != input_url:
                _emit(f"Fetching sorted listing page 1: {s_res.resolved_url}")
                sorted_resp = fetcher.fetch_page(s_res.resolved_url, expected_text=expected_text)
                if sorted_resp.ok:
                    s_html = sorted_resp.text
                    s_final = sorted_resp.final_url or s_res.resolved_url
                    p_extra = 1
                else:
                    s_res.resolved_url = input_url
                    s_res.sort_source = "default_order"
                    s_res.detected_label = None
                    _emit("Sorted URL fetch failed; falling back to default page order")
            crawl_out = crawl_and_sample_listing(
                s_res.resolved_url,
                s_html,
                fetcher,
                settings,
                on_event=on_event,
                initial_final_url=s_final,
                tier2_fallback_active=is_t2,
                tier2_enable_page_jump=bool(getattr(fetcher, "fallback_enable_page_jump", True)),
                tier2_max_listing_pages=int(getattr(fetcher, "fallback_max_listing_pages", 15)),
            )
            return s_res, crawl_out, p_extra, is_t2

        sort_res, crawl, pages_extra, used_t2 = _crawl_from_p1(p1_resp)
        if (
            not crawl.full_catalog_items
            and not used_t2
            and hasattr(fetcher, "escalate_to_fallback")
            and fetcher.escalate_to_fallback(input_url)
        ):
            emit_fallback_log(
                run_ctx.run_id,
                "Tier 1 returned 0 products on Page 1; escalating run to Tier 2 fallback (Bright Data)...",
                level="warn",
            )
            p1_t2_resp = fetcher.fetch_page(input_url, expected_text=expected_text)
            if p1_t2_resp.ok:
                p1_resp = p1_t2_resp
                sort_res, crawl, pages_extra, used_t2 = _crawl_from_p1(p1_t2_resp)

        if p1_resp.text:
            p1_soup_meta = BeautifulSoup(p1_resp.text, "lxml")
            h1_el = p1_soup_meta.find("h1")
            page1_h1 = h1_el.get_text(" ", strip=True) if h1_el else None
            page1_title = p1_soup_meta.title.get_text(" ", strip=True) if p1_soup_meta.title else None
            bc_el = p1_soup_meta.select_one("nav[aria-label*='breadcrumb' i], .breadcrumb, .breadcrumbs")
            if bc_el:
                page1_breadcrumbs = list(
                    dict.fromkeys(
                        t.get_text(" ", strip=True)
                        for t in bc_el.select("a, li")
                        if t.get_text(" ", strip=True) and t.get_text(" ", strip=True) not in {">", "/", "›", "»"}
                    )
                )[:8]

        filters = crawl.listing_filters
        full_catalog_items = crawl.full_catalog_items
        sponsored_items = crawl.sponsored_items
        raw_items_count = crawl.raw_items_count or len(full_catalog_items)
        duplicates_removed = crawl.duplicates_removed
        pages_fetched = crawl.pages_fetched + pages_extra
        traversal_mode = crawl.traversal_mode
        rejected_count = len(crawl.rejected_urls)
        expected_catalog_count = crawl.expected_catalog_count
        crawl_coverage_pct = crawl.crawl_coverage_pct
        crawl_warnings = list(crawl.crawl_warnings or [])

        # Write rejected_urls.jsonl
        with run_ctx.rejected_urls_path.open("w", encoding="utf-8") as f:
            for rej in crawl.rejected_urls:
                f.write(rej.model_dump_json() + "\n")

        # Write category_full_list.json once with timestamp (Rules 2-3)
        snapshot = CategoryFullListSnapshot(
            captured_at=datetime.now(timezone.utc).isoformat(),
            input_url=input_url,
            resolved_sorted_url=sort_res.resolved_url,
            sort_source=sort_res.sort_source,
            detected_sort_label=sort_res.detected_label,
            core_product_types=list(settings.core_product_types),
            category_scope=effective_scope,
            expected_catalog_count=expected_catalog_count,
            crawl_coverage_pct=crawl_coverage_pct,
            crawl_warnings=crawl_warnings,
            pages_fetched=pages_fetched,
            raw_items_count=raw_items_count,
            duplicates_removed=duplicates_removed,
            unique_count_n=len(full_catalog_items),
            items=full_catalog_items,
        )
        run_ctx.category_full_list_path.write_text(
            snapshot.model_dump_json(indent=2), encoding="utf-8"
        )
        _emit(
            f"Saved full category list ({len(full_catalog_items)} unique after {duplicates_removed} ID dupes removed) "
            f"-> category_full_list.json"
        )

    non_core_by_rank: dict[int, tuple[str, str]] | None = None
    category_pollution: CategoryPollutionSummary | None = None
    has_scope_exclusions = bool(
        effective_scope
        and (
            (effective_scope.scope_note or "").strip()
            or any(t.strip() for t in effective_scope.exclude_types)
        )
    )
    if (
        enable_auto_category_relevance
        and (not settings.core_product_types or has_scope_exclusions)
        and llm_config is not None
        and llm_config.configured
        and len(full_catalog_items) >= 5
    ):
        rel_out = analyze_catalog_category_relevance(
            input_url=input_url,
            page1_h1=page1_h1,
            page1_title=page1_title,
            page1_breadcrumbs=page1_breadcrumbs,
            catalog_items=full_catalog_items,
            llm_config=llm_config,
            cost_tracker=cost_tracker,
            on_event=on_event,
            category_scope=effective_scope,
        )
        if rel_out is not None:
            non_core_map, inferred_core_types, category_pollution = rel_out
            if category_pollution.filtering_applied:
                non_core_by_rank = non_core_map
            if inferred_core_types and not settings.core_product_types:
                _emit(
                    f"Category relevance check ({category_pollution.category_label}): "
                    f"{category_pollution.non_core_count}/{category_pollution.total_catalog_items} "
                    f"non-core ({category_pollution.pollution_pct}%)"
                )

    classifier = PdpClassifier(sort_res.resolved_url, settings)
    sampled_products, audit_report = select_eligible_25(
        catalog_items=full_catalog_items,
        sponsored_items=sponsored_items,
        raw_items_count=raw_items_count,
        duplicates_removed=duplicates_removed,
        listing_filters=filters,
        category_url=input_url,
        resolved_sorted_url=sort_res.resolved_url,
        sort_source=sort_res.sort_source,
        classifier=classifier,
        settings=settings,
        run_ctx=run_ctx,
        pdp_verifier_client=pdp_verifier_client,
        on_event=on_event,
        non_core_by_rank=non_core_by_rank,
        category_pollution=category_pollution,
    )

    # Fallback to baseline crawler sample only if full_catalog_items was empty (e.g. legacy page_jump path)
    if not sampled_products and from_full_list is None and not full_catalog_items:
        sampled_products = crawl.sampled_products  # type: ignore[possibly-undefined]

    audit_report.category_scope = effective_scope
    audit_report.expected_catalog_count = expected_catalog_count
    audit_report.crawl_coverage_pct = crawl_coverage_pct
    audit_report.crawl_warnings = crawl_warnings

    run_ctx.sampling_audit_path.write_text(
        audit_report.model_dump_json(indent=2), encoding="utf-8"
    )

    # Write call_api.py-compatible pdp_urls.txt
    header_lines = [
        f"# run_id: {run_ctx.run_id}",
        f"# input_url: {input_url}",
        f"# resolved_sorted_url: {sort_res.resolved_url} ({sort_res.sort_source})",
        f"# N={audit_report.n}, C={audit_report.c}, sampled={len(sampled_products)}, skips={len(audit_report.skips)}",
    ]
    url_lines = [item.url for item in sampled_products]
    run_ctx.pdp_urls_path.write_text(
        "\n".join(header_lines + url_lines) + "\n", encoding="utf-8"
    )
    _emit(
        f"Saved {len(sampled_products)} eligible PDP URLs (N={audit_report.n}, C={audit_report.c}, "
        f"{len(audit_report.skips)} skips logged, {len(filters)} Page-1 filters)"
    )

    # Write sampled_products_meta.jsonl
    with run_ctx.sampled_meta_path.open("w", encoding="utf-8") as f:
        for item in sampled_products:
            f.write(item.model_dump_json() + "\n")

    # Write listing_filters.json
    run_ctx.listing_filters_path.write_text(
        json.dumps([facet.model_dump() for facet in filters], indent=2),
        encoding="utf-8",
    )

    reported_total = (
        max(audit_report.n, crawl.total_products_detected)
        if from_full_list is None and traversal_mode == "page_jump"
        else (audit_report.n or (crawl.total_products_detected if from_full_list is None else 0))
    )
    return DiscoveryResult(
        run_id=run_ctx.run_id,
        sort_resolution=sort_res,
        total_products_detected=reported_total,
        cutoff_c=audit_report.c if audit_report.n > 0 else None,
        duplicates_removed=duplicates_removed,
        skips_count=len(audit_report.skips),
        pages_fetched=pages_fetched,
        traversal_mode=traversal_mode,  # type: ignore[arg-type]
        sampled_count=len(sampled_products),
        rejected_count=rejected_count,
        filter_facets_count=len(filters),
        sampled_products=sampled_products,
        listing_filters=filters,
        category_pollution=category_pollution,
        category_scope=effective_scope,
        expected_catalog_count=expected_catalog_count,
        crawl_coverage_pct=crawl_coverage_pct,
        crawl_warnings=crawl_warnings,
    )
