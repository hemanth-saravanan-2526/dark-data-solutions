"""Tests for Rules 1-6: full-list capture, ID dedup, eligibility checks 5a-5e, and audit log."""

from __future__ import annotations

import json
import re
from pathlib import Path

from darkdata_scraper.config import DiscoverySettings, OrchestratorConfig, RunContext, SiteProfile
from darkdata_scraper.discovery.eligibility import (
    build_known_brands_index,
    canonicalize_brand,
    matches_core_product_type,
    normalize_style_key,
)
from darkdata_scraper.discovery.link_extractor import discover_pdp_links
from darkdata_scraper.discovery.page_fetcher import PageResponse
from darkdata_scraper.discovery.pdp_classifier import extract_product_id
from darkdata_scraper.discovery.sort_resolver import resolve_sorted_url
from darkdata_scraper.models import FetchResult, OrchestratorHealth, SamplingAuditReport
from darkdata_scraper.orchestrator.batch_runner import run_batch_fetch


def test_rule1_sort_priority_excludes_featured():
    settings = DiscoverySettings()
    html_featured_only = '<select name="sort"><option value="featured">Featured</option></select>'
    res = resolve_sorted_url("https://store.example.com/boots", html_featured_only, settings)
    assert res.sort_source == "default_order"

    html_pop_vs_best = (
        '<select name="sort">'
        '<option value="popular">Popularity</option>'
        '<option value="best_sellers">Best Seller</option>'
        "</select>"
    )
    res2 = resolve_sorted_url("https://store.example.com/boots", html_pop_vs_best, settings)
    assert res2.sort_source == "auto_detected"
    assert "best_sellers" in res2.resolved_url


def test_rule5a_brand_sublines_and_dynamic_prefix_collapse():
    suffixes = DiscoverySettings().brand_subline_suffixes
    known = build_known_brands_index(
        ["New Look", "New Look Wide Fit", "VogueLine", "VogueLine Curve", "VogueLine Petite", "VogueLine Design"],
        suffixes,
    )
    assert canonicalize_brand("New Look Wide Fit", known, suffixes) == "new look"
    assert canonicalize_brand("VogueLine Curve", known, suffixes) == "vogueline"
    assert canonicalize_brand("VogueLine Petite", known, suffixes) == "vogueline"
    assert canonicalize_brand("VogueLine Design", known, suffixes) == "vogueline"


def test_rule5b_style_key_strips_colours_and_rule5c_core_types():
    k1 = normalize_style_key("Alma real leather flat ankle boots in black", "https://ex.com/prd/1", "asos", {"oatmeal"})
    k2 = normalize_style_key("Alma real leather flat ankle boots in dark brown", "https://ex.com/prd/2", "asos", {"oatmeal"})
    k3 = normalize_style_key("Alma real leather flat ankle boots in oatmeal", "https://ex.com/prd/3", "asos", {"oatmeal"})
    k4 = normalize_style_key("Chelsea flat ankle boots in black", "https://ex.com/prd/4", "asos", {"oatmeal"})
    assert k1 == k2 == k3
    assert k1 != k4

    assert matches_core_product_type(["Leather ankle boots", "Women > Shoes > Boots"], ["Boots", "Wellies"])
    assert matches_core_product_type(["Rain wellies in olive", "Wellingtons"], ["Boots", "Wellies"])
    assert not matches_core_product_type(["Leather ankle boot protector spray", "Care"], ["Boots", "Wellies"])
    assert not matches_core_product_type(["Satin ballet flats in pink", "Shoes"], ["Boots", "Wellies"])
    # Blank core types -> Rule 5c skipped
    assert matches_core_product_type(["Leather protector spray"], [])


def test_extract_product_id_generic_patterns():
    assert extract_product_id("https://www.retailer.com/brand/leather-boot/prd/210907050") == "210907050"
    assert extract_product_id("https://www.simons.ca/en/coats/wool--11843-218785") == "11843-218785"
    assert extract_product_id("https://www.shop.com/products/jacket-1") == "jacket-1"
    assert (
        extract_product_id("https://www.zalando.ie/alessandro-zavetti-nevori-puffer-alk22t02b-q11.html")
        == "alk22t02b-q11"
    )
    assert (
        extract_product_id("https://www.coolblue.de/en/product/935247/philips-2300-ep2331-10-lattego.html")
        == "935247"
    )
    assert (
        extract_product_id("https://www.coolblue.de/en/product/866681/philips-5400-ep5447-90-lattego.html")
        == "866681"
    )


