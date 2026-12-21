"""Tests for Stage 1 discover_pdp_links: Page-1 filters, ad exclusion, and 25-PDP output."""

from pathlib import Path

from bs4 import BeautifulSoup

from darkdata_scraper.config import RunContext, SiteProfile
from darkdata_scraper.discovery.link_extractor import discover_pdp_links
from darkdata_scraper.discovery.listing_crawler import _extract_total_pages, extract_listing_filters
from darkdata_scraper.discovery.page_fetcher import MockFixtureFetcher
from darkdata_scraper.orchestrator.batch_runner import load_urls_from_txt

FIXTURES = Path(__file__).parent / "fixtures"


def test_discover_pdp_links_full_scan_and_filters(tmp_path: Path):
    run_ctx = RunContext(run_id="test-discover", runs_root=tmp_path)
    fetcher = MockFixtureFetcher(FIXTURES)
    profile = SiteProfile()

    res = discover_pdp_links(
        "https://shop.example.com/collections/jackets",
        run_ctx,
        fetcher,
        profile,
    )

    assert res.sort_resolution.sort_source == "auto_detected"
    assert res.sort_resolution.resolved_url.endswith("sort_by=best-selling")
    assert res.sampled_count == 25
    assert res.filter_facets_count == 4
    assert [f.name for f in res.listing_filters] == ["Brand", "Colour", "Size", "Fit"]

    urls = load_urls_from_txt(run_ctx.pdp_urls_path)
    assert len(urls) == 25
    assert all("sponsored" not in u for u in urls)
    assert urls[0] == "https://shop.example.com/products/jacket-1"
    assert urls[-1] == "https://shop.example.com/products/jacket-55"


def test_discover_page_jump_mode_skips_middle_pages(tmp_path: Path):
    # Explicit legacy page_jump check (full_list_capture=False) with threshold=50 so N=60 exercises Page-Jump Mode
    run_ctx = RunContext(run_id="test-jump", runs_root=tmp_path)
    fetcher = MockFixtureFetcher(FIXTURES)
    profile = SiteProfile()
    profile.discovery.full_list_capture = False
    profile.discovery.page_jump_threshold = 50

    res = discover_pdp_links(
        "https://shop.example.com/collections/jackets?sort_by=best-selling",
        run_ctx,
        fetcher,
        profile,
    )

    assert res.traversal_mode == "page_jump"
    assert res.sampled_count == 25
    assert res.sampled_products[0].rank == 1
    assert res.sampled_products[-1].rank == 55


def test_extracts_collapsed_quick_filters_and_total_pages():
    html = """
    <html><body>
      <div data-testid="filters-list">
        <div data-testid="quick-filter-brand-drawer">
          <button type="button"><span aria-label="filter by Brand">Brand</span></button>
        </div>
        <div data-testid="quick-filter-discrete-drawer">
          <button type="button"><span aria-label="filter by Colour">Colour</span></button>
        </div>
        <button type="button">Show all filters</button>
      </div>
      <div><span>Page 1 of 141</span><a data-testid="pagination-next" href="?p=2"></a></div>
    </body></html>
    """
    soup = BeautifulSoup(html, "lxml")
    assert [f.name for f in extract_listing_filters(soup)] == ["Brand", "Colour"]
    assert _extract_total_pages(soup) == 141


def test_falls_back_to_full_document_when_main_has_no_pdps():
    from darkdata_scraper.config import DiscoverySettings
    from darkdata_scraper.discovery.listing_crawler import _extract_page_items
    from darkdata_scraper.discovery.pdp_classifier import PdpClassifier

    html = """
    <html><body>
      <header><nav><a href="/en/women-clothing/coats-jackets/wool-felt/nav-only--11843-111111">Nav</a></nav></header>
      <main class="vb">
        <a href="/en/women-clothing/coats-jackets/wool-felt--6688">Wool Felt</a>
      </main>
      <div id="product_wrapper">
        <div class="product_card" id="11843-218785">
          <div class="pic"><a href="/en/women-clothing/coats-jackets/wool-felt/long-overcoat--11843-218785?colourId=0"><img src="x.jpg"/></a></div>
          <h3>Long Overcoat</h3>
          <span>$295.00</span>
        </div>
        <div class="product_card" id="11843-219286">
          <div class="pic"><a href="/en/women-clothing/coats-jackets/puffers/cropped-puffer--11843-219286?colourId=1"><img src="y.jpg"/></a></div>
          <h3>Cropped Puffer</h3>
          <span>$179.00</span>
        </div>
      </div>
      <footer><a href="/en/women-clothing/coats-jackets/puffers/footer-only--11843-999999">Footer</a></footer>
    </body></html>
    """
    settings = DiscoverySettings()
    base_url = "https://www.simons.ca/en/women-clothing/coats-jackets--6685"
    rejected = []
    items, _ = _extract_page_items(
        html,
        base_url,
        1,
        PdpClassifier(base_url, settings),
        settings,
        rejected,
    )
    assert [it.url for it in items] == [
        "https://www.simons.ca/en/women-clothing/coats-jackets/wool-felt/long-overcoat--11843-218785",
        "https://www.simons.ca/en/women-clothing/coats-jackets/puffers/cropped-puffer--11843-219286",
    ]
    assert items[0].title == "Long Overcoat"
    assert items[0].price == "$295.00"
    assert [r.url for r in rejected] == ["/en/women-clothing/coats-jackets/wool-felt--6688"]


