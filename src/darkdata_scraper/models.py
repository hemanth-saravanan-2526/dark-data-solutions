"""Typed Pydantic data models shared across Stages 1-3 and Phase-2-ready outputs."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

SegmentType = Literal["Best seller", "Long tail"]
SortSourceType = Literal["user_provided", "auto_detected", "default_order"]


class TargetSlot(BaseModel):
    """Represents a target rank slot computed by Sample_Product_Logic.docx."""

    sample_index: int
    rank: int
    segment: SegmentType


class SortResolution(BaseModel):
    """Result of 3-Tier Auto-Sort URL resolution."""

    input_url: str
    resolved_url: str
    sort_source: SortSourceType
    detected_label: str | None = None


class ListingFilterFacet(BaseModel):
    """A shopper filter facet and its available options captured from listing Page 1."""

    name: str
    options: list[str] = Field(default_factory=list)


class SampledProductMeta(BaseModel):
    """Discovery metadata for one of the ~25 stratified sampled PDP URLs."""

    sample_index: int
    rank: int
    target_rank: int | None = None
    segment: SegmentType
    url: str
    product_id: str | None = None
    brand_canonical: str | None = None
    style_key: str | None = None
    listing_page: int
    position_on_page: int
    listing_title: str | None = None
    listing_price: str | None = None
    listing_review_count: int | None = None
    total_catalog_products: int
    discovery_strategy: str


class CatalogListItem(BaseModel):
    """One deduplicated entry in the saved full sorted category snapshot."""

    rank: int
    product_id: str
    url: str
    listing_page: int
    position_on_page: int
    title: str | None = None
    brand_raw: str | None = None
    price: str | None = None
    review_count: int | None = None
    sponsored: bool = False


class CategoryScope(BaseModel):
    """Agreed category inclusion/exclusion scope stored per run as a backend setting."""

    scope_note: str = ""
    include_types: list[str] = Field(default_factory=list)
    exclude_types: list[str] = Field(default_factory=list)

    def is_empty(self) -> bool:
        return not (
            (self.scope_note or "").strip()
            or any(t.strip() for t in self.include_types)
            or any(t.strip() for t in self.exclude_types)
        )

    def format_summary(self) -> str:
        parts: list[str] = []
        note = (self.scope_note or "").strip()
        if note:
            parts.append(note)
        inc = [t.strip() for t in self.include_types if t and t.strip()]
        exc = [t.strip() for t in self.exclude_types if t and t.strip()]
        if inc and not note:
            parts.append(f"include: {', '.join(inc)}")
        elif inc:
            parts.append(f"(include: {', '.join(inc)})")
        if exc:
            parts.append(f"(exclude: {', '.join(exc)})")
        return " ".join(parts).strip()


class CategoryFullListSnapshot(BaseModel):
    """Full sorted category list snapshot saved once with capture timestamp (Rules 2-3)."""

    captured_at: str
    input_url: str
    resolved_sorted_url: str
    sort_source: SortSourceType
    detected_sort_label: str | None = None
    core_product_types: list[str] = Field(default_factory=list)
    category_scope: CategoryScope | None = None
    expected_catalog_count: int | None = None
    crawl_coverage_pct: float | None = None
    crawl_warnings: list[str] = Field(default_factory=list)
    pages_fetched: int
    raw_items_count: int
    duplicates_removed: int
    unique_count_n: int
    items: list[CatalogListItem] = Field(default_factory=list)


class SamplingPickRecord(BaseModel):
    """One picked PDP and its eligibility metadata (Rule 6)."""

    sample_index: int
    target_rank: int
    picked_rank: int
    segment: SegmentType
    product_id: str
    url: str
    brand_raw: str | None = None
    brand_canonical: str | None = None
    style_key: str | None = None
    product_type: str | None = None
    brand_cap_relaxed: bool = False


class SamplingSkipRecord(BaseModel):
    """One skipped candidate rank and the eligibility rule that rejected it (Rules 5-6)."""

    target_sample_index: int | None = None
    target_rank: int | None = None
    skipped_rank: int | None = None
    product_id: str | None = None
    url: str
    rule: str
    reason: str


class CategoryPollutionSummary(BaseModel):
    """Full-catalog category relevance & pollution summary computed during Stage 1."""

    category_label: str
    core_types: list[str] = Field(default_factory=list)
    total_catalog_items: int = 0
    non_core_count: int = 0
    pollution_pct: float = 0.0
    threshold_pct: float = 10.0
    is_major_finding: bool = False
    filtering_applied: bool = True
    top_non_core_types: list[dict[str, Any]] = Field(default_factory=list)
    examples: list[dict[str, Any]] = Field(default_factory=list)


class SamplingAuditReport(BaseModel):
    """Full audit log of N, C, 25 targets, picks, and skips (Rule 6)."""

    captured_at: str
    category_url: str
    resolved_sorted_url: str
    sort_source: SortSourceType
    core_product_types: list[str] = Field(default_factory=list)
    category_scope: CategoryScope | None = None
    expected_catalog_count: int | None = None
    crawl_coverage_pct: float | None = None
    crawl_warnings: list[str] = Field(default_factory=list)
    max_per_brand: int = 3
    raw_items_crawled: int = 0
    duplicates_removed_by_product_id: int = 0
    n: int
    c: int
    targets: list[TargetSlot] = Field(default_factory=list)
    picks: list[SamplingPickRecord] = Field(default_factory=list)
    skips: list[SamplingSkipRecord] = Field(default_factory=list)
    category_pollution: CategoryPollutionSummary | None = None


class RejectedUrl(BaseModel):
    """A candidate URL excluded during Stage 1 PDP filtering."""

    url: str
    reason: str
    source_page: str | None = None


class DiscoveryResult(BaseModel):
    """Summary returned by Stage 1 link extraction."""

    run_id: str
    sort_resolution: SortResolution
    total_products_detected: int
    cutoff_c: int | None = None
    duplicates_removed: int = 0
    skips_count: int = 0
    pages_fetched: int
    traversal_mode: Literal["full_list", "page_jump", "full_scan", "shopify_json"]
    sampled_count: int
    rejected_count: int
    filter_facets_count: int
    sampled_products: list[SampledProductMeta] = Field(default_factory=list)
    listing_filters: list[ListingFilterFacet] = Field(default_factory=list)
    category_pollution: CategoryPollutionSummary | None = None
    category_scope: CategoryScope | None = None
    expected_catalog_count: int | None = None
    crawl_coverage_pct: float | None = None
    crawl_warnings: list[str] = Field(default_factory=list)


class OrchestratorHealth(BaseModel):
    """Typed response from GET /v1/health."""

    ok: bool
    running: int = 0
    max_running: int = 10
    url_time_limit_s: float = 90.0
    client_timeout_s: float = 250.0
    api_key_required: bool = False


class FetchResult(BaseModel):
    """Normalized result from Orchestrator POST /v1/fetch (live or mock)."""

    url: str
    ok: bool
    agent_result: str
    strategy: str = ""
    attempts: int = 0
    http_status: int | None = None
    upstream_status_code: int | None = None
    final_url: str | None = None
    service: str | None = None
    tat_ms: float | None = None
    fetched_ip: str | None = None
    content_length: int | None = None
    content_encoding: str = "text"
    truncated: bool = False
    html_content: str | None = None
    error: str | None = None
    permanent_failure: bool = False


class FetchManifestRecord(BaseModel):
    """One line in runs/<run_id>/fetch_manifest.jsonl."""

    url: str
    ok: bool
    agent_result: str
    strategy: str = ""
    attempts: int = 0
    http_status: int | None = None
    upstream_status_code: int | None = None
    final_url: str | None = None
    service: str | None = None
    tat_ms: float | None = None
    fetched_ip: str | None = None
    content_length: int | None = None
    content_encoding: str = "text"
    truncated: bool = False
    permanent_failure: bool = False
    html_path: str | None = None
    error: str | None = None
    timestamp: str


class BatchFetchSummary(BaseModel):
    """Aggregate summary returned by Stage 2 BatchRunner."""

    total_urls: int
    skipped_resume: int = 0
    succeeded: int = 0
    permanent_failed: int = 0
    retryable_failed: int = 0
    truncated_warnings: int = 0


class ProductRecord(BaseModel):
    """Structured + dark-data output for one PDP, ready for standalone export & Phase 2."""

    sample_index: int | None = None
    rank: int | None = None
    segment: str | None = None
    source_url: str
    final_url: str | None = None
    url_slug: str | None = None
    html_path: str
    title: str | None = None
    product_name: str | None = None
    brand: str | None = None
    sku: str | None = None
    retailer_product_type: str | None = None
    price: float | None = None
    original_price: float | None = None
    currency: str | None = None
    colour: str | None = None
    available_colours: list[str] = Field(default_factory=list)
    sizes: list[str] = Field(default_factory=list)
    breadcrumbs: list[str] = Field(default_factory=list)
    primary_image_url: str | None = None
    gallery_images: list[str] = Field(default_factory=list)
    rating: float | None = None
    review_count: int | None = None
    description: str | None = None
    specifications: dict[str, str] = Field(default_factory=dict)
    composition: dict[str, str] = Field(default_factory=dict)
    measurements: list[str] = Field(default_factory=list)
    fit_and_sizing_notes: list[str] = Field(default_factory=list)
    duplicate_spec_keys: dict[str, list[str]] = Field(default_factory=dict)
    kv_pairs: list[str] = Field(default_factory=list)
    extracted_fields: dict[str, Any] = Field(default_factory=dict)
    dark_data: dict[str, Any] = Field(default_factory=dict)
    missing_required_fields: list[str] = Field(default_factory=list)


class ExtractionQAReport(BaseModel):
    """Attribute completeness and QA diagnostics for Stage 3."""

    total_pages: int
    pages_with_missing_required: int
    field_fill_counts: dict[str, int] = Field(default_factory=dict)
    field_fill_rates_pct: dict[str, float] = Field(default_factory=dict)
    missing_required_by_url: dict[str, list[str]] = Field(default_factory=dict)
    site_rules_used: str | None = None
    llm_synthesis_status: str | None = None


class RunSummary(BaseModel):
    """Top-level run_summary.json written at the end of a full pipeline run."""

    run_id: str
    input_url: str
    resolved_sorted_url: str | None = None
    sort_source: SortSourceType | None = None
    mode: str
    orchestrator_dashboard_url: str
    discovery: DiscoveryResult | None = None
    fetch: BatchFetchSummary | None = None
    extraction_qa: ExtractionQAReport | None = None
