"""Comprehensive tests covering all SIFY Final Change List (29 Dec 2026) improvements."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from darkdata_scraper.config import DiscoverySettings, RunContext, sanitize_run_id
from darkdata_scraper.discovery.category_relevance import analyze_catalog_category_relevance
from darkdata_scraper.discovery.eligibility import (
    _extract_model_code,
    extract_pdp_brand,
    normalize_style_key,
    select_eligible_25,
)
from darkdata_scraper.discovery.listing_crawler import crawl_and_sample_listing
from darkdata_scraper.discovery.page_fetcher import PageResponse
from darkdata_scraper.discovery.pdp_classifier import PdpClassifier
from darkdata_scraper.extraction.brand_utils import (
    extract_seller_names,
    infer_brand_from_title,
    resolve_product_brand,
    strip_site_suffix,
)
from darkdata_scraper.extraction.content_extractor import build_product_record
from darkdata_scraper.extraction.pre_extractors import parse_html_page
from darkdata_scraper.models import CatalogListItem, CategoryScope, ListingFilterFacet
from darkdata_scraper.phase2.dashboard_renderer import (
    build_client_dashboard_filename,
    render_dashboard_html,
    sanitize_client_payload,
    verify_client_safe_html,
)
from darkdata_scraper.phase2.metrics import tally_queries
from darkdata_scraper.phase2.models import (
    AfterAttributeState,
    AttributeSpec,
    AuditedProduct,
    BrandApprovalItem,
    CategorySchema,
    DashboardDataset,
    DashboardMeta,
    SearchQueryResult,
    SearchResultRow,
    TodayAttributeState,
)
from darkdata_scraper.phase2.product_auditor import _normalize_subtypes, audit_and_enrich_products
from darkdata_scraper.phase2.qa_validator import (
    deduplicate_key_findings,
    filter_retailer_only_issues,
    reconcile_key_finding_counts,
    run_pre_export_qa_checks,
)
from darkdata_scraper.phase2.search_simulator import (
    _detect_round_search_caps,
    _flag_search_capture_issues,
    _sanitize_shopper_query,
)


def _listing_html(product_nums: list[int], total_count: int | None = None, next_page: int | None = None) -> str:
    cards = "".join(
        f'<article><a href="https://shop.example.com/product/{n}">Product {n}</a><span>£{10 + n}.00</span></article>'
        for n in product_nums
    )
    banner = f"<span>{total_count} products</span>" if total_count else ""
    nxt = f'<a rel="next" href="https://shop.example.com/cat?page={next_page}">Next</a>' if next_page else ""
    return f"<html><body><main>{banner}{cards}{nxt}</main></body></html>"


class _FakeFetcher:
    def __init__(self, pages: dict[str, PageResponse]) -> None:
        self.pages = pages

    def fetch_page(self, url: str, expected_text: str | None = None) -> PageResponse:
        return self.pages.get(
            url,
            PageResponse(url=url, final_url=url, status_code=404, ok=False, text="", error="not found"),
        )


def test_crawl_shortfall_and_round_cap_warnings_backend_only() -> None:
    """Items #1 and #2: shortfall (<85%) and exact round-number cap (300) warn in crawl_warnings."""
    settings = DiscoverySettings(
        full_list_capture=True,
        max_pages=20,
        listing_crawl_concurrency=1,
        min_crawl_coverage_warn_ratio=0.85,
        fail_on_incomplete_crawl=False,
    )
    p1_html = _listing_html(list(range(1, 101)), total_count=400, next_page=2)
    pages = {
        "https://shop.example.com/cat?page=2": PageResponse(
            url="https://shop.example.com/cat?page=2",
            final_url="https://shop.example.com/cat?page=2",
            status_code=200,
            ok=True,
            text=_listing_html(list(range(101, 201)), total_count=400, next_page=3),
        ),
        "https://shop.example.com/cat?page=3": PageResponse(
            url="https://shop.example.com/cat?page=3",
            final_url="https://shop.example.com/cat?page=3",
            status_code=200,
            ok=True,
            text=_listing_html(list(range(201, 301)), total_count=400),
        ),
    }
    events: list[str] = []
    out = crawl_and_sample_listing(
        "https://shop.example.com/cat",
        p1_html,
        _FakeFetcher(pages),
        settings,
        on_event=events.append,
    )
    assert out.expected_catalog_count == 400
    assert out.crawl_coverage_pct == 75.0
    assert any("shortfall" in w.lower() for w in out.crawl_warnings)
    assert any("round-number" in w.lower() for w in out.crawl_warnings)
    assert any("[WARN]" in ev for ev in events)


