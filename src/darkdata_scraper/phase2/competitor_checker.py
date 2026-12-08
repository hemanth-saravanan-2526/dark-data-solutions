"""Backend competitor category filter checker with strict client-report isolation."""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime, timezone
from typing import Any, Callable, Literal
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from darkdata_scraper.config import CompetitorBenchmarkConfig, CompetitorEntry, OrchestratorConfig, RunContext
from darkdata_scraper.discovery.listing_crawler import extract_listing_filters
from darkdata_scraper.discovery.page_fetcher import (
    DirectHttpFetcher,
    ListingPageFetcher,
    OrchestratorListingFetcher,
    PageResponse,
)
from darkdata_scraper.orchestrator.client import OrchestratorClient
from darkdata_scraper.phase2.llm_client import call_phase2_json, call_phase2_web_search, resolve_brain_model
from darkdata_scraper.phase2.models import (
    AttributeSpec,
    CategorySchema,
    CompetitorAttributeScore,
    CompetitorBenchmarkSummary,
)

AuditStatus = Literal["Yes", "No", "Not checked"]

_BLOCKED_STATUS_CODES = frozenset({401, 403, 407, 429, 451})

_BOT_OR_LOGIN_MARKERS = (
    "access denied",
    "verify you are human",
    "just a moment",
    "enable javascript and cookies",
    "pardon our interruption",
    "attention required! | cloudflare",
    "are you a robot",
    "captcha",
    "sign in to continue",
    "log in to view",
    "please verify you are a human",
    "checking your browser before accessing",
)

_SORT_CONTROL_RE = re.compile(
    r"^(sort|sort by|order by|recommended|featured|relevance|best selling|newest|price:\s*(low|high))",
    re.I,
)

_COMPETITOR_FILTER_SYSTEM_PROMPT = """You are checking a competitor retailer's category page filters for an e-commerce Dark Data benchmark.

INPUTS:
- `decision_attributes`: list of client decision attributes ({name, label, allowed_values})
- `observed_filters`: list of storefront filter controls scraped from ONE competitor category page ({name, options})

RULES (STRICT):
1. Return `"Yes"` ONLY if `observed_filters` contains a real storefront filter that lets a shopper filter products by that attribute.
   - Reasonable retail synonyms count as `"Yes"`, e.g.:
     * "Water resistant" / "Weatherproof" / "Gore-Tex" filter -> Waterproof
     * "Lining: Fleece / Faux fur / Shearling" filter -> Warm lining
     * "Heel height" / heel-height band filter -> Heel height
     * "Fit: Wide / Extra wide" or Width filter -> Width
     * Category-appropriate filter equivalents for any other decision attribute.
2. Return `"No"` if no real filter in `observed_filters` covers that attribute.
   - NEVER infer filters from general knowledge of the retailer or assume filters exist when absent from `observed_filters`.
   - Sort options and search boxes do NOT count as filters.
3. For every attribute marked `"Yes"`, set `filter_seen` to a concise summary of the exact filter name and sample values observed in `observed_filters` (e.g. "Features: Water resistant, Gore-Tex"). For `"No"`, set `filter_seen` to "" or brief note like "Not in filters".

Return ONLY valid JSON:
{
  "results": [
    {
      "attribute": "<exact attribute name from decision_attributes>",
      "status": "Yes" | "No",
      "filter_seen": "<concise filter name and values seen>"
    }
  ]
}"""


_COMPETITOR_DISCOVERY_SYSTEM_PROMPT = """You are a retail market analyst identifying direct e-commerce competitors using live web search.

Given an audited retailer (`retailer_name`, `domain`, `input_url`, `category_name`, `currency_code`, and optional `exclude_domains`):
1. Determine the client's exact retail market (short country/region label, e.g. "UK", "Germany", "US", "Canada", "France", "India") from `domain`, `input_url`, and `currency_code`.
2. Normalize `category_label` into a concise lowercase shopper category phrase matching the exact gender and product type (e.g. "women's boots", "men's jackets", "running shoes").
3. Use web search to find 12 to 15 REAL competing e-commerce retailers in that SAME market and SAME storefront language selling that SAME product category & gender.
   - Return the canonical direct live category listing page URL (PLP) in that country's site/locale (e.g. `.co.uk` or `/en-gb/` for UK — NEVER foreign-language URLs like `/buy/botas` for UK English, NEVER `/trends/` or `/editorial/` landing articles, NEVER search-query URLs like `?q=` or `/search`, and NEVER a generic homepage).
   - NEVER include the client's own domain or any domain listed in `exclude_domains`.
   - Include at most ONE URL per root domain.
   - Prefer major, well-established online retailers in that country with public category filter sidebars/drawers.

Return ONLY valid JSON matching the schema."""