def test_infers_unknown_url_signature_for_lazy_loaded_cards_and_backfills_25_pdps(tmp_path: Path):
    from darkdata_scraper.discovery.listing_crawler import _extract_page_items
    from darkdata_scraper.discovery.page_fetcher import ListingPageFetcher, PageResponse
    from darkdata_scraper.discovery.pdp_classifier import PdpClassifier
    from darkdata_scraper.config import DiscoverySettings

    # Build a synthetic storefront with an unseen URL format (/brand/slug/item/<id>)
    # where only the first 4 cards have rendered <img> + price and cards 5-15 are minimal lazy-loaded placeholders.
    def _build_listing_html(page_num: int, total_items: int = 120) -> str:
        cards = []
        for i in range(1, 16):
            pid = page_num * 1000 + i
            if i <= 4:
                cards.append(
                    f'<article><a href="/label-{i}/leather-boot-{pid}/item/{pid}">'
                    f'<img src="p.jpg"/><h2>Boot {pid}</h2><span>$120.00</span></a></article>'
                )
            else:
                cards.append(
                    f'<div class="lazy-tile"><a href="/label-{i}/leather-boot-{pid}/item/{pid}">Boot {pid}</a></div>'
                )
        # Also inject a tricky pagination link wrapped near price + image
        noise = (
            '<div class="pager"><img src="x.jpg"/><span>$10.00</span>'
            f'<a href="/women/boots/listing?cid=77&page={page_num + 1}">Next</a></div>'
        )
        return (
            f"<html><body><h1>Boots ({total_items} styles)</h1>"
            f"<p>You've viewed 15 of {total_items} products</p>"
            f"<main>{''.join(cards)}{noise}</main></body></html>"
        )

    settings = DiscoverySettings(full_list_capture=False, page_jump_threshold=50)
    base_url = "https://storefront.example.com/women/boots/listing?cid=77"
    p1_html = _build_listing_html(1, total_items=120)

    inferred = []
    rejected = []
    p1_items, _ = _extract_page_items(
        p1_html, base_url, 1, PdpClassifier(base_url, settings), settings, rejected, inferred_patterns=inferred
    )
    # Must rescue all 15 lazy-loaded /item/<id> PDPs and exclude the pagination link
    assert len(p1_items) == 15
    assert all("/item/" in it.url for it in p1_items)
    assert inferred, "Expected automatic URL signature inference from seed cards"

    # Simulate a catalog where pages > 3 loop back to Page 1 (out-of-range trap),
    # verifying loop detection + backfill still yields 25 unique real PDPs.
    class _LoopingFetcher(ListingPageFetcher):
        def fetch_page(self, url: str, expected_text: str | None = None) -> PageResponse:
            import re as _re
            m = _re.search(r"[?&]page=(\d+)", url)
            pnum = int(m.group(1)) if m else 1
            served_page = 1 if pnum > 3 else pnum
            return PageResponse(url=url, final_url=url, ok=True, status_code=200, text=_build_listing_html(served_page, 120))

    run_ctx = RunContext(run_id="test-inferred-backfill", runs_root=tmp_path)
    profile = SiteProfile()
    profile.discovery = settings
    res = discover_pdp_links(base_url, run_ctx, _LoopingFetcher(), profile)

    assert res.sampled_count == 25
    assert len({p.url for p in res.sampled_products}) == 25
    assert all("/item/" in p.url for p in res.sampled_products)
    assert all("page=" not in p.url for p in res.sampled_products)