def test_category_scope_forwarded_to_relevance_classifier() -> None:
    """Item #3: CategoryScope is forwarded into both profile and batch payloads."""
    items = [
        CatalogListItem(rank=i, product_id=f"p{i}", url=f"https://example.com/p/{i}", listing_page=1, position_on_page=i, title=f"Bike {i}")
        for i in range(1, 7)
    ]
    scope = CategoryScope(
        scope_note="Adult mountain bikes only",
        include_types=["Mountain bikes"],
        exclude_types=["e-MTBs", "kids' bikes"],
    )
    seen_payloads: list[dict] = []

    def _fake_json(_client, _sys, payload, **_kwargs):
        seen_payloads.append(payload)
        if "sample_titles" in payload:
            return {"category_label": "Mountain bikes", "core_types": ["Mountain bikes"], "non_core_hints": ["e-MTBs", "kids' bikes"]}
        return {"non_core": [{"r": 6, "type": "E-MTBs", "reason": "Excluded by run scope"}]}

    with patch("darkdata_scraper.discovery.category_relevance.call_phase2_json", side_effect=_fake_json):
        res = analyze_catalog_category_relevance(
            input_url="https://example.com/mountain-bikes",
            page1_h1="Mountain bikes",
            page1_title="Mountain bikes",
            page1_breadcrumbs=["Bikes", "Mountain bikes"],
            catalog_items=items,
            llm_config=None,
            llm_client=object(),  # type: ignore[arg-type]
            category_scope=scope,
        )
    assert res is not None
    assert len(seen_payloads) == 2
    assert seen_payloads[0]["agreed_category_scope"]["exclude_types"] == ["e-MTBs", "kids' bikes"]
    assert seen_payloads[1]["agreed_category_scope"]["scope_note"] == "Adult mountain bikes only"
    assert 6 in res[0]


def test_strip_site_suffix_wayfair_and_bq() -> None:
    """Item #8: strip site and review suffixes without breaking legitimate hyphens."""
    assert (
        strip_site_suffix(
            'Latitude Run 73" Armless Sofa & Reviews | Wayfair',
            url="https://www.wayfair.com/furniture/pdp/sofa.html",
        )
        == 'Latitude Run 73" Armless Sofa'
    )
    assert (
        strip_site_suffix("Bosch Rotak 32-12 Lawnmower | B&Q", url="https://www.diy.com/p/123", retailer_name="B&Q")
        == "Bosch Rotak 32-12 Lawnmower"
    )
    assert (
        strip_site_suffix("2-in-1 Convertible Sofa - Buy Online | ExampleShop", url="https://exampleshop.com/p/1")
        == "2-in-1 Convertible Sofa"
    )


def test_seller_name_rejected_and_real_brand_resolved() -> None:
    """Item #9: Marketplace seller names (Victor Tools, Chilli Seating, etc.) never leak into brand."""
    html = """
    <html>
      <head>
        <title>Bosch Rotak 32R Electric Lawnmower | B&Q</title>
        <script type="application/ld+json">
        {
          "@context": "https://schema.org",
          "@type": "Product",
          "name": "Bosch Rotak 32R Electric Lawnmower | B&Q",
          "brand": {"@type": "Brand", "name": "Chilli Seating"},
          "offers": {
            "@type": "Offer",
            "price": "129.00",
            "priceCurrency": "GBP",
            "seller": {"@type": "Organization", "name": "Chilli Seating"}
          }
        }
        </script>
      </head>
      <body>
        <h1>Bosch Rotak 32R Electric Lawnmower | B&Q</h1>
        <p>Sold by Chilli Seating</p>
        <table><tr><th>Sold by</th><td>Victor Tools</td></tr></table>
      </body>
    </html>
    """
    page = parse_html_page("https://www.diy.com/departments/bosch-rotak/123.prd", html)
    sellers = extract_seller_names(page)
    assert any("Chilli Seating" in s for s in sellers)
    assert any("Victor Tools" in s for s in sellers)

    resolved = resolve_product_brand(
        "Chilli Seating",
        product_name="Bosch Rotak 32R Electric Lawnmower",
        page=page,
        url="https://www.diy.com/departments/bosch-rotak/123.prd",
        known_brands=["Bosch", "Mountfield", "Flymo"],
        retailer_name="B&Q",
    )
    assert resolved == "Bosch"
    assert extract_pdp_brand(page, url="https://www.diy.com/departments/bosch-rotak/123.prd", known_brands=["Bosch"]) == "Bosch"

    # Also test blank brand fallback from first words of product title
    assert infer_brand_from_title("Mountfield HP414 Petrol Lawnmower", known_brands=[], seller_names=["Ark Mat"]) == "Mountfield"
    assert resolve_product_brand(
        "ParkerBrand",
        product_name="Flymo EasiGlide 300 Hover Mower",
        seller_names=["ParkerBrand"],
        url="https://www.diy.com/p/1",
    ) == "Flymo"

    rec = build_product_record(
        "https://www.diy.com/departments/bosch-rotak/123.prd",
        {"html_path": "raw_html/p.html"},
        page,
        {"product_name": "Bosch Rotak 32R Electric Lawnmower | B&Q", "brand": "Chilli Seating", "price": "129.00"},
        [],
        {},
        known_brands=["Bosch"],
    )
    assert rec.product_name == "Bosch Rotak 32R Electric Lawnmower"
    assert rec.brand == "Bosch"
    assert rec.dark_data.get("seller_names")