_COMPETITOR_DISCOVERY_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "market": {"type": "string"},
        "category_label": {"type": "string"},
        "competitors": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "url": {"type": "string"},
                },
                "required": ["name", "url"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["market", "category_label", "competitors"],
    "additionalProperties": False,
}


_COMPETITOR_LLM_ONLY_SYSTEM_PROMPT = """You are an e-commerce merchandising analyst benchmarking competitor category filters.

Given an audited client retailer (`retailer_name`, `domain`, `input_url`, `category_name`, `currency_code`, `target_count`) and `decision_attributes` (`[{name, label, allowed_values}]`):
1. Identify the client's short country/market label (e.g. "UK", "US", "Canada", "Germany") from `domain`, `input_url`, and `currency_code`.
2. Normalize `category_label` into a concise lowercase shopper phrase matching the category & gender (e.g. "women's boots", "men's jackets").
3. Pick `target_count` REAL, major direct e-commerce competitors operating in that SAME market and selling that SAME product category.
   - NEVER include the client's own domain or brand name.
   - Include at most ONE entry per root domain (no duplicates).
4. For each competitor and EVERY attribute in `decision_attributes`, judge `"Yes"` or `"No"` for whether that competitor typically provides a shopper-facing storefront filter for that attribute on its category listing page.
   - Reasonable retail filter synonyms count as `"Yes"` (e.g., Weatherproof/Water-resistant -> Waterproof; Lining -> Warm lining; Fit/Width -> Width).
   - Sort options and free-text search bars do NOT count as filters.
   - Provide a short `filter_note` (e.g., "Boot height filter" or "Not in filters").

Return ONLY valid JSON matching this exact structure:
{
  "market": "<short market label>",
  "category_label": "<concise lowercase category phrase>",
  "competitors": [
    {
      "name": "<competitor name>",
      "domain": "<competitor root domain>",
      "attributes": [
        {
          "attribute": "<exact attribute name from decision_attributes>",
          "status": "Yes" | "No",
          "filter_note": "<concise note>"
        }
      ]
    }
  ]
}"""


class CompetitorAuditRow(BaseModel):
    """Single internal working-table row (NEVER included in client deliverables)."""

    competitor: str
    url: str
    date_checked: str
    attribute: str
    status: AuditStatus
    filter_seen: str = ""


class SkippedCompetitorRecord(BaseModel):
    """Backend-only log of candidate competitors skipped due to blocks, errors, or unreadable pages."""

    competitor: str
    url: str
    status_code: int = 0
    reason: str


class CompetitorAuditReport(BaseModel):
    """Full backend-only audit artifact stored inside runs/<run_id>/competitor_filter_audit.*."""

    run_id: str
    discovery_mode: str = "auto"
    market: str
    category_label: str
    date_checked: str
    competitor_count: int
    checked_count: int
    rows: list[CompetitorAuditRow] = Field(default_factory=list)
    skipped_candidates: list[SkippedCompetitorRecord] = Field(default_factory=list)
    summary: CompetitorBenchmarkSummary


def _is_sort_or_noise_label(label: str) -> bool:
    cleaned = re.sub(r"\s+", " ", label or "").strip()
    if not cleaned or len(cleaned) > 55:
        return True
    if _SORT_CONTROL_RE.search(cleaned):
        return True
    if cleaned.lower() in {"search", "filter", "filters", "clear all", "reset", "apply", "view all"}:
        return True
    return False