def test_full_list_retries_transient_page_error_and_continues_catalog(tmp_path: Path):
    from darkdata_scraper.config import DiscoverySettings
    from darkdata_scraper.discovery.listing_crawler import crawl_and_sample_listing
    from darkdata_scraper.discovery.page_fetcher import PageResponse

    def _page_html(pnum: int) -> str:
        cards = "".join(
            f'<article data-product-id="{pnum * 100 + i}"><a href="/b/boot-{pnum}-{i}/prd/{pnum * 100 + i}">'
            f'<img src="x.jpg"/><h2>Boot {pnum}-{i}</h2><span>£50.00</span></a></article>'
            for i in range(1, 5)
        )
        return f"<html><body><main>{cards}</main><a href='?page={pnum + 1}'>Next</a></body></html>"

    base_url = "https://storefront.example.com/boots/cat"
    attempts_by_page: dict[int, int] = {}

    class _FlakyFetcher:
        def fetch_page(self, url: str, expected_text: str | None = None) -> PageResponse:
            import re as _re
            m = _re.search(r"[?&]page=(\d+)", url)
            pnum = int(m.group(1)) if m else 1
            attempts_by_page[pnum] = attempts_by_page.get(pnum, 0) + 1
            # Page 2 fails once with 503 then recovers on retry
            if pnum == 2 and attempts_by_page[pnum] == 1:
                return PageResponse(url=url, final_url=url, status_code=503, text="", ok=False, error="503")
            # Page 3 fails permanently across all retries (single middle-page skip)
            if pnum == 3:
                return PageResponse(url=url, final_url=url, status_code=502, text="", ok=False, error="502")
            # Page 5 returns 404 (end of catalog)
            if pnum >= 5:
                return PageResponse(url=url, final_url=url, status_code=404, text="", ok=False, error="404")
            return PageResponse(url=url, final_url=url, status_code=200, text=_page_html(pnum), ok=True)

    settings = DiscoverySettings(
        full_list_capture=True,
        page_fetch_retries=2,
        page_retry_backoff_seconds=0.0,
        max_consecutive_page_failures=2,
    )
    out = crawl_and_sample_listing(base_url, _page_html(1), _FlakyFetcher(), settings)

    # Page 1 (4 items) + Page 2 recovered on retry (4 items) + Page 3 skipped + Page 4 captured (4 items) = 12 items!
    assert attempts_by_page[2] == 2
    assert attempts_by_page[3] == 3
    assert len(out.full_catalog_items) == 12
    assert {it.listing_page for it in out.full_catalog_items} == {1, 2, 4}


def test_extracts_number_badge_multilingual_counts_jsonld_graph_and_filter_dropdowns():
    from darkdata_scraper.discovery.listing_crawler import _extract_total_count

    about_like_html = """
    <html><body>
      <div>
        <h1>Jackets for women</h1>
        <span data-testid="numberBadge">2,345</span>
      </div>
      <aside data-testid="FilterBar">
        <div data-testid="filterDropdownPrice">Price</div>
        <div data-testid="filterDropdownBoolean">Sale</div>
        <label data-testid="filterDropdownBooleanLabel">Sale</label>
        <div data-testid="filterDropdownAttribute">Body fit</div>
        <div data-testid="filterDropdownAttribute">Material</div>
      </aside>
    </body></html>
    """
    soup1 = BeautifulSoup(about_like_html, "lxml")
    assert _extract_total_count(soup1, min_count=4) == 2345
    assert [f.name for f in extract_listing_filters(soup1)] == [
        "Price",
        "Sale",
        "Body fit",
        "Material",
    ]

    eu_html = "<html><body><h1>Jacken</h1><span>2.345 Artikel</span></body></html>"
    assert _extract_total_count(BeautifulSoup(eu_html, "lxml"), min_count=4) == 2345

    graph_html = """
    <html><head><script type="application/ld+json">
      {"@context":"https://schema.org","@graph":[{"@type":"WebPage"},{"@type":"ItemList","numberOfItems":512}]}
    </script></head><body></body></html>
    """
    assert _extract_total_count(BeautifulSoup(graph_html, "lxml"), min_count=4) == 512

    price_year_noise = "<html><body><div><h1>Coats</h1><span>2026</span><span>€112.95</span></div></body></html>"
    assert _extract_total_count(BeautifulSoup(price_year_noise, "lxml"), min_count=4) is None


