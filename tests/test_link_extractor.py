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
    # Lower page_jump_threshold to 50 so N=60 exercises Page-Jump Mode
    run_ctx = RunContext(run_id="test-jump", runs_root=tmp_path)
    fetcher = MockFixtureFetcher(FIXTURES)
    profile = SiteProfile()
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
