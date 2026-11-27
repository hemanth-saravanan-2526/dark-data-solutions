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
    segment: SegmentType
    url: str
    listing_page: int
    position_on_page: int
    listing_title: str | None = None
    listing_price: str | None = None
    listing_review_count: int | None = None
    total_catalog_products: int
    discovery_strategy: str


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
    pages_fetched: int
    traversal_mode: Literal["page_jump", "full_scan", "shopify_json"]
    sampled_count: int
    rejected_count: int
    filter_facets_count: int
    sampled_products: list[SampledProductMeta] = Field(default_factory=list)
    listing_filters: list[ListingFilterFacet] = Field(default_factory=list)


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