def test_hidden_url_pagination_probe_discovers_page_2_and_continues():
    from darkdata_scraper.config import DiscoverySettings
    from darkdata_scraper.discovery.listing_crawler import crawl_and_sample_listing
    from darkdata_scraper.discovery.page_fetcher import PageResponse

    def _no_link_page_html(pnum: int) -> str:
        cards = "".join(
            f'<article data-product-id="{pnum * 100 + i}"><a href="/p/brand/jacket-{pnum}-{i}-{pnum * 100 + i}">'
            f'<img src="x.jpg"/><h2>Jacket {pnum}-{i}</h2><span>$99.00</span></a></article>'
            for i in range(1, 5)
        )
        return f"<html><body><h1>Jackets</h1><span data-testid='numberBadge'>12</span><main>{cards}</main></body></html>"

    base_url = "https://hidden.example.com/c/women/jackets-100"
    fetches: list[str] = []

    class _HiddenPageFetcher:
        def fetch_page(self, url: str, expected_text: str | None = None) -> PageResponse:
            import re as _re
            fetches.append(url)
            m = _re.search(r"[?&]page=(\d+)", url)
            if not m:
                return PageResponse(url=url, final_url=url, status_code=200, text=_no_link_page_html(1), ok=True)
            pnum = int(m.group(1))
            if pnum in (2, 3):
                return PageResponse(url=url, final_url=url, status_code=200, text=_no_link_page_html(pnum), ok=True)
            return PageResponse(url=url, final_url=url, status_code=404, text="", ok=False, error="404")

    settings = DiscoverySettings(full_list_capture=True, infinite_scroll_enabled=True)
    out = crawl_and_sample_listing(base_url, _no_link_page_html(1), _HiddenPageFetcher(), settings)

    assert out.traversal_mode == "full_list"
    assert len(out.full_catalog_items) == 12
    assert fetches.count(f"{base_url}?page=2") == 1
    assert f"{base_url}?page=3" in fetches


def test_pure_infinite_scroll_fallback_when_page_param_redirects():
    from darkdata_scraper.config import DiscoverySettings
    from darkdata_scraper.discovery.listing_crawler import OrganicListingItem, crawl_and_sample_listing
    from darkdata_scraper.discovery.page_fetcher import PageResponse

    def _p1_html() -> str:
        cards = "".join(
            f'<article data-product-id="{i}"><a href="/p/brand/coat-{i}-{1000 + i}">'
            f'<img src="x.jpg"/><h2>Coat {i}</h2><span>$129.00</span></a></article>'
            for i in range(1, 5)
        )
        return (
            "<html><body>"
            "<div><h1>Coats for women</h1><span data-testid='numberBadge'>40</span></div>"
            f"<main>{cards}</main></body></html>"
        )

    base_url = "https://spa.example.com/c/women/coats-200"

    class _RedirectToPage1Fetcher:
        def fetch_page(self, url: str, expected_text: str | None = None) -> PageResponse:
            # Simulates About You behavior: ?page=2 / ?p=2 redirects back to base_url
            return PageResponse(url=url, final_url=base_url, status_code=200, text=_p1_html(), ok=True)

    def _mock_scroll_fn(
        sorted_url,
        classifier,
        settings,
        inferred_patterns,
        rejected_out,
        sponsored_out,
        total_expected=None,
        on_event=None,
    ):
        assert total_expected == 40
        items = [
            OrganicListingItem(
                url=f"https://spa.example.com/p/brand/coat-{i}-{1000 + i}",
                listing_page=2 if i > 4 else 1,
                position_on_page=i,
                title=f"Coat {i}",
                price="$129.00",
            )
            for i in range(1, 13)
        ]
        return items, 3

    settings = DiscoverySettings(full_list_capture=True, infinite_scroll_enabled=True, sample_size=10)
    out = crawl_and_sample_listing(
        base_url,
        _p1_html(),
        _RedirectToPage1Fetcher(),
        settings,
        infinite_scroll_fn=_mock_scroll_fn,
    )
    assert out.traversal_mode == "infinite_scroll"
    assert out.total_products_detected == 40
    assert len(out.full_catalog_items) == 12
    assert out.pages_fetched == 3

    # Also verify graceful fallback to Page 1 when scroll returns empty
    out_empty = crawl_and_sample_listing(
        base_url,
        _p1_html(),
        _RedirectToPage1Fetcher(),
        settings,
        infinite_scroll_fn=lambda *a, **kw: ([], 0),
    )
    assert out_empty.traversal_mode == "full_list"
    assert len(out_empty.full_catalog_items) == 4


