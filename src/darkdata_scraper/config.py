"""Configuration, site profiles, and run workspace management."""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SITE_CONFIG_PATH = PACKAGE_ROOT / "configs" / "default_site.yaml"
DEFAULT_APP_CONFIG_PATH = PACKAGE_ROOT / "configs" / "app_config.yaml"
DEFAULT_COMPETITORS_CONFIG_PATH = PACKAGE_ROOT / "configs" / "competitors.yaml"
DEFAULT_RULES_PATH = PACKAGE_ROOT / "configs" / "rules" / "default_pdp_rules.yaml"
SITE_RULES_DIR = PACKAGE_ROOT / "configs" / "rules" / "sites"


def load_local_env(env_path: Path | None = None) -> None:
    """Load key=value pairs from .env into os.environ without overwriting existing vars."""
    candidates = [env_path] if env_path is not None else [Path.cwd() / ".env", PACKAGE_ROOT / ".env"]
    seen: set[Path] = set()
    for path in candidates:
        if path is None:
            continue
        resolved = path.resolve()
        if resolved in seen or not resolved.exists():
            continue
        seen.add(resolved)
        for raw_line in resolved.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            if key.startswith("export "):
                key = key[len("export ") :].strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
                val = val[1:-1]
            if key and key not in os.environ:
                os.environ[key] = val


def domain_key_from_url(url: str) -> str:
    """Extract normalized domain key (e.g. 'simons.ca') from a URL."""
    host = (urlparse(url).netloc or "").split(":")[0].lower()
    if host.startswith("www."):
        host = host[4:]
    cleaned = re.sub(r"[^a-z0-9.-]+", "-", host).strip(".-")
    return cleaned or "unknown-site"


def site_rules_path_for_url(url: str, site_rules_dir: Path | None = None) -> Path:
    """Return path to the cached per-domain site override YAML for url."""
    base_dir = site_rules_dir if site_rules_dir is not None else SITE_RULES_DIR
    return base_dir / f"{domain_key_from_url(url)}.yaml"


def sanitize_run_id(raw_run_id: str | None = None) -> str:
    """Ensure run_id matches the Orchestrator API contract: [A-Za-z0-9._-]+."""
    if not raw_run_id:
        return f"darkdata-{time.strftime('%Y%m%d-%H%M%S')}"
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", raw_run_id.strip()).strip("-")
    return cleaned or f"darkdata-{time.strftime('%Y%m%d-%H%M%S')}"


