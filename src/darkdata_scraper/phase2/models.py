"""Canonical zero-hardcoding Pydantic models for Phase 2 & dashboard_data.json."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

AttributeGroup = Literal["filter", "decision"]
TodayStatus = Literal["filter", "page", "name", "na", "nap"]
VerdictCode = Literal["M", "N", "W"]


class AttributeSpec(BaseModel):
    """Schema specification for one dynamically discovered product attribute."""

    name: str
    label: str
    group: AttributeGroup
    allowed_values: list[str] = Field(default_factory=list)
    multi_value: bool = False
    applicability_note: str | None = None


class CategorySchema(BaseModel):
    """Dynamic attribute & storefront schema discovered from Phase 1 artifacts."""

    retailer_name: str
    domain: str
    category_name: str
    currency_code: str = "USD"
    currency_symbol: str = "$"
    detected_language: str = "en"
    detected_language_name: str = "English"
    search_url_template: str | None = None
    filter_attrs: list[AttributeSpec] = Field(default_factory=list)
    decision_attrs: list[AttributeSpec] = Field(default_factory=list)

    @property
    def all_attrs(self) -> list[AttributeSpec]:
        return [*self.filter_attrs, *self.decision_attrs]

    @property
    def filter_names(self) -> list[str]:
        return [a.name for a in self.filter_attrs]

    @property
    def decision_names(self) -> list[str]:
        return [a.name for a in self.decision_attrs]


class TodayAttributeState(BaseModel):
    """BEFORE state of one attribute on one product."""

    st: TodayStatus = "na"
    ev: str = ""


class AfterAttributeState(BaseModel):
    """AFTER enrichment state of one attribute on one product."""

    v: str = ""
    status: str = "Added"
    src: str = ""
    ev: str = ""
    conf: float | None = None
    nba: bool = False
    nap: bool = False


class ProductSearchRef(BaseModel):
    """Per-product cross-link to a search audit query."""

    id: str
    q: str
    attr: str
    rel: bool = True
    pos: int | None = None
    after_found: bool = False


class AuditedProduct(BaseModel):
    """Normalized product record audited BEFORE and enriched AFTER."""

    n: int
    rank: int | None = None
    seg: str = "Long tail"
    sku: str | None = None
    brand: str = ""
    name: str = ""
    price: float | None = None
    original_price: float | None = None
    currency: str = "USD"
    url: str
    img: str | None = None
    col: str | None = None
    sizes: list[str] = Field(default_factory=list)
    retailer_type: str | None = None
    subtype: str = "Other"
    description: str | None = None
    kv_pairs: list[str] = Field(default_factory=list)
    bullets: list[str] = Field(default_factory=list)
    today: dict[str, TodayAttributeState] = Field(default_factory=dict)
    after: dict[str, AfterAttributeState] = Field(default_factory=dict)
    issues: list[str] = Field(default_factory=list)
    fixes: list[list[str]] = Field(default_factory=list)
    sr: list[ProductSearchRef] = Field(default_factory=list)


class SearchResultRow(BaseModel):
    """Single top-10 search result row graded M / N / W."""

    rank: int
    product_name: str
    verdict: VerdictCode
    why: str
    pilot_n: int | None = None


class SearchQueryResult(BaseModel):
    """Audit & simulation result for one generated shopper search query."""

    id: str
    attr: str
    q: str
    kind: Literal["Short", "Detailed"] = "Short"
    required_criteria: dict[str, list[str]] = Field(default_factory=dict)
    excluded_criteria: dict[str, list[str]] = Field(default_factory=dict)
    subtype_filter: list[str] = Field(default_factory=list)
    n_results: int = 0
    rows: list[SearchResultRow] = Field(default_factory=list)
    rel: list[int] = Field(default_factory=list)
    pos: dict[str, int | None] = Field(default_factory=dict)
    after_found: list[int] = Field(default_factory=list)
    reason: str = ""
    simulated: bool = True
    capture_status: Literal["ok", "failed_capture", "high_unconfirmed"] = "ok"
    capture_warning: str | None = None
    unconfirmed_pct: int = 0


class BrandApprovalItem(BaseModel):
    """One missing or contradictory value queued for brand confirmation."""

    product_n: int
    brand: str
    product_name: str
    sku: str | None = None
    attribute: str
    action_type: Literal["missing_value", "fix_contradiction"]
    current_page_evidence: str = ""
    reason: str = ""
    url: str = ""


class ApprovalRecord(BaseModel):
    """Immutable audit log of one brand/merchant approval action applied in UI."""

    product_n: int
    attribute: str
    approved_value: str | None = None
    status: Literal["approved", "not_applicable"] = "approved"
    updated_at: str


class DashboardMeta(BaseModel):
    """Run & category metadata displayed in the dashboard header."""

    run_id: str
    retailer_name: str
    domain: str
    category_name: str
    input_url: str
    retailer_logo_url: str | None = None
    captured_date: str
    sample_size: int
    total_catalog_products: int
    currency_code: str = "USD"
    currency_symbol: str = "$"
    detected_language: str | None = None
    detected_language_name: str | None = None
    has_english_translation: bool = False
    search_mode: Literal["simulated", "live", "hybrid"] = "simulated"
    category_scope: str | None = None
    export_filename: str | None = None
    model_used: str | None = Field(default=None, exclude=True)
    generated_at: str


class CompetitorAttributeScore(BaseModel):
    """Client-safe anonymized count of competitors offering a real filter for one decision attribute."""

    attribute: str
    yes: int = 0
    checked: int = 0


class CompetitorBenchmarkSummary(BaseModel):
    """Client-safe anonymized competitor filter benchmark (never contains competitor names or URLs)."""

    competitor_count: int = 5
    checked_count: int = 0
    market: str
    category_label: str
    checked_date: str
    attributes: list[CompetitorAttributeScore] = Field(default_factory=list)


class DashboardDataset(BaseModel):
    """Complete dynamic payload powering dashboard_data.json, HTML UI, and workbooks."""

    meta: DashboardMeta
    schema_info: CategorySchema = Field(alias="schema")
    products: list[AuditedProduct] = Field(default_factory=list)
    queries: list[SearchQueryResult] = Field(default_factory=list)
    key_findings: list[str] = Field(default_factory=list)
    listing_issues: list[str] = Field(default_factory=list)
    brand_approval_queue: list[BrandApprovalItem] = Field(default_factory=list)
    approvals_history: list[ApprovalRecord] = Field(default_factory=list)
    summary_metrics: dict[str, Any] = Field(default_factory=dict)
    competitor_benchmark: CompetitorBenchmarkSummary | None = None

    model_config = {"populate_by_name": True}