def test_full_list_rules_1_to_6_skips_and_zero_double_fetch(tmp_path: Path):
    base_url = "https://store.example.com/en-gb/women/boots/cat?cid=1"
    sorted_url = "https://store.example.com/en-gb/women/boots/cat?cid=1&sort=best_seller"

    # Construct 35 raw cards across 2 pages:
    # - Rank 1 (target #1): triggers 5d_sponsored (excluded before organic ranks)
    # - Organic #1: pid=1001, BrandA leather ankle boot in black (has swatch linking pid=1002!)
    # - Organic #2: pid=1002, BrandA leather ankle boot in brown (skipped at target -> 5b_duplicate_style)
    # - Duplicate pid=1001 on page 2 -> Rule 3 removes 1 ID duplicate keeping rank #1
    # - 3 picks max per BrandB -> 4th BrandB skipped with 5a_brand_cap
    # - Non-core "Suede protector spray" -> skipped with 5c_non_core_product_type
    # - Dead/404 pid=1004, wrong country /en-us/ redirect pid=1005, discontinued pid=1006, category redirect pid=1007 -> 5e_page_load
    p1_cards = [
        '<article class="sponsored" data-sponsored="true"><span>Sponsored</span><a href="/en-gb/branda/ad-boot/prd/9990"><span class="brand">BrandA</span><h2>Sponsored Boot</h2><span>£99.00</span></a></article>',
    ]
    raw_defs = []
    # 30 distinct organic products across unique brands (with intentional Rule 5 traps early in each segment)
    # Slot 1 target rank = 1 -> pid 1001 is picked
    # Use N=80 organic items so C=16 (Best seller ranks 1..16, Long tail ranks 17..80):
    # Enough room inside 1..16 for 5 intentional Rule 5 traps plus >=10 eligible Best Sellers.
    pdp_htmls: dict[str, tuple[str, int | None, str]] = {}
    brands_cycle = ["BrandC", "BrandD", "BrandE", "BrandF", "BrandG", "BrandH", "BrandI", "BrandJ", "BrandK", "BrandL"]

    def _valid_pdp_html(pid: int, brand: str, title: str, extra: str = "") -> str:
        return (
            f"<html><head><title>{title} | Store</title>"
            f'<script type="application/ld+json">{{"@type":"Product","name":"{title}","brand":{{"@type":"Brand","name":"{brand}"}},"category":"Boots","description":"Waterproof leather boots for all weather.","offers":{{"@type":"Offer","price":"89.99","priceCurrency":"GBP"}}}}</script>'
            f"</head><body><main><h1>{title}</h1><span>£89.99</span><p>Durable weather-ready boots.</p>{extra}</main></body></html>"
        )

    items_spec = []
    for r in range(1, 81):
        pid = 1000 + r
        if r == 1:
            brand, title = "BrandA", f"Alma chelsea boots in black"
            url = f"https://store.example.com/en-gb/branda/alma-boots-black/prd/{pid}"
            extra = '<div class="swatch"><a href="/en-gb/branda/alma-boots-brown/prd/1002">Brown</a></div>'
            pdp_htmls[url] = (_valid_pdp_html(pid, brand, title, extra), 200, url)
        elif r == 2:
            brand, title = "BrandA Wide Fit", "Alma chelsea boots in brown"
            url = f"https://store.example.com/en-gb/branda/alma-boots-brown/prd/{pid}"
            pdp_htmls[url] = (_valid_pdp_html(pid, brand, title), 200, url)
        elif r == 3:
            brand, title = "BrandB", "Leather boot protector spray"
            url = f"https://store.example.com/en-gb/brandb/protector-spray/prd/{pid}"
            pdp_htmls[url] = (_valid_pdp_html(pid, brand, title), 200, url)
        elif r == 4:
            brand, title = "BrandB", "Missing ankle boots"
            url = f"https://store.example.com/en-gb/brandb/missing-boots/prd/{pid}"
            pdp_htmls[url] = ("", 404, url)
        elif r == 5:
            brand, title = "BrandB", "US redirect wellies"
            url = f"https://store.example.com/en-gb/brandb/us-wellies/prd/{pid}"
            us_url = f"https://store.example.com/en-us/brandb/us-wellies/prd/{pid}"
            pdp_htmls[url] = (_valid_pdp_html(pid, brand, title), 200, us_url)
        elif r == 6:
            brand, title = "BrandB", "Discontinued chelsea boots"
            url = f"https://store.example.com/en-gb/brandb/discontinued-boots/prd/{pid}"
            pdp_htmls[url] = ("<html><head><title>Not Found</title></head><body><h1>Sorry, this product has been discontinued</h1></body></html>", 200, url)
        else:
            brand = brands_cycle[r % len(brands_cycle)]
            # Put BrandB on Long tail ranks 17, 21, 25, 29, 33 to force 4th BrandB -> 5a_brand_cap!
            if r in {17, 21, 25, 29, 33}:
                brand = "BrandB Curve" if r == 29 else "BrandB"
            kind = "wellies" if r % 5 == 0 else "boots"
            title = f"{brand} Model{r} {kind} in black"
            slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
            url = f"https://store.example.com/en-gb/{brand.lower().split()[0]}/{slug}/prd/{pid}"
            pdp_htmls[url] = (_valid_pdp_html(pid, brand, title), 200, url)
        items_spec.append((pid, brand, title, url))

    # Build 2 listing pages (40 cards per page); repeat pid=1001 on page 2 to test Rule 3 deduplication
    def _render_cards(rows):
        out = []
        for pid, brand, title, url in rows:
            path = url.replace("https://store.example.com", "")
            out.append(
                f'<article data-product-id="{pid}"><a href="{path}">'
                f'<img src="x.jpg"/><span class="brand">{brand}</span><h2>{title}</h2><span>£80.00</span></a></article>'
            )
        return "".join(out)

    p1_html = (
        '<html><body>'
        '<select name="sort"><option value="best_seller">Best Sellers</option></select>'
        '<aside><details><summary>Colour</summary><ul><li><label>Black</label></li><li><label>Brown</label></li></ul></details></aside>'
        f'<main>{"".join(p1_cards)}{_render_cards(items_spec[:40])}</main>'
        '<a rel="next" href="/en-gb/women/boots/cat?cid=1&sort=best_seller&page=2">Next</a>'
        "</body></html>"
    )
    p2_rows = [items_spec[0]] + items_spec[40:]  # Repeat pid=1001 at start of Page 2!
    p2_html = f"<html><body><main>{_render_cards(p2_rows)}</main></body></html>"

    class _ListingFetcher:
        def __init__(self):
            self.calls: list[str] = []

        def fetch_page(self, url: str, expected_text: str | None = None) -> PageResponse:
            self.calls.append(url)
            if "page=2" in url:
                return PageResponse(url=url, final_url=url, status_code=200, text=p2_html, ok=True)
            return PageResponse(url=url, final_url=url, status_code=200, text=p1_html, ok=True)

    class _PdpFetcher:
        def __init__(self):
            self.calls: list[str] = []

        def health_check(self) -> OrchestratorHealth:
            return OrchestratorHealth(ok=True, max_running=5, client_timeout_s=60.0)

        def fetch_url(self, url: str, run_id: str, expected_text: str | None = None) -> FetchResult:
            self.calls.append(url)
            html, status, final_u = pdp_htmls[url]
            if status == 404:
                return FetchResult(url=url, ok=False, agent_result="not_found", upstream_status_code=404, permanent_failure=True)
            return FetchResult(
                url=url,
                ok=True,
                agent_result="success",
                strategy="requests",
                attempts=1,
                http_status=200,
                upstream_status_code=status,
                final_url=final_u,
                html_content=html,
            )

    run_ctx = RunContext(run_id="rules-1-to-6-test", runs_root=tmp_path)
    profile = SiteProfile()
    l_fetcher = _ListingFetcher()
    p_fetcher = _PdpFetcher()

    res = discover_pdp_links(
        base_url,
        run_ctx,
        l_fetcher,
        profile,
        core_product_types=["Boots", "Wellies"],
        pdp_verifier_client=p_fetcher,
    )

    assert res.sort_resolution.sort_source == "auto_detected"
    assert res.total_products_detected == 80  # 81 raw minus 1 ID duplicate = 80!
    assert res.cutoff_c == 16
    assert res.duplicates_removed == 1
    assert res.sampled_count == 25

    assert run_ctx.category_full_list_path.exists()
    assert run_ctx.sampling_audit_path.exists()
    audit = SamplingAuditReport.model_validate_json(run_ctx.sampling_audit_path.read_text(encoding="utf-8"))
    assert audit.n == 80
    assert audit.c == 16
    assert len(audit.targets) == 25
    assert len(audit.picks) == 25

    skip_rules = {s.rule for s in audit.skips}
    assert "5d_sponsored" in skip_rules
    assert "5b_duplicate_style" in skip_rules
    assert "5c_non_core_product_type" in skip_rules
    assert "5e_page_load" in skip_rules
    assert "5a_brand_cap" in skip_rules

    # Segment boundaries respected strictly: 10 Best sellers <= 16, 15 Long tail >= 17
    bs_picks = [p for p in audit.picks if p.segment == "Best seller"]
    lt_picks = [p for p in audit.picks if p.segment == "Long tail"]
    assert len(bs_picks) == 10 and all(1 <= p.picked_rank <= 16 for p in bs_picks)
    assert len(lt_picks) == 15 and all(17 <= p.picked_rank <= 80 for p in lt_picks)

    # Zero double-fetching: Stage 2 run_batch_fetch with resume=True skips all 25 cached PDPs!
    calls_before_stage2 = len(p_fetcher.calls)
    batch_sum = run_batch_fetch(
        [p.url for p in audit.picks],
        run_ctx,
        p_fetcher,
        OrchestratorConfig(),
        resume=run_ctx.fetch_manifest_path.exists(),
    )
    assert batch_sum.skipped_resume == 25
    assert batch_sum.succeeded == 0
    assert len(p_fetcher.calls) == calls_before_stage2

    # Rule 2: --from-full-list reuse makes 0 listing fetches
    run_ctx2 = RunContext(run_id="reuse-full-list", runs_root=tmp_path)
    l_calls_before = len(l_fetcher.calls)
    res_reused = discover_pdp_links(
        base_url,
        run_ctx2,
        l_fetcher,
        profile,
        core_product_types=["Boots", "Wellies"],
        from_full_list=run_ctx.category_full_list_path,
    )
    assert len(l_fetcher.calls) == l_calls_before
    assert res_reused.total_products_detected == 80
    assert res_reused.sampled_count == 25