class DiscoverySettings(BaseModel):
    """Settings controlling Stage 1 link discovery, sorting, and 25-PDP sampling."""

    sample_size: int = 25
    best_seller_ratio: float = 0.20
    best_seller_count: int = 10
    long_tail_count: int = 15
    full_list_capture: bool = True
    max_pages: int = 150
    max_crawl_seconds: int = 600
    listing_crawl_concurrency: int = 4
    page_jump_threshold: int = 100
    collapse_variants: bool = True
    allow_cross_locale: bool = False
    shopify_json_fallback: bool = True
    infinite_scroll_enabled: bool = True
    infinite_scroll_max_scrolls: int = 60
    infinite_scroll_max_items: int = 2500
    infinite_scroll_wait_ms: int = 1500
    core_product_types: list[str] = Field(default_factory=list)
    max_per_brand: int = 3
    brand_subline_suffixes: list[str] = Field(
        default_factory=lambda: [
            "extra wide fit",
            "wide fit",
            "narrow fit",
            "plus size",
            "big & tall",
            "big and tall",
            "slim fit",
            "curve",
            "plus",
            "petite",
            "tall",
            "maternity",
            "regular",
        ]
    )
    enforce_page_load_check: bool = True
    page_fetch_retries: int = 2
    page_retry_backoff_seconds: float = 2.0
    max_consecutive_page_failures: int = 3
    sort_query_keys: list[str] = Field(
        default_factory=lambda: [
            "sort",
            "sort_by",
            "sortBy",
            "order",
            "orderby",
            "dir",
            "sortOrder",
            "s",
            "Ns",
        ]
    )
    tracking_query_params: list[str] = Field(
        default_factory=lambda: [
            "utm_source",
            "utm_medium",
            "utm_campaign",
            "utm_term",
            "utm_content",
            "fbclid",
            "gclid",
            "srsltid",
            "ref",
            "pos",
            "_pos",
            "_sid",
            "_ss",
        ]
    )
    variant_query_params: list[str] = Field(
        default_factory=lambda: ["variant", "sku", "color", "colour", "colorId", "colourId", "size"]
    )
    positive_pdp_patterns: list[str] = Field(
        default_factory=lambda: [
            r"/products/[^/?#]+",
            r"/product/[^/?#]+",
            r"/p/[^/?#]+",
            r"/dp/[A-Za-z0-9]{6,}",
            r"/item/[^/?#]+",
            r"/pd/[^/?#]+",
            r"/shop/product/[^/?#]+",
            r"-(?=[a-z0-9]*\d)[a-z0-9]{6,}-[a-z0-9]{2,}\.html$",
            r"--\d+-\d+/?$",
        ]
    )
    negative_path_patterns: list[str] = Field(
        default_factory=lambda: [
            r"^/$",
            r"/cart",
            r"/checkout",
            r"/account",
            r"/login",
            r"/register",
            r"/wishlist",
            r"/search",
            r"/blog",
            r"/blogs",
            r"/pages/",
            r"/policies/",
            r"/about",
            r"/contact",
            r"/faq",
            r"/help",
            r"/advice/",
            r"/guides?/",
            r"/editorial/",
            r"/collections/?$",
            r"/collections/[^/]+/?$",
            r"/category/?$",
            r"/categories/?$",
        ]
    )
    ad_indicators: list[str] = Field(
        default_factory=lambda: ["sponsored", "promoted", "advertisement", "featured ad"]
    )


class SiteProfile(BaseModel):
    """Top-level site configuration loaded from YAML."""

    discovery: DiscoverySettings = Field(default_factory=DiscoverySettings)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_site_profile(config_path: Path | None = None) -> SiteProfile:
    """Load default_site.yaml and merge an optional user site override YAML."""
    data: dict[str, Any] = {}
    if DEFAULT_SITE_CONFIG_PATH.exists():
        data = yaml.safe_load(DEFAULT_SITE_CONFIG_PATH.read_text(encoding="utf-8")) or {}
    if config_path is not None:
        override = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        data = _deep_merge(data, override)
    return SiteProfile.model_validate(data)


class AppPipelineConfig(BaseModel):
    """Centralized backend pipeline defaults loaded from configs/app_config.yaml."""

    fetch_mode: str = "live"
    search_audit_mode: str = "live"
    pdp_count: int = 25
    max_pages: int = 150
    listing_crawl_concurrency: int = 4
    concurrency: int = 2
    base_rules_pack: str = "default_pdp_rules.yaml"
    always_synthesize_rules: bool = True
    generate_backend_workbooks: bool = True
    enable_competitor_check: bool = False
    competitor_fallback_mode: Literal["llm_only", "off"] = "llm_only"
    competitor_discovery_mode: str = "auto"
    competitor_target_count: int = 5
    competitor_max_candidates: int = 15
    competitors_config_path: str = "competitors.yaml"
    core_product_types: list[str] = Field(default_factory=list)


def load_app_config(config_path: Path | None = None) -> AppPipelineConfig:
    """Load central backend settings from configs/app_config.yaml with .env overrides."""
    load_local_env()
    path = config_path or DEFAULT_APP_CONFIG_PATH
    if not path.exists():
        cfg = AppPipelineConfig()
    else:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if isinstance(data, dict) and isinstance(data.get("pipeline"), dict):
            data = data["pipeline"]
        cfg = AppPipelineConfig.model_validate(data)
    cfg.enable_competitor_check = _env_bool(
        "ENABLE_COMPETITOR_CHECK",
        cfg.enable_competitor_check,
    )
    raw_fallback = (os.environ.get("COMPETITOR_FALLBACK_MODE") or "").strip().lower()
    if raw_fallback == "llm_only":
        cfg.competitor_fallback_mode = "llm_only"
    elif raw_fallback == "off":
        cfg.competitor_fallback_mode = "off"
    return cfg


