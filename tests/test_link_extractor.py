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
