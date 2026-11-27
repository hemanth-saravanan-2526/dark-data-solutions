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