class CompetitorEntry(BaseModel):
    """Single team-supplied competitor entry for category filter checking."""

    name: str
    url: str

    @field_validator("name", "url")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        cleaned = str(value).strip()
        if not cleaned:
            raise ValueError("Competitor name and url must be non-empty.")
        return cleaned


class CompetitorBenchmarkConfig(BaseModel):
    """Team-supplied 5-competitor benchmark definition for one market + category."""

    market: str
    category_label: str
    match_categories: list[str] = Field(default_factory=list)
    match_domains: list[str] = Field(default_factory=list)
    competitors: list[CompetitorEntry]

    @field_validator("market", "category_label")
    @classmethod
    def _strip_meta(cls, value: str) -> str:
        cleaned = str(value).strip()
        if not cleaned:
            raise ValueError("Benchmark market and category_label must be non-empty.")
        return cleaned

    @model_validator(mode="after")
    def _validate_five_unique_competitors(self) -> "CompetitorBenchmarkConfig":
        if len(self.competitors) != 5:
            raise ValueError(
                f"Competitor benchmark '{self.market} / {self.category_label}' must contain exactly 5 competitors, got {len(self.competitors)}."
            )
        seen_names: set[str] = set()
        seen_urls: set[str] = set()
        for entry in self.competitors:
            norm_name = entry.name.lower()
            norm_url = entry.url.rstrip("/").lower()
            if norm_name in seen_names:
                raise ValueError(f"Duplicate competitor name '{entry.name}' in benchmark.")
            if norm_url in seen_urls:
                raise ValueError(f"Duplicate competitor url '{entry.url}' in benchmark.")
            seen_names.add(norm_name)
            seen_urls.add(norm_url)
        return self


class CompetitorsRegistry(BaseModel):
    """Backend-only registry of team-supplied competitor lists loaded from YAML."""

    benchmarks: list[CompetitorBenchmarkConfig] = Field(default_factory=list)


def _normalize_category_token(value: str) -> str:
    cleaned = re.sub(r"['’`]+", "", str(value or "").lower())
    cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned).strip()
    return cleaned


def _normalize_domain_token(value: str) -> str:
    raw = str(value or "").strip().lower()
    if "://" in raw:
        raw = urlparse(raw).netloc or raw
    raw = raw.split(":")[0]
    if raw.startswith("www."):
        raw = raw[4:]
    return raw


def load_competitors_registry(config_path: Path | str | None = None) -> CompetitorsRegistry:
    """Load backend-only competitor benchmark definitions from configs/competitors.yaml."""
    if config_path is None:
        path = DEFAULT_COMPETITORS_CONFIG_PATH
    else:
        candidate = Path(config_path)
        if candidate.is_absolute() or candidate.exists():
            path = candidate
        else:
            pkg_candidate = PACKAGE_ROOT / "configs" / candidate
            path = pkg_candidate if pkg_candidate.exists() else candidate
    if not path.exists():
        return CompetitorsRegistry()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        return CompetitorsRegistry()
    return CompetitorsRegistry.model_validate(data)


def resolve_competitor_benchmark(
    registry: CompetitorsRegistry,
    *,
    domain: str,
    category_name: str,
    input_url: str = "",
) -> CompetitorBenchmarkConfig | None:
    """Find the best matching team-supplied 5-competitor list for (domain, category)."""
    client_domain = _normalize_domain_token(domain or input_url)
    client_cat = _normalize_category_token(category_name)
    if not client_cat:
        return None

    client_tokens = set(client_cat.split())
    best_score = -1
    best_match: CompetitorBenchmarkConfig | None = None

    for bench in registry.benchmarks:
        domain_patterns = [_normalize_domain_token(d) for d in bench.match_domains if str(d).strip()]
        domain_matched = False
        if domain_patterns:
            if not client_domain or not any(
                client_domain == dp or client_domain.endswith(f".{dp}") for dp in domain_patterns
            ):
                continue
            domain_matched = True

        aliases = [bench.category_label, *bench.match_categories]
        cat_score = 0
        for alias in aliases:
            norm_alias = _normalize_category_token(alias)
            if not norm_alias:
                continue
            if client_cat == norm_alias:
                cat_score = max(cat_score, 3)
            elif norm_alias in client_cat or client_cat in norm_alias:
                cat_score = max(cat_score, 2)
            else:
                alias_tokens = set(norm_alias.split())
                if alias_tokens and alias_tokens.issubset(client_tokens):
                    cat_score = max(cat_score, 1)

        if cat_score == 0:
            continue

        total_score = cat_score * 10 + (5 if domain_matched else 0)
        if total_score > best_score:
            best_score = total_score
            best_match = bench

    return best_match