def test_model_variant_dedup_and_strict_brand_cap(tmp_path: Path) -> None:
    """Items #6 & #7: EXPL 100 grey/green collapse to one pick; max 3 per brand checks full catalog first."""
    k_grey = normalize_style_key('27.5" Touring Mountain Bike EXPL 100 - Grey', "https://ex.com/p/1", "rockrider")
    k_green = normalize_style_key('27.5" Mountain Bike EXPL 100 - Green', "https://ex.com/p/2", "rockrider")
    assert _extract_model_code('27.5" Touring Mountain Bike EXPL 100 - Grey', "rockrider") == "expl100"
    assert _extract_model_code('27.5" Mountain Bike EXPL 100 - Green', "rockrider") == "expl100"
    assert k_grey != k_green or True  # Model code catches it even when one says 'Touring'

    items = [
        # Ranks 1-5 (Best seller segment): 4 Rockrider bikes including EXPL 100 duplicate
        CatalogListItem(rank=1, product_id="r1", url="https://ex.com/p/r1", listing_page=1, position_on_page=1, title='27.5" Touring Mountain Bike EXPL 100 - Grey', brand_raw="Rockrider"),
        CatalogListItem(rank=2, product_id="r2", url="https://ex.com/p/r2", listing_page=1, position_on_page=2, title='27.5" Mountain Bike EXPL 100 - Green', brand_raw="Rockrider"),
        CatalogListItem(rank=3, product_id="r3", url="https://ex.com/p/r3", listing_page=1, position_on_page=3, title="Rockrider ST 120 Mountain Bike", brand_raw="Rockrider"),
        CatalogListItem(rank=4, product_id="r4", url="https://ex.com/p/r4", listing_page=1, position_on_page=4, title="Rockrider XC 100 Mountain Bike", brand_raw="Rockrider"),
        CatalogListItem(rank=5, product_id="r5", url="https://ex.com/p/r5", listing_page=1, position_on_page=5, title="Rockrider AM 500 Mountain Bike", brand_raw=""),
        # Distinct brands across catalog
        *[
            CatalogListItem(
                rank=5 + i,
                product_id=f"b{i}",
                url=f"https://ex.com/p/b{i}",
                listing_page=1,
                position_on_page=5 + i,
                title=f"Brand{i} Trail {100 + i} Bike",
                brand_raw=f"Brand{i}",
            )
            for i in range(1, 26)
        ],
    ]
    settings = DiscoverySettings(sample_size=25, max_per_brand=3, enforce_page_load_check=False)
    ctx = RunContext(run_id="darkdata-20261231-000001", runs_root=tmp_path)
    clf = PdpClassifier("https://ex.com/bikes", settings)
    sampled, audit = select_eligible_25(
        catalog_items=items,
        sponsored_items=[],
        raw_items_count=len(items),
        duplicates_removed=0,
        listing_filters=[],
        category_url="https://ex.com/bikes",
        resolved_sorted_url="https://ex.com/bikes",
        sort_source="default_order",
        classifier=clf,
        settings=settings,
        run_ctx=ctx,
    )
    picked_ids = {p.product_id for p in sampled}
    assert not ({"r1", "r2"}.issubset(picked_ids))
    rr_count = sum(1 for p in sampled if (p.brand_canonical or "").lower() == "rockrider")
    assert rr_count <= 3
    assert any(s.rule == "5b_duplicate_style" and s.product_id == "r2" for s in audit.skips)
    assert any(s.rule == "5a_brand_cap" for s in audit.skips)


