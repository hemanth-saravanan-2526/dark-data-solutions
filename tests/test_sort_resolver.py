"""Tests for 3-Tier Auto-Sort URL resolution."""

from darkdata_scraper.config import DiscoverySettings
from darkdata_scraper.discovery.sort_resolver import resolve_sorted_url


def test_tier1_user_provided_sort_param_kept():
    settings = DiscoverySettings()
    url = "https://shop.example.com/jackets?order=popularity&color=black"
    res = resolve_sorted_url(url, "<html></html>", settings)
    assert res.sort_source == "user_provided"
    assert res.resolved_url == url


def test_tier2_auto_detected_select_dropdown():
    settings = DiscoverySettings()
    html = """
    <select name="sort_by">
      <option value="featured">Featured</option>
      <option value="best-selling">Best Selling</option>
    </select>
    """
    res = resolve_sorted_url("https://shop.example.com/jackets", html, settings)
    assert res.sort_source == "auto_detected"
    assert "sort_by=best-selling" in res.resolved_url


def test_tier2_shopify_collection_shortcut():
    settings = DiscoverySettings()
    html = '<script src="https://cdn.shopify.com/s/files/theme.js"></script>'
    res = resolve_sorted_url("https://shop.example.com/collections/audio", html, settings)
    assert res.sort_source == "auto_detected"
    assert res.resolved_url == "https://shop.example.com/collections/audio?sort_by=best-selling"


def test_tier3_default_order_fallback():
    settings = DiscoverySettings()
    res = resolve_sorted_url("https://shop.example.com/jackets", "<html><h1>Jackets</h1></html>", settings)
    assert res.sort_source == "default_order"
    assert res.resolved_url == "https://shop.example.com/jackets"