def test_multilingual_euro_price_and_path_pagination_captures_full_catalog():
    """Verify Spanish integer Euro prices ('599 €'), 'productos' count, 'Siguiente', and /N/ paths work."""
    from darkdata_scraper.config import DiscoverySettings
    from darkdata_scraper.discovery.listing_crawler import crawl_and_sample_listing
    from darkdata_scraper.discovery.page_fetcher import PageResponse

    base_url = "https://www.tiendaejemplo.es/electrodomesticos/frigorificos-y-neveras/"

    def _es_page(pnum: int) -> str:
        cards = "".join(
            f'<article><a href="/electrodomesticos/A{pnum}00{i}-frigo-nofrost-{i}/">'
            f'<img src="f.jpg"/><h2>Frigorifico {pnum}-{i}</h2><span>{599 + i * 50} €</span></a></article>'
            for i in range(1, 13)
        )
        next_link = (
            f'<nav aria-label="Paginación"><a href="/electrodomesticos/frigorificos-y-neveras/{pnum + 1}/">Siguiente</a></nav>'
            if pnum < 3
            else ""
        )
        return (
            "<html><body>"
            "<h1>Frigoríficos y neveras</h1><span>36 productos</span>"
            f"<main>{cards}{next_link}</main>"
            "</body></html>"
        )

    fetches: list[str] = []

    class _SpanishPathFetcher:
        def fetch_page(self, url: str, expected_text: str | None = None) -> PageResponse:
            fetches.append(url)
            if url.endswith("/2/"):
                return PageResponse(url=url, final_url=url, status_code=200, text=_es_page(2), ok=True)
            if url.endswith("/3/"):
                return PageResponse(url=url, final_url=url, status_code=200, text=_es_page(3), ok=True)
            return PageResponse(url=url, final_url=url, status_code=404, text="", ok=False, error="404")

    settings = DiscoverySettings(full_list_capture=True, infinite_scroll_enabled=False)
    out = crawl_and_sample_listing(base_url, _es_page(1), _SpanishPathFetcher(), settings)

    assert out.total_products_detected == 36
    assert out.pages_fetched == 3
    assert len(out.full_catalog_items) == 36
    assert fetches == [
        "https://www.tiendaejemplo.es/electrodomesticos/frigorificos-y-neveras/2/",
        "https://www.tiendaejemplo.es/electrodomesticos/frigorificos-y-neveras/3/",
    ]


def test_category_scope_guard_blocks_navbar_sort_hijack_and_recommendation_carousel_loops():
    """Verify Ulta-like navbar Best Sellers links, bogus ?p= links, and rec carousels never cause endless loops."""
    from darkdata_scraper.config import DiscoverySettings
    from darkdata_scraper.discovery.listing_crawler import crawl_and_sample_listing
    from darkdata_scraper.discovery.page_fetcher import PageResponse
    from darkdata_scraper.discovery.sort_resolver import resolve_sorted_url

    base_url = "https://www.beautyretail.example.com/shop/tools-brushes/hair-styling-tools/flat-irons"

    def _catalog_page(pnum: int) -> str:
        # 5 real grid cards per page across pages 1..2 (10 products reported),
        # plus navbar "Best Sellers", footer unrelated "?p=999", and rotating recommendations widget!
        cards = "".join(
            f'<article data-product-id="iron-{pnum}-{i}"><a href="/p/ceramic-flat-iron-{pnum}-{i}/pim-{pnum}0{i}">'
            f'<img src="x.jpg"/><h2>Flat Iron {pnum}-{i}</h2><span>$99.00</span></a></article>'
            for i in range(1, 6)
        )
        # Every page also injects brand-new "Recommended For You" items outside main catalog
        rec_cards = "".join(
            f'<article data-product-id="rec-{pnum}-{i}"><a href="/p/lip-gloss-rec-{pnum}-{i}/pim-9{pnum}{i}">'
            f'<img src="r.jpg"/><h2>Lip Gloss {pnum}-{i}</h2><span>$18.00</span></a></article>'
            for i in range(1, 4)
        )
        pager = (
            f'<div class="pagination"><a href="{base_url}?page={pnum + 1}">Next</a></div>'
            if pnum <= 20
            else ""
        )
        return f"""
        <html><body>
          <header><nav><a href="/shop/best-sellers?sort=best">Best Sellers</a></nav></header>
          <h1>Flat Irons</h1><span>10 results</span>
          <main>
            <div class="product-grid">{cards if pnum <= 2 else ""}</div>
            <section class="recommendations-carousel">
              <h2>You may also like</h2>
              {rec_cards}
            </section>
            {pager}
          </main>
          <footer>
            <a href="/promo/holiday-deals?p=999">Promo</a>
            <a aria-label="Next" href="/shop/curling-irons?page=2">Off-category next</a>
          </footer>
        </body></html>
        """

    p1_html = _catalog_page(1)
    settings = DiscoverySettings(full_list_capture=True, max_pages=150)

    # 1. Sort resolver MUST NOT follow navbar link to /shop/best-sellers
    sort_res = resolve_sorted_url(base_url, p1_html, settings)
    assert sort_res.resolved_url == base_url
    assert sort_res.sort_source == "default_order"

    fetched_urls: list[str] = []

    class _EndlessTrapFetcher:
        def fetch_page(self, url: str, expected_text: str | None = None) -> PageResponse:
            import re as _re
            fetched_urls.append(url)
            m = _re.search(r"[?&]page=(\d+)", url)
            pnum = int(m.group(1)) if m else 1
            return PageResponse(url=url, final_url=url, status_code=200, text=_catalog_page(pnum), ok=True)

    out = crawl_and_sample_listing(base_url, p1_html, _EndlessTrapFetcher(), settings)

    # Must stop right after page 2 + empty organic grid check on page 3 (must NEVER crawl 150 pages or scrape rec widgets!)
    assert len(fetched_urls) <= 2
    assert len(out.full_catalog_items) == 10
    assert all("/p/ceramic-flat-iron-" in it.url for it in out.full_catalog_items)


