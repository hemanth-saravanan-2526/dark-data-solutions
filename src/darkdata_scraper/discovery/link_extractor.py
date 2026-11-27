"""Stage 1 coordinator: resolves sorting, samples ~25 PDPs, and persists Stage 1 artifacts."""

from __future__ import annotations

import json
from typing import Callable

from darkdata_scraper.config import RunContext, SiteProfile
from darkdata_scraper.discovery.listing_crawler import crawl_and_sample_listing
from darkdata_scraper.discovery.page_fetcher import ListingPageFetcher
from darkdata_scraper.discovery.sort_resolver import resolve_sorted_url
from darkdata_scraper.models import DiscoveryResult


def discover_pdp_links(
    input_url: str,
    run_ctx: RunContext,
    fetcher: ListingPageFetcher,
    profile: SiteProfile,
    expected_text: str | None = None,
    on_event: Callable[[str], None] | None = None,
) -> DiscoveryResult:
    """
    Execute Stage 1 end-to-end and write pdp_urls.txt, sampled_products_meta.jsonl,
    listing_filters.json, and rejected_urls.jsonl.
    """
    def _emit(msg: str) -> None:
        if on_event is not None:
            on_event(msg)

    run_ctx.ensure_dirs()
    settings = profile.discovery

    _emit(f"Fetching initial listing page: {input_url}")
    p1_resp = fetcher.fetch_page(input_url, expected_text=expected_text)
    if not p1_resp.ok:
        raise RuntimeError(
            f"Failed to fetch initial listing page {input_url}: {p1_resp.error or p1_resp.status_code}"
        )

    sort_res = resolve_sorted_url(input_url, p1_resp.text, settings)
    _emit(f"Sort resolved ({sort_res.sort_source}): {sort_res.resolved_url}")
    pages_extra = 0
    sorted_html = p1_resp.text
    if sort_res.resolved_url != input_url:
        _emit(f"Fetching sorted listing page 1: {sort_res.resolved_url}")
        sorted_resp = fetcher.fetch_page(sort_res.resolved_url, expected_text=expected_text)
        if sorted_resp.ok:
            sorted_html = sorted_resp.text
            pages_extra = 1
        else:
            # Fall back cleanly to Page 1 if auto-sorted URL fails
            sort_res.resolved_url = input_url
            sort_res.sort_source = "default_order"
            sort_res.detected_label = None
            _emit("Sorted URL fetch failed; falling back to default page order")

    crawl = crawl_and_sample_listing(
        sort_res.resolved_url, sorted_html, fetcher, settings, on_event=on_event
    )

    # Write call_api.py-compatible pdp_urls.txt
    header_lines = [
        f"# run_id: {run_ctx.run_id}",
        f"# input_url: {input_url}",
        f"# resolved_sorted_url: {sort_res.resolved_url} ({sort_res.sort_source})",
        f"# sampled: {len(crawl.sampled_products)} of {crawl.total_products_detected}",
    ]
    url_lines = [item.url for item in crawl.sampled_products]
    run_ctx.pdp_urls_path.write_text(
        "\n".join(header_lines + url_lines) + "\n", encoding="utf-8"
    )
    _emit(
        f"Saved {len(crawl.sampled_products)} sampled PDP URLs to pdp_urls.txt "
        f"({len(crawl.listing_filters)} Page-1 filters, {len(crawl.rejected_urls)} rejected links)"
    )

    # Write sampled_products_meta.jsonl
    with run_ctx.sampled_meta_path.open("w", encoding="utf-8") as f:
        for item in crawl.sampled_products:
            f.write(item.model_dump_json() + "\n")

    # Write listing_filters.json
    run_ctx.listing_filters_path.write_text(
        json.dumps([facet.model_dump() for facet in crawl.listing_filters], indent=2),
        encoding="utf-8",
    )

    # Write rejected_urls.jsonl
    with run_ctx.rejected_urls_path.open("w", encoding="utf-8") as f:
        for rej in crawl.rejected_urls:
            f.write(rej.model_dump_json() + "\n")

    return DiscoveryResult(
        run_id=run_ctx.run_id,
        sort_resolution=sort_res,
        total_products_detected=crawl.total_products_detected,
        pages_fetched=crawl.pages_fetched + pages_extra,
        traversal_mode=crawl.traversal_mode,  # type: ignore[arg-type]
        sampled_count=len(crawl.sampled_products),
        rejected_count=len(crawl.rejected_urls),
        filter_facets_count=len(crawl.listing_filters),
        sampled_products=crawl.sampled_products,
        listing_filters=crawl.listing_filters,
    )