def extract_competitor_filters(html: str) -> list[dict[str, Any]]:
    """Extract storefront filter facets & options from a competitor category page HTML."""
    soup = BeautifulSoup(html or "", "html.parser")
    facets = extract_listing_filters(soup)

    normalized: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for facet in facets:
        name = re.sub(r"\s+", " ", facet.name or "").strip()
        if _is_sort_or_noise_label(name):
            continue
        key = name.lower()
        if key in seen_names:
            continue
        seen_names.add(key)
        opts = [
            re.sub(r"\s+", " ", o).strip()
            for o in (facet.options or [])
            if str(o).strip()
        ][:50]
        normalized.append({"name": name, "options": opts})

    # Additive capture for <select>, [role='region'], and accordion/refinement filter controls
    for root in soup.select(
        "aside, [data-testid*='filter' i], [id*='filter' i], "
        "[class*='filter' i], [class*='facet' i], [class*='refinement' i], "
        "[data-testid*='facet' i], [data-component*='filter' i], [aria-label*='filter' i]"
    ):
        for sel in root.select("select"):
            sel_id = sel.get("id") or ""
            label_el = root.find("label", attrs={"for": sel_id}) if sel_id else None
            raw_name = (
                (label_el.get_text(" ", strip=True) if label_el else "")
                or sel.get("aria-label")
                or sel.get("name")
                or ""
            )
            name = re.sub(r"^filter\s+by\s+", "", re.sub(r"\s+", " ", raw_name).strip(), flags=re.I)
            if _is_sort_or_noise_label(name) or name.lower() in seen_names:
                continue
            opts = []
            for opt in sel.select("option"):
                txt = re.sub(r"\s*\(\d+\)\s*$", "", re.sub(r"\s+", " ", opt.get_text(" ", strip=True)).strip())
                if txt and txt.lower() not in {name.lower(), "all", "select", "any"} and txt not in opts:
                    opts.append(txt)
            if opts:
                seen_names.add(name.lower())
                normalized.append({"name": name, "options": opts[:50]})

        for region in root.select("[role='region'], [class*='refinement' i], [data-testid*='facet' i]"):
            heading_el = region.find(["h2", "h3", "h4", "button", "summary", "legend"])
            raw_name = (
                region.get("aria-label")
                or (heading_el.get_text(" ", strip=True) if heading_el else "")
            )
            name = re.sub(r"^filter\s+by\s+", "", re.sub(r"\s+", " ", raw_name).strip(), flags=re.I)
            if _is_sort_or_noise_label(name) or name.lower() in seen_names:
                continue
            opts = []
            for opt in region.select("label, a, li, button, span[class*='value' i]"):
                txt = re.sub(r"\s*\(\d+\)\s*$", "", re.sub(r"\s+", " ", opt.get_text(" ", strip=True)).strip())
                if txt and txt.lower() != name.lower() and txt not in opts:
                    opts.append(txt)
            if opts:
                seen_names.add(name.lower())
                normalized.append({"name": name, "options": opts[:50]})

        # Capture collapsed filter accordion trigger buttons (aria-controls*='filter' / refinement buttons)
        for btn in root.select("button[aria-controls*='filter' i], button[aria-controls*='facet' i], button[aria-expanded]"):
            raw_name = btn.get_text(" ", strip=True) or (btn.get("aria-label") or "")
            name = re.sub(r"^filter\s+by\s+", "", re.sub(r"\s+", " ", raw_name).strip(), flags=re.I)
            if _is_sort_or_noise_label(name) or name.lower() in seen_names:
                continue
            seen_names.add(name.lower())
            normalized.append({"name": name, "options": []})

    return normalized


def _has_listing_content(soup: BeautifulSoup) -> bool:
    """Detect whether a 200 HTML page actually rendered product listings rather than a JS/bot shell."""
    if soup.select(
        "article, [data-testid*='product' i], [class*='product-card' i], "
        "[class*='productCard' i], [itemtype*='Product' i]"
    ):
        return True
    pdp_links = soup.select("a[href*='/product'], a[href*='/products/'], a[href*='/p/'], a[href*='/dp/']")
    if len(pdp_links) >= 2:
        return True
    main_el = soup.find("main") or soup.body or soup
    text = re.sub(r"\s+", " ", main_el.get_text(" ", strip=True))
    return len(text) >= 400 and bool(re.search(r"([$€£₹]\s*\d+|\b\d+\s+(?:items|products|results|styles)\b)", text, re.I))


def _detect_unreadable_reason(resp: PageResponse, soup: BeautifulSoup | None = None, filters: list[dict[str, Any]] | None = None) -> str | None:
    """Return an explicit reason if the page is blocked, gated, or unreadable (NO bot-protection bypass)."""
    if resp.status_code == 0:
        return f"Fetch error ({resp.error or 'network/timeout'})"
    if resp.status_code in _BLOCKED_STATUS_CODES:
        return f"Blocked HTTP {resp.status_code}"
    if resp.status_code >= 500 or not resp.ok:
        return f"Unreadable HTTP {resp.status_code}"
    body = (resp.text or "").strip()
    if len(body) < 200:
        return "Empty or too-short response"

    parsed = soup or BeautifulSoup(body, "html.parser")
    lower_text = re.sub(r"\s+", " ", parsed.get_text(" ", strip=True)).lower()
    title_text = (parsed.title.get_text(" ", strip=True) if parsed.title else "").lower()
    combined = f"{title_text} {lower_text[:3000]}"
    has_filters = bool(filters)

    if not has_filters:
        for marker in _BOT_OR_LOGIN_MARKERS:
            if marker in combined and not _has_listing_content(parsed):
                return f"Blocked or gated ({marker})"
        if not _has_listing_content(parsed):
            return "Unreadable page (no storefront filters or product listings rendered)"

    return None