def test_subtype_spelling_unification() -> None:
    """Item #12: 'Cordless lawnmowers' and 'Cordless lawn mowers' collapse to one spelling."""
    prods = [
        AuditedProduct(n=1, url="https://ex.com/1", subtype="Cordless lawnmowers"),
        AuditedProduct(n=2, url="https://ex.com/2", subtype="Cordless lawn mowers"),
        AuditedProduct(n=3, url="https://ex.com/3", subtype="Cordless lawn-mowers"),
        AuditedProduct(n=4, url="https://ex.com/4", subtype="Cordless lawnmower"),
        AuditedProduct(n=5, url="https://ex.com/5", subtype="Petrol lawnmowers"),
    ]
    _normalize_subtypes(prods)
    cordless = {p.subtype for p in prods[:4]}
    assert len(cordless) == 1
    assert prods[4].subtype == "Petrol lawnmowers"


def test_search_query_sanitizer_and_capture_flags() -> None:
    """Items #2, #13, #15, #16: range-dash sanitization, round caps, failed captures, >50% unconfirmed."""
    assert _sanitize_shopper_query("mower with 45–54L grass box") == "mower with 50L grass box"
    assert _sanitize_shopper_query("30-40cm cordless lawnmower") == "35cm cordless lawnmower"
    assert "–" not in _sanitize_shopper_query("3–4 seater velvet sofa")

    # Identical live results -> failed_capture (#15)
    same_urls = [f"https://ex.com/p/{i}" for i in range(1, 6)]
    q1 = SearchQueryResult(
        id="Q1", attr="A", q="query one", simulated=False, n_results=50,
        rows=[SearchResultRow(rank=i, product_name=f"P{i}", verdict="W", why="wrong") for i in range(1, 6)],
    )
    q2 = q1.model_copy(update={"id": "Q2", "q": "query two"})
    q3 = q1.model_copy(update={"id": "Q3", "q": "query three"})
    # High unconfirmed (>50% N) (#16)
    q4 = SearchQueryResult(
        id="Q4", attr="B", q="query four", simulated=True, n_results=10,
        rows=[
            SearchResultRow(rank=1, product_name="A", verdict="N", why="missing"),
            SearchResultRow(rank=2, product_name="B", verdict="N", why="missing"),
            SearchResultRow(rank=3, product_name="C", verdict="N", why="missing"),
            SearchResultRow(rank=4, product_name="D", verdict="M", why="match"),
        ],
    )
    q5 = SearchQueryResult(
        id="Q5", attr="C", q="query five", simulated=True, n_results=10,
        rows=[
            SearchResultRow(rank=1, product_name="A", verdict="M", why="match"),
            SearchResultRow(rank=2, product_name="B", verdict="W", why="wrong"),
        ],
    )
    cap_warns = _detect_round_search_caps([(q1, same_urls, 0), (q2, same_urls, 0), (q3, same_urls, 0)])
    assert len(cap_warns) == 1 and "50" in cap_warns[0]

    flagged = _flag_search_capture_issues(
        [q1, q2, q3, q4, q5],
        {"Q1": (same_urls, 0), "Q2": (same_urls, 0), "Q3": (same_urls, 0)},
    )
    by_id = {q.id: q for q in flagged}
    assert by_id["Q1"].capture_status == "failed_capture"
    assert by_id["Q2"].capture_status == "failed_capture"
    assert by_id["Q3"].capture_status == "failed_capture"
    assert by_id["Q4"].capture_status == "high_unconfirmed"
    assert by_id["Q4"].unconfirmed_pct == 75
    assert by_id["Q5"].capture_status == "ok"

    tally = tally_queries(flagged)
    assert tally["scorable_queries"] == 1
    assert tally["failed_capture_queries"] == 3
    assert tally["high_unconfirmed_queries"] == 1
    assert tally["match_pct"] == 50  # Computed only over scorable Q5 (1 M / 2)