def test_rule5e_allows_dom_sku_differing_from_url_pid_and_still_catches_real_redirects():
    from darkdata_scraper.discovery.eligibility import verify_pdp_page_loads
    from darkdata_scraper.discovery.pdp_classifier import PdpClassifier
    from darkdata_scraper.models import CatalogListItem

    cat_url = "https://www.ulta.example.com/shop/tools-brushes/hair-styling-tools/flat-irons"
    cand_url = "https://www.ulta.example.com/p/nano-titanium-prima-styling-iron-xlsImpprod14811003"
    cand = CatalogListItem(
        rank=1,
        product_id="2501003",  # listing card data-sku differs from URL product ID xlsImpprod14811003
        url=cand_url,
        listing_page=1,
        position_on_page=1,
        title="Nano Titanium Prima Styling Iron",
    )
    valid_html = (
        "<html><head><title>Nano Titanium | Ulta</title></head>"
        "<body><h1>Nano Titanium Prima Styling Iron</h1><span>$149.99</span>"
        "<div class='product-description'><p>Titanium plated styling iron for sleek hair.</p></div>"
        "</body></html>"
    )
    clf = PdpClassifier(cat_url, DiscoverySettings())

    class _MockClient:
        def __init__(self, final_url: str):
            self.final_url = final_url

        def health_check(self) -> OrchestratorHealth:
            return OrchestratorHealth(ok=True, max_running=5, client_timeout_s=60.0)

        def fetch_url(self, url: str, run_id: str, expected_text: str | None = None) -> FetchResult:
            return FetchResult(
                url=url,
                ok=True,
                agent_result="success",
                http_status=200,
                upstream_status_code=200,
                final_url=self.final_url,
                html_content=valid_html,
            )

    ok_same, rule_same, reason_same, _, _ = verify_pdp_page_loads(
        cand, cat_url, clf, _MockClient(cand_url), "run-sku"
    )
    assert ok_same is True, f"Expected valid PDP when final_url matches candidate.url, got {rule_same}: {reason_same}"

    redirected_url = "https://www.ulta.example.com/p/different-curling-iron-pimprod9999999"
    ok_redir, rule_redir, reason_redir, _, _ = verify_pdp_page_loads(
        cand, cat_url, clf, _MockClient(redirected_url), "run-redir"
    )
    assert ok_redir is False
    assert rule_redir == "5e_page_load"
    assert "Redirected to different product ID" in reason_redir