def _classify_competitor_filters(
    *,
    decision_attrs: list[AttributeSpec],
    observed_filters: list[dict[str, Any]],
    market: str,
    category_label: str,
    llm_client: Any,
) -> dict[str, tuple[Literal["Yes", "No"], str]]:
    """Classify which decision attributes are filterable from extracted storefront filters."""
    if not decision_attrs:
        return {}
    if not observed_filters:
        return {attr.name: ("No", "No matching filter on page") for attr in decision_attrs}

    payload = {
        "market": market,
        "category": category_label,
        "decision_attributes": [
            {
                "name": attr.name,
                "label": attr.label,
                "allowed_values": attr.allowed_values[:12],
            }
            for attr in decision_attrs
        ],
        "observed_filters": observed_filters[:45],
    }

    resp = call_phase2_json(
        llm_client,
        _COMPETITOR_FILTER_SYSTEM_PROMPT,
        payload,
        step_key="impact_report",
        operation="competitor_filter_check",
    )

    by_name: dict[str, tuple[Literal["Yes", "No"], str]] = {}
    attr_lookup = {a.name.lower(): a.name for a in decision_attrs}
    label_lookup = {a.label.lower(): a.name for a in decision_attrs if a.label}

    raw_results = resp.get("results") if isinstance(resp, dict) else None
    if isinstance(raw_results, list):
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            raw_attr = str(item.get("attribute") or "").strip()
            canonical = attr_lookup.get(raw_attr.lower()) or label_lookup.get(raw_attr.lower())
            if not canonical:
                continue
            raw_status = str(item.get("status") or "").strip().lower()
            status: Literal["Yes", "No"] = "Yes" if raw_status == "yes" else "No"
            filter_seen = re.sub(r"\s+", " ", str(item.get("filter_seen") or "")).strip()
            if status == "No" and not filter_seen:
                filter_seen = "Not in filters"
            by_name[canonical] = (status, filter_seen)

    for attr in decision_attrs:
        if attr.name not in by_name:
            by_name[attr.name] = ("No", "Not in filters")

    return by_name