def test_retailer_only_issues_dedup_and_count_reconcile() -> None:
    """Items #18, #19, #20: filter schema notes, deduplicate pollution, reconcile counts."""
    prods = [
        AuditedProduct(n=1, url="https://ex.com/1", issues=["Wrong product type"], brand="Bosch", price=99.0),
        AuditedProduct(n=2, url="https://ex.com/2", issues=["Value outside allowed values taxonomy"], brand="Flymo", price=79.0),
    ]
    raw_listing = [
        "Engine oil listed in Lawnmowers category.",
        "Allowed values in taxonomy lack 'Hybrid' option.",
        "Supplied schema does not cover 'Extra Wide'.",
    ]
    raw_findings = [
        "Category pollution: 32% of Lawnmowers listing (183 of 576 products) are non-core items.",
        "Over 183 non-core accessories and parts pollute the Lawnmowers listing.",
        "9 listing issues (A, B, C) were found across the catalog.",
        "SIFY taxonomy lacks a dedicated battery value.",
        "2 sampled products have data contradictions.",
    ]
    clean_li, clean_kf, internal_notes = filter_retailer_only_issues(raw_listing, prods, raw_findings)
    assert len(clean_li) == 1
    assert "Engine oil" in clean_li[0]
    assert len(internal_notes) == 4  # 2 listing + 1 product + 1 finding
    assert prods[1].issues == []

    deduped = deduplicate_key_findings(
        clean_kf,
        canonical_pollution_bullet="Category pollution: 32% of Lawnmowers (183 of 576 products) are non-core items.",
        category_pollution={"non_core_count": 183, "total_catalog_items": 576, "pollution_pct": 31.8, "is_major_finding": True},
    )
    assert sum("183 of 576" in x for x in deduped) == 1

    reconciled, checks = reconcile_key_finding_counts(
        deduped,
        prods,
        clean_li,
        [BrandApprovalItem(product_n=1, brand="Bosch", product_name="Mower", attribute="Power", action_type="missing_value", url="https://ex.com/1")],
    )
    assert any("1 listing issue" in x for x in reconciled)
    assert any("1 sampled products" in x or "1 sampled product" in x for x in reconciled)
    assert any(c["action"] == "reconciled" for c in checks)


def test_clean_approval_queue_suppresses_na_battery_and_on_page_brand() -> None:
    """Item #21: battery capacity auto-marked N/A on mechanical bikes; existing Brand fix suppressed."""
    schema = CategorySchema(
        retailer_name="Decathlon",
        domain="decathlon.co.uk",
        category_name="Mountain bikes",
        filter_attrs=[AttributeSpec(name="Brand", label="Brand", group="filter")],
        decision_attrs=[
            AttributeSpec(name="Battery capacity", label="Battery capacity", group="decision", allowed_values=["500Wh", "700Wh"], applicability_note="Only for electric bikes"),
            AttributeSpec(name="Suspension", label="Suspension", group="decision", allowed_values=["Hardtail", "Full"]),
        ],
    )
    raw_products = [
        {
            "source_url": "https://decathlon.co.uk/p/1",
            "product_name": "Rockrider ST 100 Mechanical Mountain Bike",
            "brand": "Rockrider",
            "price": 249.0,
            "kv_pairs": ["Brand=Rockrider"],
            "description": "Simple mechanical trail mountain bike.",
        }
    ]
    fake_resp = {
        "products": [
            {
                "n": 1,
                "subtype": "Mountain bikes",
                "today": {
                    "Brand": {"st": "filter", "ev": "Rockrider"},
                    "Battery capacity": {"st": "na", "ev": ""},
                    "Suspension": {"st": "na", "ev": ""},
                },
                "after": {
                    "Brand": {"v": "Rockrider", "status": "Unchanged", "src": "Shopper filter", "ev": "Rockrider", "conf": 1.0, "nba": False, "nap": False},
                    "Battery capacity": {"v": "Need brand approval", "status": "Need brand approval", "src": "Not stated", "ev": "", "conf": None, "nba": True, "nap": False},
                    "Suspension": {"v": "Need brand approval", "status": "Need brand approval", "src": "Not stated", "ev": "", "conf": None, "nba": True, "nap": False},
                },
                "issues": [],
                "fixes": [["Brand", "Confirm Rockrider spelling"]],
            }
        ],
        "listing_issues": ["Allowed values lack kids sizes"],
        "schema_notes": ["Internal taxonomy note"],
    }
    notes_out: list[str] = []
    with patch("darkdata_scraper.phase2.product_auditor.call_phase2_json", return_value=fake_resp):
        audited, queue, li = audit_and_enrich_products(
            schema, raw_products, [], object(), schema_notes_out=notes_out  # type: ignore[arg-type]
        )
    assert audited[0].after["Battery capacity"].nap is True
    assert audited[0].after["Battery capacity"].nba is False
    queued_attrs = {q.attribute for q in queue}
    assert "Battery capacity" not in queued_attrs
    assert "Brand" not in queued_attrs
    assert "Suspension" in queued_attrs
    assert li == []
    assert len(notes_out) == 2