def test_rule5e_circuit_breaker_stops_after_15_consecutive_failures(tmp_path: Path):
    from darkdata_scraper.discovery.eligibility import select_eligible_25
    from darkdata_scraper.discovery.pdp_classifier import PdpClassifier
    from darkdata_scraper.models import CatalogListItem

    cat_url = "https://www.blockedretail.example.com/shop/flat-irons"
    items = [
        CatalogListItem(
            rank=i,
            product_id=str(1000 + i),
            url=f"https://www.blockedretail.example.com/p/flat-iron-{i}/prd/{1000 + i}",
            listing_page=1,
            position_on_page=i,
            title=f"Flat Iron {i}",
        )
        for i in range(1, 31)
    ]

    class _BlockedClient:
        def __init__(self):
            self.calls: list[str] = []

        def health_check(self) -> OrchestratorHealth:
            return OrchestratorHealth(ok=True, max_running=5, client_timeout_s=60.0)

        def fetch_url(self, url: str, run_id: str, expected_text: str | None = None) -> FetchResult:
            self.calls.append(url)
            return FetchResult(
                url=url,
                ok=False,
                agent_result="blocked",
                upstream_status_code=403,
                permanent_failure=False,
            )

    settings = DiscoverySettings(sample_size=25, best_seller_count=10, long_tail_count=15)
    client = _BlockedClient()
    events: list[str] = []
    sampled, audit = select_eligible_25(
        catalog_items=items,
        sponsored_items=[],
        raw_items_count=len(items),
        duplicates_removed=0,
        listing_filters=[],
        category_url=cat_url,
        resolved_sorted_url=cat_url,
        sort_source="default_order",
        classifier=PdpClassifier(cat_url, settings),
        settings=settings,
        run_ctx=RunContext(run_id="circuit-test", runs_root=tmp_path),
        pdp_verifier_client=client,
        on_event=events.append,
    )

    assert len(client.calls) == 15
    assert sampled == []
    assert len(audit.picks) == 0
    assert any("15 consecutive page-load failures" in e for e in events)


