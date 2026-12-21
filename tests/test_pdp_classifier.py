"""Tests for URL normalization and PDP-only classification (including live-probe noise)."""

from bs4 import BeautifulSoup

from darkdata_scraper.config import DiscoverySettings
from darkdata_scraper.discovery.pdp_classifier import PdpClassifier


def test_rejects_live_probe_noise_and_non_pdp_urls():
    clf = PdpClassifier("https://www.boat-lifestyle.com/collections/music-1", DiscoverySettings())

    bad_urls = [
        "/products/${product.handle}?view=quick-buy-drawer",
        "/products/{{handle}}",
        "/products/boat-rockerz-prime-205.js",
        "https://pinterest.com/pin/create/button/?url=https://www.boat-lifestyle.com/products/x",
        "https://twitter.com/share?url=https://www.boat-lifestyle.com/products/x",
        "https://www.boat-lifestyle.com/en-ae/products/boat-rockerz-prime-205",
        "/cart",
        "/checkout",
        "/collections/wireless-earbuds",
        "/blogs/news/top-headphones",
    ]
    for u in bad_urls:
        ok, _, _ = clf.classify(u)
        assert not ok, f"Expected rejection for {u}"


def test_normalizes_collection_product_and_collapses_variants():
    clf = PdpClassifier("https://www.boat-lifestyle.com/collections/music-1", DiscoverySettings())
    ok, norm, _ = clf.classify(
        "/collections/music-1/products/boat-rockerz-prime-205?variant=999&utm_source=ig&fbclid=abc"
    )
    assert ok
    assert norm == "https://www.boat-lifestyle.com/products/boat-rockerz-prime-205"


def test_dom_card_scoring_for_flat_slugs():
    clf = PdpClassifier("https://flatstore.example.com/dresses", DiscoverySettings())
    soup = BeautifulSoup(
        '<article><img src="a.jpg"><a href="/silk-midi-dress-1234">Silk Dress</a><span>$149.00</span></article>',
        "lxml",
    )
    anchor = soup.find("a")
    ok, norm, reason = clf.classify(anchor["href"], anchor_tag=anchor)
    assert ok
    assert norm == "https://flatstore.example.com/silk-midi-dress-1234"
    assert reason.startswith("dom_score:")


def test_dual_id_double_dash_pdp_vs_category_urls():
    clf = PdpClassifier("https://www.simons.ca/en/women-clothing/coats-jackets--6685", DiscoverySettings())

    ok, norm, reason = clf.classify(
        "/en/women-clothing/coats-jackets/wool-felt/long-double-breasted-felt-overcoat--11843-218785?catId=6685&colourId=0"
    )
    assert ok
    assert reason == "positive_pdp_pattern"
    assert (
        norm
        == "https://www.simons.ca/en/women-clothing/coats-jackets/wool-felt/long-double-breasted-felt-overcoat--11843-218785?catId=6685"
    )

    for non_pdp in (
        "/en/women-clothing/coats-jackets/wool-felt--6688",
        "/en/home-decor/christmas-collection--c9582",
        "/en/information/shipping--a4537",
        "/en/vision--vision",
    ):
        is_pdp, _, _ = clf.classify(non_pdp)
        assert not is_pdp, f"Expected non-PDP rejection for {non_pdp}"


def test_rejects_same_listing_and_pagination_links_and_allows_brand_slugs():
    base = "https://www.retailer.example.com/women/shoes/boots/cat/?cid=6455"
    clf = PdpClassifier(base, DiscoverySettings())

    # Same listing path or pagination query param wrapped inside a container with an image + price must still be rejected
    html = """
    <html><body>
      <div class="wrapper">
        <img src="thumb.jpg"/><span>$89.00</span>
        <a id="same" href="/women/shoes/boots/cat?cid=6455&page=5">Page 5</a>
        <a id="queryp" href="/women/shoes/boots?p=2">Next List</a>
        <div class="pagination-bar"><a id="pagdom" href="/brand/item-page-only">2</a></div>
      </div>
    </body></html>
    """
    soup = BeautifulSoup(html, "lxml")
    for aid in ("same", "queryp", "pagdom"):
        a = soup.find("a", id=aid)
        ok, _, reason = clf.classify(a["href"], anchor_tag=a)
        assert not ok, f"Expected pagination/same-listing rejection for {aid}, got ok with {reason}"

    # Brand path slug '/na-kd/...' must NOT be rejected as cross_locale, whereas '/en-ae/...' MUST be rejected
    brand_html = '<article><img src="b.jpg"><a href="/na-kd/na-kd-ankle-boot/prd/998877">Boot</a><span>£65.00</span></article>'
    brand_anchor = BeautifulSoup(brand_html, "lxml").find("a")
    ok_brand, norm_brand, reason_brand = clf.classify(brand_anchor["href"], anchor_tag=brand_anchor)
    assert ok_brand, f"Expected /na-kd brand slug to pass locale check, got {reason_brand}"
    assert norm_brand == "https://www.retailer.example.com/na-kd/na-kd-ankle-boot/prd/998877"

    ok_loc, _, reason_loc = clf.classify("/en-ae/na-kd/na-kd-ankle-boot/prd/998877", anchor_tag=brand_anchor)
    assert not ok_loc and reason_loc == "cross_locale:en-ae"


def test_html_sku_pattern_preserves_zalando_and_rejects_editorial_html():
    zalando_clf = PdpClassifier("https://www.zalando.ie/mens-clothing-jackets/", DiscoverySettings())
    ok_z, _, reason_z = zalando_clf.classify(
        "https://www.zalando.ie/alessandro-zavetti-nevori-puffer-jacket-winter-jacket-jet-black-alk22t02b-q11.html"
    )
    assert ok_z and reason_z == "positive_pdp_pattern"

    coolblue_clf = PdpClassifier(
        "https://www.coolblue.de/en/coffee-machines/espresso-machines/fully-automatic-espresso-machines/filter",
        DiscoverySettings(),
    )
    for bad in (
        "/en/advice/choosing-fully-automatic-espresso-machines.html",
        "/en/c/coolblue-has-the-chip-leading-shops-2026-quality-mark.html",
        "/en/c/business.html",
    ):
        ok_bad, _, reason_bad = coolblue_clf.classify(bad)
        assert not ok_bad, f"Expected non-PDP rejection for {bad}, got ok ({reason_bad})"