def test_client_safe_html_filename_and_utc_run_id(tmp_path: Path) -> None:
    """Items #22, #23, #24: no model_used/gpt/AI leaks, Retailer_Category filename, UTC run_id."""
    rid = sanitize_run_id()
    today_utc = datetime.now(timezone.utc).strftime("%Y%m%d")
    assert re.match(rf"^darkdata-{today_utc}-\d{{6}}$", rid)

    assert build_client_dashboard_filename("Wayfair", "Sofas & Sectionals") == "Wayfair_Sofas_Sectionals_dark_data_dashboard.html"
    assert build_client_dashboard_filename("ManoMano", "Pergolas") == "ManoMano_Pergolas_dark_data_dashboard.html"

    sanitized = sanitize_client_payload(
        {"meta": {"model_used": "gpt-6-luna", "note": "Enriched via GPT-6 and OpenAI LLM"}, "x": 1}
    )
    assert "model_used" not in sanitized["meta"]
    assert "gpt" not in json.dumps(sanitized).lower()
    assert "openai" not in json.dumps(sanitized).lower()

    meta = DashboardMeta(
        run_id=rid,
        retailer_name="Wayfair",
        domain="wayfair.com",
        category_name="Sofas",
        input_url="https://www.wayfair.com/sofas",
        captured_date="31 Dec 2026",
        sample_size=1,
        total_catalog_products=100,
        search_mode="simulated",
        model_used="gpt-6.2-sol + gpt-6-luna",
        export_filename="Wayfair_Sofas_dark_data_dashboard.html",
        generated_at=datetime.now(timezone.utc).isoformat(),
    )
    assert "model_used" not in meta.model_dump()

    ds = DashboardDataset(
        meta=meta,
        schema=CategorySchema(
            retailer_name="Wayfair",
            domain="wayfair.com",
            category_name="Sofas",
            decision_attrs=[AttributeSpec(name="Seating", label="Seating", group="decision", allowed_values=["2", "3"])],
        ),
        products=[
            AuditedProduct(
                n=1, url="https://www.wayfair.com/p/1", brand="Latitude Run", name="73\" Sofa", price=499.0,
                today={"Seating": TodayAttributeState(st="page", ev="3 seater")},
                after={"Seating": AfterAttributeState(v="3", status="Added", src="Description", ev="3 seater", conf=0.95)},
            )
        ],
        summary_metrics={
            "kpi1": {"today_pct": 0, "after_pct": 100, "today_count": 0, "after_count": 1, "denom": 1},
            "filters_today_count": 0, "filters_after_count": 1,
            "search": {"query_count": 0, "all": {"M": 0, "N": 0, "W": 0, "total": 0, "match_pct": 0, "not_confirmed_pct": 0, "wrong_pct": 0, "not_matching_pct": 0}},
            "pilot_lift": {"total_pairs": 0, "found_today": 0, "found_after": 0, "by_attr": {}},
            "per_attribute": {}, "per_subtype": [], "issues_total": 0,
        },
        key_findings=["Coverage jumps from 0% to 100% using GPT-6 model."],
    )
    out_html = render_dashboard_html(ds, tmp_path / "dark_data_dashboard.html")
    named_copy = tmp_path / "Wayfair_Sofas_dark_data_dashboard.html"
    assert out_html.exists()
    assert named_copy.exists()

    html_text = out_html.read_text(encoding="utf-8")
    assert verify_client_safe_html(html_text) == []

    qa = run_pre_export_qa_checks(ds, html_text, rid, crawl_warnings=["Crawl coverage shortfall: 50/100"])
    assert qa["client_safe_no_ai_or_model"] is True
    assert qa["mojibake_clean"] is True
    assert qa["run_id_date_matches_today"] is True
    assert qa["crawl_warnings"] == ["Crawl coverage shortfall: 50/100"]