def test_total_count_ignores_smaller_filter_or_page1_jsonld_counts_and_fetches_page2():
    """Smaller sidebar/JSON-LD counts must never clamp catalog target below Page-1 count or real total."""
    from bs4 import BeautifulSoup
    from darkdata_scraper.config import DiscoverySettings
    from darkdata_scraper.discovery.listing_crawler import _extract_total_count, crawl_and_sample_listing
    from darkdata_scraper.discovery.page_fetcher import PageResponse

    base_url = "https://www.beautyretail.example.com/shop/tools-brushes/hair-styling-tools/flat-irons"

    def _p1_with_traps(include_banner: bool = True) -> str:
        cards = "".join(
            f'<article data-product-id="iron-1-{i}"><a href="/p/ceramic-flat-iron-1-{i}/pim-10{i}">'
            f'<img src="x.jpg"/><h2>Flat Iron 1-{i}</h2><span>$99.00</span></a></article>'
            for i in range(1, 11)
        )
        banner = '<div id="product-listing-wrapper-resultslabel">20 results</div>' if include_banner else ""
        return f"""
        <html><head>
          <script type="application/ld+json">{{"@type":"ItemList","numberOfItems":8}}</script>
          <script type="application/ld+json">{{"@type":"ItemList","numberOfItems":10}}</script>
        </head><body>
          <aside class="filters"><span>5 results</span></aside>
          <h1>Flat Irons</h1>
          {banner}
          <main>{cards}<a href="{base_url}?page=2">Next</a></main>
        </body></html>
        """

    def _p2_html() -> str:
        cards = "".join(
            f'<article data-product-id="iron-2-{i}"><a href="/p/ceramic-flat-iron-2-{i}/pim-20{i}">'
            f'<img src="x.jpg"/><h2>Flat Iron 2-{i}</h2><span>$119.00</span></a></article>'
            for i in range(1, 11)
        )
        return f"<html><body><h1>Flat Irons</h1><main>{cards}</main></body></html>"

    # Case 1: visible '20 results' beats JSON-LD page size (10) & sidebar/smaller count (5, 8)
    p1_html = _p1_with_traps(include_banner=True)
    assert _extract_total_count(BeautifulSoup(p1_html, "lxml"), min_count=10) == 20

    class _TwoPageFetcher:
        def fetch_page(self, url: str, expected_text: str | None = None) -> PageResponse:
            if "page=2" in url:
                return PageResponse(url=url, final_url=url, status_code=200, text=_p2_html(), ok=True)
            return PageResponse(url=url, final_url=url, status_code=404, text="", ok=False, error="404")

    settings = DiscoverySettings(full_list_capture=True, max_pages=10)
    out = crawl_and_sample_listing(base_url, p1_html, _TwoPageFetcher(), settings)
    assert out.total_products_detected == 20
    assert out.pages_fetched == 2
    assert len(out.full_catalog_items) == 20

    # Case 2: JSON-LD only lists Page-1's 10 items with explicit Next link -> still fetches Page 2!
    out_no_banner = crawl_and_sample_listing(
        base_url, _p1_with_traps(include_banner=False), _TwoPageFetcher(), settings
    )
    assert out_no_banner.pages_fetched == 2
    assert len(out_no_banner.full_catalog_items) == 20