def _escape_md_cell(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip().replace("|", "\\|")


def _write_internal_audit_files(run_ctx: RunContext, report: CompetitorAuditReport) -> None:
    """Persist backend-only competitor working tables inside runs/<run_id>/."""
    run_ctx.competitor_audit_json_path.write_text(
        report.model_dump_json(indent=2),
        encoding="utf-8",
    )

    lines = [
        f"# Competitor Filter Audit — {report.run_id}",
        "",
        f"- **Market:** {report.market}",
        f"- **Category:** {report.category_label}",
        f"- **Date checked:** {report.date_checked}",
        f"- **Competitors checked:** {report.checked_count} of {report.competitor_count}",
        "",
        "## Internal Working Table",
        "",
        "| Competitor | URL | Date checked | Attribute | Yes/No/Not checked | Filter name and values seen |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for row in report.rows:
        lines.append(
            f"| {_escape_md_cell(row.competitor)} | {_escape_md_cell(row.url)} | "
            f"{_escape_md_cell(row.date_checked)} | {_escape_md_cell(row.attribute)} | "
            f"{_escape_md_cell(row.status)} | {_escape_md_cell(row.filter_seen)} |"
        )

    if report.skipped_candidates:
        lines.extend(
            [
                "",
                "## Skipped / Blocked Candidates",
                "",
                "| Competitor | URL | HTTP Status | Reason Skipped |",
                "| :--- | :--- |---:| :--- |",
            ]
        )
        for skipped in report.skipped_candidates:
            lines.append(
                f"| {_escape_md_cell(skipped.competitor)} | {_escape_md_cell(skipped.url)} | "
                f"{skipped.status_code} | {_escape_md_cell(skipped.reason)} |"
            )

    run_ctx.competitor_audit_md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    csv_buf = io.StringIO()
    writer = csv.writer(csv_buf)
    writer.writerow(
        ["Competitor", "URL", "Date checked", "Attribute", "Yes/No/Not checked", "Filter name and values seen"]
    )
    for row in report.rows:
        writer.writerow([row.competitor, row.url, row.date_checked, row.attribute, row.status, row.filter_seen])
    run_ctx.competitor_audit_csv_path.write_text(csv_buf.getvalue(), encoding="utf-8")


def run_competitor_filter_check(
    *,
    run_ctx: RunContext,
    schema: CategorySchema,
    benchmark: CompetitorBenchmarkConfig,
    llm_client: Any,
    fetcher: ListingPageFetcher | None = None,
    checked_date: str | None = None,
    on_event: Callable[[str], None] | None = None,
) -> CompetitorBenchmarkSummary:
    """
    Check how many of the 5 team-supplied competitors offer storefront filters for each
    discovered decision attribute. Persists the internal-only working table to
    runs/<run_id>/competitor_filter_audit.* and returns ONLY anonymized aggregates.
    """
    def _emit(msg: str) -> None:
        if on_event is not None:
            on_event(msg)

    active_fetcher = fetcher or DirectHttpFetcher(timeout=25.0)
    date_label = checked_date or datetime.now(timezone.utc).strftime("%d %b %Y")
    decision_attrs = list(schema.decision_attrs)

    audit_rows: list[CompetitorAuditRow] = []
    checked_count = 0
    yes_counts: dict[str, int] = {attr.name: 0 for attr in decision_attrs}

    for entry in benchmark.competitors:
        resp = active_fetcher.fetch_page(entry.url)
        soup = BeautifulSoup(resp.text, "html.parser") if (resp.text and resp.ok) else None
        observed_filters = extract_competitor_filters(resp.text) if soup is not None and resp.ok else []
        unreadable_reason = _detect_unreadable_reason(resp, soup=soup, filters=observed_filters)

        if unreadable_reason is not None:
            _emit(f"Competitor page not checked ({unreadable_reason}); keeping competitor slots fixed.")
            for attr in decision_attrs:
                audit_rows.append(
                    CompetitorAuditRow(
                        competitor=entry.name,
                        url=entry.url,
                        date_checked=date_label,
                        attribute=attr.name,
                        status="Not checked",
                        filter_seen=unreadable_reason,
                    )
                )
            continue

        checked_count += 1
        try:
            verdicts = _classify_competitor_filters(
                decision_attrs=decision_attrs,
                observed_filters=observed_filters,
                market=benchmark.market,
                category_label=benchmark.category_label,
                llm_client=llm_client,
            )
        except Exception as exc:
            # Fail gracefully as Not checked for this competitor if classification call fails
            checked_count -= 1
            reason = f"Filter classification error: {exc}"
            for attr in decision_attrs:
                audit_rows.append(
                    CompetitorAuditRow(
                        competitor=entry.name,
                        url=entry.url,
                        date_checked=date_label,
                        attribute=attr.name,
                        status="Not checked",
                        filter_seen=reason,
                    )
                )
            continue

        for attr in decision_attrs:
            status, filter_seen = verdicts.get(attr.name, ("No", "Not in filters"))
            if status == "Yes":
                yes_counts[attr.name] = yes_counts.get(attr.name, 0) + 1
            audit_rows.append(
                CompetitorAuditRow(
                    competitor=entry.name,
                    url=entry.url,
                    date_checked=date_label,
                    attribute=attr.name,
                    status=status,
                    filter_seen=filter_seen,
                )
            )

    summary = CompetitorBenchmarkSummary(
        competitor_count=len(benchmark.competitors),
        checked_count=checked_count,
        market=benchmark.market,
        category_label=benchmark.category_label,
        checked_date=date_label,
        attributes=[
            CompetitorAttributeScore(
                attribute=attr.name,
                yes=yes_counts.get(attr.name, 0),
                checked=checked_count,
            )
            for attr in decision_attrs
        ],
    )

    internal_report = CompetitorAuditReport(
        run_id=run_ctx.run_id,
        discovery_mode="manual",
        market=benchmark.market,
        category_label=benchmark.category_label,
        date_checked=date_label,
        competitor_count=len(benchmark.competitors),
        checked_count=checked_count,
        rows=audit_rows,
        summary=summary,
    )
    _write_internal_audit_files(run_ctx, internal_report)

    return summary


_MULTI_PART_PUBLIC_SUFFIXES = frozenset({"co", "com", "org", "net", "gov", "ac", "edu"})


def _root_domain(url_or_domain: str) -> str:
    """Normalize a URL or host to its registrable root domain (e.g. www.next.co.uk -> next.co.uk)."""
    raw = str(url_or_domain or "").strip().lower()
    if not raw:
        return ""
    host = urlparse(raw).netloc if "://" in raw else raw.split("/")[0]
    host = host.split("@")[-1].split(":")[0].strip(".")
    if host.startswith("www."):
        host = host[4:]
    parts = [p for p in host.split(".") if p]
    if len(parts) <= 2:
        return host
    if len(parts[-1]) == 2 and parts[-2] in _MULTI_PART_PUBLIC_SUFFIXES and len(parts) >= 3:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _fallback_market_from_context(schema: CategorySchema, input_url: str) -> str:
    """Derive a clean non-hardcoded market fallback from TLD/currency only if LLM omits it."""
    host = urlparse(input_url or "").netloc.lower() or schema.domain.lower()
    tld = host.rsplit(".", 1)[-1] if "." in host else ""
    currency = (schema.currency_code or "").upper()
    if tld in {"uk", "co.uk"} or currency == "GBP":
        return "UK"
    if tld == "de" or currency == "EUR":
        return tld.upper() if len(tld) == 2 and tld != "com" else "European"
    if len(tld) == 2 and tld not in {"io", "ai", "co", "me"}:
        return tld.upper()
    if currency == "USD":
        return "US"
    return currency or "retail"


_DISALLOWED_SEARCH_PARAMS = frozenset({"q", "query", "search", "s", "k", "keyword", "keywords"})
_DISALLOWED_PATH_SEGMENTS = frozenset({"search", "find", "blog", "blogs", "magazine", "editorial", "news", "article", "articles"})


def _is_disallowed_competitor_url(url: str) -> bool:
    """Reject search pages, editorial/blog articles, and bare homepages from competitor candidates."""
    parsed = urlparse(url)
    path = (parsed.path or "").strip("/")
    if not path:
        return True
    segments = {seg.lower() for seg in path.split("/") if seg}
    if segments & _DISALLOWED_PATH_SEGMENTS:
        return True
    qs_keys = {k.lower() for k in parse_qs(parsed.query).keys()}
    if qs_keys & _DISALLOWED_SEARCH_PARAMS:
        return True
    return False


def discover_competitor_candidates(
    *,
    schema: CategorySchema,
    input_url: str,
    llm_client: Any,
    exclude_domains: list[str] | None = None,
    candidate_limit: int = 15,
) -> tuple[str, str, list[CompetitorEntry]]:
    """Use the brain LLM + live web search to find 12-15 real competing retailers for the input URL."""
    client_root = _root_domain(schema.domain or input_url)
    excluded_roots = {
        r
        for r in ([client_root] + [_root_domain(d) for d in (exclude_domains or [])])
        if r
    }

    payload = {
        "retailer_name": schema.retailer_name,
        "domain": schema.domain,
        "input_url": input_url,
        "category_name": schema.category_name,
        "currency_code": schema.currency_code,
        "exclude_domains": sorted(excluded_roots),
        "requested_candidates": max(10, min(candidate_limit, 20)),
    }

    resp = call_phase2_web_search(
        llm_client,
        _COMPETITOR_DISCOVERY_SYSTEM_PROMPT,
        payload,
        json_schema=_COMPETITOR_DISCOVERY_JSON_SCHEMA,
        schema_name="competitor_discovery",
        step_key="impact_report",
        operation="competitor_discovery",
        model_override=resolve_brain_model(llm_client),
    )

    market = re.sub(r"\s+", " ", str(resp.get("market") or "")).strip() or _fallback_market_from_context(schema, input_url)
    category_label = (
        re.sub(r"\s+", " ", str(resp.get("category_label") or schema.category_name)).strip().lower()
        or schema.category_name.lower()
    )

    candidates: list[CompetitorEntry] = []
    seen_roots: set[str] = set(excluded_roots)
    raw_comps = resp.get("competitors") if isinstance(resp, dict) else None
    if isinstance(raw_comps, list):
        for item in raw_comps:
            if not isinstance(item, dict):
                continue
            name = re.sub(r"\s+", " ", str(item.get("name") or "")).strip()
            url = str(item.get("url") or "").strip()
            if not name or not (url.startswith("https://") or url.startswith("http://")):
                continue
            if _is_disallowed_competitor_url(url):
                continue
            root = _root_domain(url)
            if not root or root in seen_roots:
                continue
            seen_roots.add(root)
            candidates.append(CompetitorEntry(name=name, url=url))

    return market, category_label, candidates


def run_automated_competitor_filter_check(
    *,
    run_ctx: RunContext,
    schema: CategorySchema,
    input_url: str,
    llm_client: Any,
    fetcher: ListingPageFetcher | None = None,
    target_count: int = 5,
    max_candidates: int = 15,
    checked_date: str | None = None,
    on_event: Callable[[str], None] | None = None,
) -> CompetitorBenchmarkSummary | None:
    """
    Automatically discover real competing retailers via live web search, verify each
    candidate's category URL through the Orchestrator (skipping blocked/unreadable sites),
    collect up to `target_count` working competitors, audit storefront filters vs
    `schema.decision_attrs`, write internal-only audit files, and return anonymized counts.
    """
    def _emit(msg: str) -> None:
        if on_event is not None:
            on_event(msg)

    active_fetcher = fetcher or OrchestratorListingFetcher(
        OrchestratorClient(OrchestratorConfig()),
        run_id=f"{run_ctx.run_id}-comp",
    )
    date_label = checked_date or datetime.now(timezone.utc).strftime("%d %b %Y")
    decision_attrs = list(schema.decision_attrs)

    tried_roots: list[str] = []
    seen_candidate_urls: set[str] = set()
    selected_rows: list[CompetitorAuditRow] = []
    skipped_candidates: list[SkippedCompetitorRecord] = []
    yes_counts: dict[str, int] = {attr.name: 0 for attr in decision_attrs}
    selected_count = 0
    probes_done = 0

    market = _fallback_market_from_context(schema, input_url)
    category_label = schema.category_name.lower()

    # Up to 2 discovery passes (initial batch + at most 1 refill pass if blocked sites exhaust candidates)
    for round_idx in range(2):
        if selected_count >= target_count or probes_done >= max_candidates:
            break
        m_found, c_found, candidates = discover_competitor_candidates(
            schema=schema,
            input_url=input_url,
            llm_client=llm_client,
            exclude_domains=tried_roots,
            candidate_limit=max_candidates,
        )
        if round_idx == 0:
            market = m_found or market
            category_label = c_found or category_label

        if not candidates:
            break

        for entry in candidates:
            if selected_count >= target_count or probes_done >= max_candidates:
                break
            norm_url = entry.url.rstrip("/").lower()
            if norm_url in seen_candidate_urls:
                continue
            seen_candidate_urls.add(norm_url)
            root = _root_domain(entry.url)
            if root and root not in tried_roots:
                tried_roots.append(root)

            probes_done += 1
            resp = active_fetcher.fetch_page(entry.url)
            soup = BeautifulSoup(resp.text, "html.parser") if (resp.text and resp.ok) else None
            observed_filters = extract_competitor_filters(resp.text) if (soup is not None and resp.ok) else []
            unreadable_reason = _detect_unreadable_reason(resp, soup=soup, filters=observed_filters)

            if unreadable_reason is None and len(observed_filters) == 0:
                unreadable_reason = "No storefront filters rendered on category page"
            elif unreadable_reason is None and len(observed_filters) < 3:
                unreadable_reason = (
                    f"Insufficient storefront filters rendered ({len(observed_filters)} facet(s) detected)"
                )

            if unreadable_reason is not None:
                skipped_candidates.append(
                    SkippedCompetitorRecord(
                        competitor=entry.name,
                        url=entry.url,
                        status_code=resp.status_code,
                        reason=unreadable_reason,
                    )
                )
                _emit(f"Skipping inaccessible/unusable candidate ({unreadable_reason}); checking next candidate.")
                continue

            try:
                verdicts = _classify_competitor_filters(
                    decision_attrs=decision_attrs,
                    observed_filters=observed_filters,
                    market=market,
                    category_label=category_label,
                    llm_client=llm_client,
                )
            except Exception as exc:
                skipped_candidates.append(
                    SkippedCompetitorRecord(
                        competitor=entry.name,
                        url=entry.url,
                        status_code=resp.status_code,
                        reason=f"Filter classification error: {exc}",
                    )
                )
                continue

            selected_count += 1
            for attr in decision_attrs:
                status, filter_seen = verdicts.get(attr.name, ("No", "Not in filters"))
                if status == "Yes":
                    yes_counts[attr.name] = yes_counts.get(attr.name, 0) + 1
                selected_rows.append(
                    CompetitorAuditRow(
                        competitor=entry.name,
                        url=entry.url,
                        date_checked=date_label,
                        attribute=attr.name,
                        status=status,
                        filter_seen=filter_seen,
                    )
                )

    summary = CompetitorBenchmarkSummary(
        competitor_count=target_count,
        checked_count=selected_count,
        market=market,
        category_label=category_label,
        checked_date=date_label,
        attributes=[
            CompetitorAttributeScore(
                attribute=attr.name,
                yes=yes_counts.get(attr.name, 0),
                checked=selected_count,
            )
            for attr in decision_attrs
        ],
    )

    internal_report = CompetitorAuditReport(
        run_id=run_ctx.run_id,
        discovery_mode="auto",
        market=market,
        category_label=category_label,
        date_checked=date_label,
        competitor_count=target_count,
        checked_count=selected_count,
        rows=selected_rows,
        skipped_candidates=skipped_candidates,
        summary=summary,
    )
    _write_internal_audit_files(run_ctx, internal_report)

    return summary


def run_llm_only_competitor_filter_check(
    *,
    run_ctx: RunContext,
    schema: CategorySchema,
    input_url: str,
    llm_client: Any,
    target_count: int = 5,
    checked_date: str | None = None,
    on_event: Callable[[str], None] | None = None,
) -> CompetitorBenchmarkSummary | None:
    """
    Lightweight fallback: identify top competitors and estimate category filter support
    in a single chat/completions call on the bulk model (gpt-6-luna) with zero scraping
    or live web searches. Competitor identities remain strictly backend-only.
    """
    def _emit(msg: str) -> None:
        if on_event is not None:
            on_event(msg)

    decision_attrs = list(schema.decision_attrs)
    if not decision_attrs:
        return None

    target_limit = max(1, target_count)
    client_root = _root_domain(schema.domain or input_url)
    client_name_norm = re.sub(r"[^a-z0-9]+", "", (schema.retailer_name or "").lower())
    bulk_model = llm_client.config.effective_phase2_model

    payload = {
        "retailer_name": schema.retailer_name,
        "domain": schema.domain,
        "input_url": input_url,
        "category_name": schema.category_name,
        "currency_code": schema.currency_code,
        "target_count": target_limit,
        "decision_attributes": [
            {
                "name": attr.name,
                "label": attr.label or attr.name,
                "allowed_values": attr.allowed_values[:10],
            }
            for attr in decision_attrs
        ],
    }

    _emit(f"Estimating {target_limit}-competitor filter benchmark via {bulk_model}...")
    resp = call_phase2_json(
        llm_client,
        _COMPETITOR_LLM_ONLY_SYSTEM_PROMPT,
        payload,
        step_key="impact_report",
        operation="competitor_llm_estimate",
        model_override=bulk_model,
    )

    market = str(resp.get("market") or "").strip() or _fallback_market_from_context(schema, input_url)
    category_label = str(resp.get("category_label") or "").strip() or schema.category_name.lower()
    date_label = checked_date or datetime.now(timezone.utc).strftime("%d %b %Y")

    attr_lookup: dict[str, str] = {}
    for attr in decision_attrs:
        attr_lookup[attr.name.lower()] = attr.name
        if attr.label:
            attr_lookup[attr.label.lower()] = attr.name

    seen_roots: set[str] = {client_root} if client_root else set()
    seen_names: set[str] = set()
    selected_count = 0
    yes_counts: dict[str, int] = {attr.name: 0 for attr in decision_attrs}
    audit_rows: list[CompetitorAuditRow] = []

    raw_competitors = resp.get("competitors")
    if not isinstance(raw_competitors, list):
        raw_competitors = []

    for item in raw_competitors:
        if selected_count >= target_limit:
            break
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        raw_domain = str(item.get("domain") or item.get("url") or "").strip()
        if not name:
            continue
        name_norm = re.sub(r"[^a-z0-9]+", "", name.lower())
        if client_name_norm and name_norm == client_name_norm:
            continue
        root = _root_domain(raw_domain)
        if root and root in seen_roots:
            continue
        if name.lower() in seen_names:
            continue

        seen_names.add(name.lower())
        if root:
            seen_roots.add(root)

        resolved_url = (
            raw_domain
            if raw_domain.startswith(("http://", "https://"))
            else (f"https://{root}" if root else "")
        )

        per_attr: dict[str, tuple[Literal["Yes", "No"], str]] = {}
        raw_attrs = item.get("attributes")
        if isinstance(raw_attrs, list):
            for entry in raw_attrs:
                if not isinstance(entry, dict):
                    continue
                canonical = attr_lookup.get(str(entry.get("attribute") or "").strip().lower())
                if not canonical:
                    continue
                raw_st = str(entry.get("status") or "").strip().lower()
                is_yes = raw_st in {"yes", "true", "1"}
                note = str(entry.get("filter_note") or entry.get("filter_seen") or "").strip()
                per_attr[canonical] = (
                    "Yes" if is_yes else "No",
                    note or ("Estimated in filters" if is_yes else "Not in filters"),
                )

        selected_count += 1
        for attr in decision_attrs:
            status, note = per_attr.get(attr.name, ("No", "Not in filters"))
            if status == "Yes":
                yes_counts[attr.name] = yes_counts.get(attr.name, 0) + 1
            audit_rows.append(
                CompetitorAuditRow(
                    competitor=name,
                    url=resolved_url,
                    date_checked=date_label,
                    attribute=attr.name,
                    status=status,
                    filter_seen=note,
                )
            )

    if selected_count == 0:
        return None

    summary = CompetitorBenchmarkSummary(
        competitor_count=target_limit,
        checked_count=selected_count,
        market=market,
        category_label=category_label,
        checked_date=date_label,
        attributes=[
            CompetitorAttributeScore(
                attribute=attr.name,
                yes=yes_counts.get(attr.name, 0),
                checked=selected_count,
            )
            for attr in decision_attrs
        ],
    )

    internal_report = CompetitorAuditReport(
        run_id=run_ctx.run_id,
        discovery_mode="llm_only",
        market=market,
        category_label=category_label,
        date_checked=date_label,
        competitor_count=target_limit,
        checked_count=selected_count,
        rows=audit_rows,
        skipped_candidates=[],
        summary=summary,
    )
    _write_internal_audit_files(run_ctx, internal_report)

    return summary