class OrchestratorConfig(BaseModel):
    """Runtime settings for the Orchestration Agent API client."""

    base_url: str = "http://34.200.125.158:8050"
    api_key: str | None = None
    timeout_seconds: float = 250.0
    health_timeout_seconds: float = 15.0
    concurrency: int = 2
    consecutive_error_pause_threshold: int = 5
    backoff_seconds: tuple[float, ...] = (10.0, 30.0, 60.0)
    compress_html: bool = False

    def model_post_init(self, __context: Any) -> None:
        load_local_env()
        if "base_url" not in self.model_fields_set:
            env_url = (
                os.environ.get("ORCHESTRATOR_API_URL")
                or os.environ.get("ORCH_API_URL")
                or ""
            ).strip()
            if env_url:
                self.base_url = env_url.rstrip("/")
        else:
            self.base_url = self.base_url.rstrip("/")
        if "api_key" not in self.model_fields_set:
            env_key = (
                os.environ.get("ORCHESTRATOR_API_KEY")
                or os.environ.get("ORCH_API_KEY")
                or ""
            ).strip()
            self.api_key = env_key or None
        elif isinstance(self.api_key, str):
            self.api_key = self.api_key.strip() or None


def _env_bool(key: str, default: bool) -> bool:
    raw = os.environ.get(key)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


class LLMConfig(BaseModel):
    """OpenAI API settings for Layer 2 rule synthesis & Phase 2 analysis (loaded from .env)."""

    api_key: str | None = None
    model: str = "gpt-6-luna"
    brain_model: str | None = None
    phase2_model: str | None = None
    reasoning_effort: str = "medium"
    base_url: str = "https://api.openai.com/v1"
    auto_synthesize: bool = True
    timeout_seconds: float = 90.0

    def model_post_init(self, __context: Any) -> None:
        load_local_env()
        if self.api_key is None:
            raw_key = (os.environ.get("OPENAI_API_KEY") or "").strip()
            self.api_key = raw_key or None
        else:
            self.api_key = self.api_key.strip() or None
        explicit_model = "model" in self.model_fields_set
        if self.model == "gpt-6-luna":
            env_model = (os.environ.get("OPENAI_MODEL") or "").strip()
            if env_model:
                self.model = env_model
        if self.brain_model is None:
            if explicit_model:
                # Preserve explicit single-model overrides when callers construct LLMConfig(model=...)
                self.brain_model = self.model
            else:
                env_brain = (os.environ.get("OPENAI_BRAIN_MODEL") or "").strip()
                self.brain_model = env_brain or "gpt-6.2-sol"
        if self.phase2_model is None:
            env_p2 = (os.environ.get("PHASE2_MODEL") or "").strip()
            if env_p2:
                self.phase2_model = env_p2
        if self.reasoning_effort == "medium":
            env_eff = (os.environ.get("OPENAI_REASONING_EFFORT") or "").strip()
            if env_eff:
                self.reasoning_effort = env_eff
        if self.base_url == "https://api.openai.com/v1":
            env_base = (os.environ.get("OPENAI_BASE_URL") or "").strip()
            if env_base:
                self.base_url = env_base.rstrip("/")
        else:
            self.base_url = self.base_url.rstrip("/")
        if "auto_synthesize" not in self.model_fields_set:
            self.auto_synthesize = _env_bool("LLM_AUTO_SYNTHESIZE", True)

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    @property
    def effective_phase2_model(self) -> str:
        return self.phase2_model or self.model

    @property
    def effective_brain_model(self) -> str:
        return (self.brain_model or self.effective_phase2_model).strip()