def test_prefetch_skips_inferred_capped_brand_when_brand_raw_missing(tmp_path: Path):
    """Skip 4th+ item of an already-capped brand using title/slug without live PDP fetch."""
    from darkdata_scraper.discovery.eligibility import select_eligible_25
    from darkdata_scraper.discovery.pdp_classifier import PdpClassifier
    from darkdata_scraper.models import CatalogListItem

    cat_url = "https://www.coolblue.de/en/coffee-machines/espresso-machines/filter"
    items = [
        CatalogListItem(
            rank=1,
            product_id="1001",
            url="https://www.coolblue.de/en/product/1001/de-longhi-magnifica-s.html",
            listing_page=1,
            position_on_page=1,
            title="De'Longhi Magnifica S",
            brand_raw=None,
        ),
        CatalogListItem(
            rank=2,
            product_id="1002",
            url="https://www.coolblue.de/en/product/1002/de-longhi-rivelia.html",
            listing_page=1,
            position_on_page=2,
            title="De'Longhi Rivelia",
            brand_raw=None,
        ),
        CatalogListItem(
            rank=3,
            product_id="1003",
            url="https://www.coolblue.de/en/product/1003/de-longhi-dinamica.html",
            listing_page=1,
            position_on_page=3,
            title="De'Longhi Dinamica",
            brand_raw=None,
        ),
        CatalogListItem(
            rank=4,
            product_id="1004",
            url="https://www.coolblue.de/en/product/1004/de-longhi-magnifica-evo.html",
            listing_page=1,
            position_on_page=4,
            title="De'Longhi Magnifica Evo",
            brand_raw=None,
        ),
        CatalogListItem(
            rank=5,
            product_id="1005",
            url="https://www.coolblue.de/en/product/1005/de-longhi-eletta.html",
            listing_page=1,
            position_on_page=5,
            title=None,
            brand_raw=None,
        ),
        CatalogListItem(
            rank=6,
            product_id="1006",
            url="https://www.coolblue.de/en/product/1006/jura-e8.html",
            listing_page=1,
            position_on_page=6,
            title="Jura E8",
            brand_raw=None,
        ),
        CatalogListItem(
            rank=7,
            product_id="1007",
            url="https://www.coolblue.de/en/product/1007/siemens-eq6.html",
            listing_page=1,
            position_on_page=7,
            title="Siemens EQ6",
            brand_raw=None,
        ),
    ]

    pdp_brands = {
        "1001": "De'Longhi",
        "1002": "De'Longhi",
        "1003": "De'Longhi",
        "1004": "De'Longhi",
        "1005": "De'Longhi",
        "1006": "Jura",
        "1007": "Siemens",
    }

    class _BrandClient:
        def __init__(self):
            self.calls: list[str] = []

        def health_check(self) -> OrchestratorHealth:
            return OrchestratorHealth(ok=True, max_running=5, client_timeout_s=60.0)

        def fetch_url(self, url: str, run_id: str, expected_text: str | None = None) -> FetchResult:
            self.calls.append(url)
            pid = extract_product_id(url)
            brand = pdp_brands[pid]
            html = (
                f"<html><head><title>Machine {pid}</title>"
                f'<script type="application/ld+json">{{"@type":"Product","name":"Machine {pid}","brand":{{"@type":"Brand","name":"{brand}"}},"description":"Automatic espresso machine with grinder.","offers":{{"@type":"Offer","price":"499.00","priceCurrency":"EUR"}}}}</script>'
                f"</head><body><h1>Machine {pid}</h1><span>€499.00</span><p>Fresh beans brewed daily.</p></body></html>"
            )
            return FetchResult(
                url=url,
                ok=True,
                agent_result="success",
                http_status=200,
                upstream_status_code=200,
                final_url=url,
                html_content=html,
            )

    settings = DiscoverySettings(sample_size=4, best_seller_count=4, long_tail_count=0, max_per_brand=2)
    client = _BrandClient()
    sampled, audit = select_eligible_25(
        catalog_items=items,
        sponsored_items=[],
        raw_items_count=len(items),
        duplicates_removed=0,
        listing_filters=[],
        category_url=cat_url,
        resolved_sorted_url=cat_url,
        sort_source="default_order",
        classifier=PdpClassifier(cat_url, settings),
        settings=settings,
        run_ctx=RunContext(run_id="prefetch-brand-cap", runs_root=tmp_path),
        pdp_verifier_client=client,
    )

    assert len(sampled) == 4
    # Target ranks for N=7, sample_size=4 are [1, 2, 4, 7]; after 1001 & 1002 cap De'Longhi at 2/2,
    # 1004 (title match) and 1005 (URL slug match) must be skipped WITHOUT live-fetching!
    assert all("1004" not in u and "1005" not in u for u in client.calls)
    assert len(client.calls) == 4
    skipped_pids = {s.product_id: s for s in audit.skips if s.rule == "5a_brand_cap"}
    assert "1004" in skipped_pids
    assert "1005" in skipped_pids
    assert "Inferred brand" in skipped_pids["1004"].reason
    assert "Inferred brand" in skipped_pids["1005"].reason