def test_parallel_hidden_path_probe_and_wave_concurrent_crawl_with_embedded_total_pages():
    """Verify dataLayer total_pages extraction, Tier-1 parallel /2/ probe, and 4-wide ordered wave crawl."""
    import threading
    from bs4 import BeautifulSoup
    from darkdata_scraper.config import DiscoverySettings
    from darkdata_scraper.discovery.listing_crawler import _extract_total_pages, crawl_and_sample_listing
    from darkdata_scraper.discovery.page_fetcher import PageResponse

    base_url = "https://www.tiendaejemplo.es/electrodomesticos/frigorificos-y-neveras/"
    total_pages_real = 10
    per_page = 6  # 60 total products

    def _no_pager_html(pnum: int) -> str:
        cards = "".join(
            f'<article><a href="/electrodomesticos/A{pnum}00{i}-frigo-{pnum}-{i}/">'
            f'<img src="f.jpg"/><h2>Frigorifico {pnum}-{i}</h2><span>{600 + i * 20} €</span></a></article>'
            for i in range(1, per_page + 1)
        )
        return (
            "<html><head>"
            f'<script>dataLayer = [{{"plp":{{"total_pages":{total_pages_real},"total_products":{total_pages_real * per_page}}}}}];</script>'
            "</head><body>"
            f"<h1>Frigoríficos</h1><span>({total_pages_real * per_page} productos)</span>"
            f"<main>{cards}</main></body></html>"
        )

    assert _extract_total_pages(BeautifulSoup(_no_pager_html(1), "lxml")) == total_pages_real

    lock = threading.Lock()
    fetched: list[str] = []

    class _ConcurrentPathFetcher:
        def fetch_page(self, url: str, expected_text: str | None = None) -> PageResponse:
            with lock:
                fetched.append(url)
            if "?" in url:
                return PageResponse(url=url, final_url=base_url, status_code=200, text=_no_pager_html(1), ok=True)
            m = re.search(r"/(\d+)/?$", url)
            if not m:
                return PageResponse(url=url, final_url=url, status_code=404, text="", ok=False, error="404")
            pnum = int(m.group(1))
            if 2 <= pnum <= total_pages_real:
                return PageResponse(url=url, final_url=url, status_code=200, text=_no_pager_html(pnum), ok=True)
            return PageResponse(url=url, final_url=url, status_code=404, text="", ok=False, error="404")

    import re
    settings = DiscoverySettings(
        full_list_capture=True,
        infinite_scroll_enabled=False,
        listing_crawl_concurrency=4,
    )
    out = crawl_and_sample_listing(base_url, _no_pager_html(1), _ConcurrentPathFetcher(), settings)

    assert out.total_products_detected == 60
    assert out.pages_fetched == 10
    assert len(out.full_catalog_items) == 60
    # Strict ascending page & rank ordering preserved even under 4-wide wave fetches!
    pages_in_order = [it.listing_page for it in out.full_catalog_items]
    assert pages_in_order == sorted(pages_in_order)
    # Tier-1 parallel probe only touched ?page=2 and /2/, never ?p=2 or ?currentPage=2!
    assert f"{base_url}?p=2" not in fetched
    assert f"{base_url}?currentPage=2" not in fetched


def test_cp_pagination_param_detection_and_hidden_probing():
    """Verify generic ?cp=N (current page) query param is detected, excluded from PDPs, and crawled."""
    import re
    from bs4 import BeautifulSoup
    from darkdata_scraper.config import DiscoverySettings
    from darkdata_scraper.discovery.listing_crawler import _detect_page_param, crawl_and_sample_listing
    from darkdata_scraper.discovery.page_fetcher import PageResponse

    base_url = "https://electronics.example.com/site/searchpage.jsp?id=pcat17071"

    def _cp_html(pnum: int, with_link: bool = False) -> str:
        cards = "".join(
            f'<article data-product-id="watch-{pnum}-{i}"><a href="/site/smartwatch-{pnum}-{i}/{pnum}00{i}.p">'
            f'<img src="w.jpg"/><h2>Smartwatch {pnum}-{i}</h2><span>$249.00</span></a></article>'
            for i in range(1, 5)
        )
        link = f'<a href="{base_url}&cp={pnum + 1}">{pnum + 1}</a>' if (with_link and pnum < 3) else ""
        return f"<html><body><h1>Smartwatches</h1><span>12 results</span><main>{cards}{link}</main></body></html>"

    # 1. Explicit ?cp=2 link on Page 1 is detected cleanly
    assert _detect_page_param(BeautifulSoup(_cp_html(1, with_link=True), "lxml"), base_url) == "cp"

    # 2. Hidden ?cp=2 probing works even without explicit pagination links
    class _CpFetcher:
        def fetch_page(self, url: str, expected_text: str | None = None) -> PageResponse:
            m = re.search(r"[?&]cp=(\d+)", url)
            if not m:
                return PageResponse(url=url, final_url=base_url, status_code=200, text=_cp_html(1), ok=True)
            pnum = int(m.group(1))
            if pnum in (2, 3):
                return PageResponse(url=url, final_url=url, status_code=200, text=_cp_html(pnum), ok=True)
            return PageResponse(url=url, final_url=url, status_code=404, text="", ok=False, error="404")

    settings = DiscoverySettings(full_list_capture=True, infinite_scroll_enabled=False, listing_crawl_concurrency=4)
    out = crawl_and_sample_listing(base_url, _cp_html(1, with_link=False), _CpFetcher(), settings)
    assert out.pages_fetched == 3
    assert len(out.full_catalog_items) == 12