class RunContext:
    """Manages the directory layout and artifact paths for a single run_id."""

    def __init__(self, run_id: str | None = None, runs_root: Path | None = None) -> None:
        self.run_id = sanitize_run_id(run_id)
        root = runs_root if runs_root is not None else Path.cwd() / "runs"
        self.run_dir = root / self.run_id
        self.raw_html_dir = self.run_dir / "raw_html"

    def ensure_dirs(self) -> None:
        """Create run and raw_html directories if they do not exist."""
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.raw_html_dir.mkdir(parents=True, exist_ok=True)

    @property
    def pdp_urls_path(self) -> Path:
        return self.run_dir / "pdp_urls.txt"

    @property
    def category_full_list_path(self) -> Path:
        return self.run_dir / "category_full_list.json"

    @property
    def sampling_audit_path(self) -> Path:
        return self.run_dir / "sampling_audit.json"

    @property
    def sampled_meta_path(self) -> Path:
        return self.run_dir / "sampled_products_meta.jsonl"

    @property
    def listing_filters_path(self) -> Path:
        return self.run_dir / "listing_filters.json"

    @property
    def rejected_urls_path(self) -> Path:
        return self.run_dir / "rejected_urls.jsonl"

    @property
    def fetch_manifest_path(self) -> Path:
        return self.run_dir / "fetch_manifest.jsonl"

    @property
    def failed_urls_path(self) -> Path:
        return self.run_dir / "failed_urls.txt"

    @property
    def extracted_jsonl_path(self) -> Path:
        return self.run_dir / "extracted_products.jsonl"

    @property
    def extracted_csv_path(self) -> Path:
        return self.run_dir / "extracted_products.csv"

    @property
    def extraction_qa_path(self) -> Path:
        return self.run_dir / "extraction_qa_report.json"

    @property
    def run_summary_path(self) -> Path:
        return self.run_dir / "run_summary.json"

    @property
    def dashboard_data_path(self) -> Path:
        return self.run_dir / "dashboard_data.json"

    @property
    def dashboard_data_en_path(self) -> Path:
        return self.run_dir / "dashboard_data_en.json"

    @property
    def dashboard_html_path(self) -> Path:
        return self.run_dir / "dark_data_dashboard.html"

    @property
    def brand_approval_csv_path(self) -> Path:
        return self.run_dir / "brand_approval_queue.csv"

    @property
    def workbooks_dir(self) -> Path:
        return self.run_dir / "workbooks"

    @property
    def synthesized_rules_path(self) -> Path:
        return self.run_dir / "synthesized_rules.yaml"

    @property
    def backend_log_path(self) -> Path:
        return self.run_dir / "backend.log"

    @property
    def llm_usage_events_path(self) -> Path:
        return self.run_dir / "llm_usage_events.jsonl"

    @property
    def cost_report_json_path(self) -> Path:
        return self.run_dir / "cost_report.json"

    @property
    def cost_report_md_path(self) -> Path:
        return self.run_dir / "cost_report.md"

    @property
    def competitor_audit_json_path(self) -> Path:
        return self.run_dir / "competitor_filter_audit.json"

    @property
    def competitor_audit_md_path(self) -> Path:
        return self.run_dir / "competitor_filter_audit.md"

    @property
    def competitor_audit_csv_path(self) -> Path:
        return self.run_dir / "competitor_filter_audit.csv"

    @property
    def followup_request_path(self) -> Path:
        return self.run_dir / "followup_request.json"

    def find_retailer_logo(self) -> Path | None:
        """Return the cached retailer logo file inside the run workspace if present."""
        for ext in ("png", "svg", "jpg", "jpeg", "webp", "ico"):
            candidate = self.run_dir / f"retailer_logo.{ext}"
            if candidate.exists() and candidate.is_file():
                return candidate
        return None