def test_no_price_and_sold_out_pdps_skipped_and_logged_with_safety_valve(tmp_path: Path):
    """Rule 5e_no_price skips unpriced/sold-out PDPs; safety valve relaxes if 8+ consecutive omit price."""
    from darkdata_scraper.discovery.eligibility import select_eligible_25
    from darkdata_scraper.discovery.pdp_classifier import PdpClassifier
    from darkdata_scraper.models import CatalogListItem

    cat_url = "https://www.diy.example.com/departments/lawnmowers"
    items = [
        CatalogListItem(
            rank=i,
            product_id=str(2000 + i),
            url=f"https://www.diy.example.com/departments/mower-{i}/prd/{2000 + i}",
            listing_page=1,
            position_on_page=i,
            title=f"Cordless Lawnmower {i}",
            brand_raw=f"Brand{i}",
        )
        for i in range(1, 5)
    ]
    sold_out_html = (
        "<html><head><title>Mower 1</title>"
        '<script type="application/ld+json">{"@type":"Product","name":"Mower 1","description":"Cordless mower","offers":{"@type":"Offer","availability":"https://schema.org/OutOfStock"}}</script>'
        "</head><body><main><h1>Mower 1</h1><p>Currently unavailable</p><p>38cm cutting deck cordless lawnmower.</p></main></body></html>"
    )
    no_price_html = (
        "<html><head><title>Mower 2</title></head>"
        "<body><main><h1>Mower 2</h1><div class='product-description'><p>36V brushless lawnmower with 40L grass box.</p></div></main></body></html>"
    )
    priced_html_3 = (
        "<html><head><title>Mower 3</title>"
        '<script type="application/ld+json">{"@type":"Product","name":"Mower 3","description":"Powerful lawnmower","offers":{"@type":"Offer","price":"249.00","priceCurrency":"GBP","availability":"https://schema.org/InStock"}}</script>'
        "</head><body><main><h1>Mower 3</h1><span>£249.00</span><p>40cm deck lawnmower.</p></main></body></html>"
    )
    priced_html_4 = (
        "<html><head><title>Mower 4</title>"
        '<script type="application/ld+json">{"@type":"Product","name":"Mower 4","description":"Compact lawnmower","offers":{"@type":"Offer","price":"199.00","priceCurrency":"GBP","availability":"https://schema.org/InStock"}}</script>'
        "</head><body><main><h1>Mower 4</h1><span>£199.00</span><p>34cm deck lawnmower.</p></main></body></html>"
    )
    html_map = {"2001": sold_out_html, "2002": no_price_html, "2003": priced_html_3, "2004": priced_html_4}

    class _Client:
        def health_check(self) -> OrchestratorHealth:
            return OrchestratorHealth(ok=True, max_running=5, client_timeout_s=60.0)

        def fetch_url(self, url: str, run_id: str, expected_text: str | None = None) -> FetchResult:
            pid = extract_product_id(url)
            return FetchResult(
                url=url,
                ok=True,
                agent_result="success",
                http_status=200,
                upstream_status_code=200,
                final_url=url,
                html_content=html_map[pid],
            )

    settings = DiscoverySettings(sample_size=2, best_seller_count=2, long_tail_count=0, require_pdp_price=True)
    sampled, audit = select_eligible_25(
        catalog_items=items,
        sponsored_items=[],
        raw_items_count=len(items),
        duplicates_removed=0,
        listing_filters=[],
        category_url=cat_url,
        resolved_sorted_url=cat_url,
        sort_source="default_order",
        classifier=PdpClassifier(cat_url, settings),
        settings=settings,
        run_ctx=RunContext(run_id="price-skip-test", runs_root=tmp_path),
        pdp_verifier_client=_Client(),
    )
    assert [s.product_id for s in sampled] == ["2003", "2004"]
    no_price_skips = {s.product_id: s.reason for s in audit.skips if s.rule == "5e_no_price"}
    assert "2001" in no_price_skips and "Out of stock" in no_price_skips["2001"]
    assert "2002" in no_price_skips

    # Safety valve: 10 consecutive no-price (not explicitly out of stock) relaxes price check
    items_10 = [
        CatalogListItem(
            rank=i,
            product_id=str(3000 + i),
            url=f"https://www.jsprice.example.com/p/item-{i}/prd/{3000 + i}",
            listing_page=1,
            position_on_page=i,
            title=f"Item {i}",
            brand_raw=f"Brand{i}",
        )
        for i in range(1, 11)
    ]

    class _NoPriceClient:
        def health_check(self) -> OrchestratorHealth:
            return OrchestratorHealth(ok=True, max_running=5, client_timeout_s=60.0)

        def fetch_url(self, url: str, run_id: str, expected_text: str | None = None) -> FetchResult:
            pid = extract_product_id(url)
            return FetchResult(
                url=url,
                ok=True,
                agent_result="success",
                http_status=200,
                upstream_status_code=200,
                final_url=url,
                html_content=(
                    f"<html><head><title>Mower {pid}</title></head>"
                    f"<body><main><h1>Mower {pid}</h1><div class='product-description'><p>36V brushless lawnmower {pid} with 40L grass box.</p></div></main></body></html>"
                ),
            )

    s_val, _ = select_eligible_25(
        catalog_items=items_10,
        sponsored_items=[],
        raw_items_count=len(items_10),
        duplicates_removed=0,
        listing_filters=[],
        category_url="https://www.jsprice.example.com/c/items",
        resolved_sorted_url="https://www.jsprice.example.com/c/items",
        sort_source="default_order",
        classifier=PdpClassifier("https://www.jsprice.example.com/c/items", settings),
        settings=DiscoverySettings(sample_size=2, best_seller_count=1, long_tail_count=1, require_pdp_price=True),
        run_ctx=RunContext(run_id="price-valve-test", runs_root=tmp_path),
        pdp_verifier_client=_NoPriceClient(),
    )
    assert len(s_val) == 2