def test_overlay_anchor_title_backfill_and_minority_editorial_not_rescued():
    """Backfill titles from sibling/duplicate anchors and block weak minority editorial rescues."""
    from darkdata_scraper.config import DiscoverySettings
    from darkdata_scraper.discovery.listing_crawler import _extract_page_items, _infer_pdp_url_patterns
    from darkdata_scraper.discovery.pdp_classifier import PdpClassifier
    from darkdata_scraper.models import RejectedUrl

    base_url = "https://www.coolblue.de/en/coffee-machines/espresso-machines/fully-automatic-espresso-machines/filter"
    cards = []
    for i in range(1, 17):
        pid = 876220 + i
        href = f"/en/product/{pid}/philips-2200-ep222{i}-10.html"
        cards.append(
            f'<div class="product-card"><div class="inner">'
            f'<a href="{href}"></a>'
            f'<span><a href="{href}">Philips 2200 EP222{i}/10</a></span>'
            f"<div><span>€ 299,-</span></div>"
            f"</div></div>"
        )
    # Add 3 editorial /c/ links that must NOT be rescued into product cards
    editorial = "".join(
        f'<div><a href="/en/c/{slug}.html">{label}</a></div>'
        for slug, label in (("business", "Business"), ("app", "Our app"), ("about-us", "About"))
    )
    html = f"<html><body><main>{''.join(cards)}{editorial}</main></body></html>"

    settings = DiscoverySettings()
    clf = PdpClassifier(base_url, settings)
    rejected: list[RejectedUrl] = []
    inferred = []
    items, _ = _extract_page_items(html, base_url, 1, clf, settings, rejected, inferred_patterns=inferred)

    assert len(items) == 16
    assert items[0].title == "Philips 2200 EP2221/10"
    assert items[0].product_id == "876221"
    assert all("/en/product/" in it.url for it in items)
    assert all(it.title and it.title.startswith("Philips 2200") for it in items)

    # Even directly passing minority editorial URLs alongside 16 PDPs must not emit a locale-only pattern
    seeds = [it.url for it in items] + [
        f"https://www.coolblue.de/en/c/{s}.html" for s in ("business", "app", "about-us")
    ]
    pats = _infer_pdp_url_patterns(seeds)
    assert len(pats) == 1
    assert any(kind == "num" for kind, _ in pats[0])


def test_page_only_jsonld_itemlist_does_not_suppress_hidden_pagination_probe():
    """Page-1-only JSON-LD ItemList (numberOfItems == len(itemListElement) == len(p1_items)) must not block ?page=2 probing."""
    import json
    import re
    from bs4 import BeautifulSoup
    from darkdata_scraper.config import DiscoverySettings
    from darkdata_scraper.discovery.listing_crawler import _extract_total_count, crawl_and_sample_listing
    from darkdata_scraper.discovery.page_fetcher import PageResponse

    base_url = "https://www.coolblue.example.de/en/coffee-machines/espresso-machines/filter?sort=most-sold"

    def _page_html(pnum: int) -> str:
        cards = "".join(
            f'<div class="product-card"><a href="/en/product/{pnum}00{i}/philips-{pnum}-{i}.html"></a>'
            f'<span><a href="/en/product/{pnum}00{i}/philips-{pnum}-{i}.html">Philips {pnum}-{i}</a></span>'
            f"<div><span>€ 399,-</span></div></div>"
            for i in range(1, 11)
        )
        elems = [
            {"@type": "ListItem", "position": i, "url": f"https://www.coolblue.example.de/en/product/{pnum}00{i}/philips-{pnum}-{i}.html"}
            for i in range(1, 11)
        ]
        ld = json.dumps({"@context": "https://schema.org", "@type": "ItemList", "numberOfItems": 10, "itemListElement": elems})
        # Off-path pagination link (mirrors Coolblue's /filter/coffee-machines/...?page=2)
        pager = (
            '<nav aria-label="Paging"><a aria-label="next page" href="/filter/coffee-machines/espresso-machines/filter?sort=most-sold&page=2">Next</a></nav>'
            if pnum == 1
            else ""
        )
        return f'<html><head><script type="application/ld+json">{ld}</script></head><body><main>{cards}{pager}</main></body></html>'

    p1 = _page_html(1)
    assert _extract_total_count(BeautifulSoup(p1, "lxml"), min_count=10) is None

    class _TwoPageFetcher:
        def fetch_page(self, url: str, expected_text: str | None = None) -> PageResponse:
            m = re.search(r"[?&]page=(\d+)", url)
            if not m:
                return PageResponse(url=url, final_url=url, status_code=404, text="", ok=False, error="404")
            pnum = int(m.group(1))
            if pnum == 2:
                return PageResponse(url=url, final_url=url, status_code=200, text=_page_html(2), ok=True)
            return PageResponse(url=url, final_url=url, status_code=404, text="", ok=False, error="404")

    settings = DiscoverySettings(full_list_capture=True, infinite_scroll_enabled=False, listing_crawl_concurrency=4)
    out = crawl_and_sample_listing(base_url, p1, _TwoPageFetcher(), settings)
    assert out.pages_fetched == 2
    assert len(out.full_catalog_items) == 20