def test_non_core_by_rank_skipped_prefetch_and_not_relaxed_on_pass2(tmp_path: Path):
    """Non-core items from dynamic category relevance are skipped pre-fetch even on Pass 2."""
    from darkdata_scraper.discovery.eligibility import select_eligible_25
    from darkdata_scraper.discovery.pdp_classifier import PdpClassifier
    from darkdata_scraper.models import CatalogListItem

    cat_url = "https://www.shop.example.com/c/smartwatches"
    items = [
        CatalogListItem(
            rank=1,
            product_id="4001",
            url="https://www.shop.example.com/p/screen-protector-1/prd/4001",
            listing_page=1,
            position_on_page=1,
            title="Tempered Glass Screen Protector",
            brand_raw="Zagg",
        ),
        CatalogListItem(
            rank=2,
            product_id="4002",
            url="https://www.shop.example.com/p/watch-strap-2/prd/4002",
            listing_page=1,
            position_on_page=2,
            title="Silicone Replacement Strap",
            brand_raw="StrapCo",
        ),
        CatalogListItem(
            rank=3,
            product_id="4003",
            url="https://www.shop.example.com/p/apple-watch-10/prd/4003",
            listing_page=1,
            position_on_page=3,
            title="Apple Watch Series 10",
            brand_raw="Apple",
        ),
        CatalogListItem(
            rank=4,
            product_id="4004",
            url="https://www.shop.example.com/p/garmin-venu-3/prd/4004",
            listing_page=1,
            position_on_page=4,
            title="Garmin Venu 3 Smartwatch",
            brand_raw="Garmin",
        ),
    ]

    class _TrackerClient:
        def __init__(self):
            self.calls: list[str] = []

        def health_check(self) -> OrchestratorHealth:
            return OrchestratorHealth(ok=True, max_running=5, client_timeout_s=60.0)

        def fetch_url(self, url: str, run_id: str, expected_text: str | None = None) -> FetchResult:
            self.calls.append(url)
            pid = extract_product_id(url)
            return FetchResult(
                url=url,
                ok=True,
                agent_result="success",
                http_status=200,
                upstream_status_code=200,
                final_url=url,
                html_content=(
                    f"<html><body><main><h1>Smartwatch {pid}</h1><span>$299.00</span>"
                    "<div class='product-description'><p>GPS fitness smartwatch with heart rate tracking.</p></div></main></body></html>"
                ),
            )

    client = _TrackerClient()
    non_core = {
        1: ("Screen protectors", "Accessory, not a smartwatch"),
        2: ("Watch straps", "Replacement band, not a smartwatch"),
    }
    sampled, audit = select_eligible_25(
        catalog_items=items,
        sponsored_items=[],
        raw_items_count=len(items),
        duplicates_removed=0,
        listing_filters=[],
        category_url=cat_url,
        resolved_sorted_url=cat_url,
        sort_source="default_order",
        classifier=PdpClassifier(cat_url, DiscoverySettings()),
        settings=DiscoverySettings(sample_size=2, best_seller_count=2, long_tail_count=0, require_pdp_price=True),
        run_ctx=RunContext(run_id="non-core-skip", runs_root=tmp_path),
        pdp_verifier_client=client,
        non_core_by_rank=non_core,
    )
    assert [s.product_id for s in sampled] == ["4003", "4004"]
    assert all("4001" not in u and "4002" not in u for u in client.calls)
    nc_skips = {s.product_id for s in audit.skips if s.rule == "5c_non_core_product_type"}
    assert nc_skips == {"4001", "4002"}
