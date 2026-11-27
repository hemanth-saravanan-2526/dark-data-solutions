"""Sorted listing crawler: organic PDP ordering, Page-1 filters, and Page-Jump sampling."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Callable
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup, Tag

from darkdata_scraper.config import DiscoverySettings
from darkdata_scraper.discovery.page_fetcher import ListingPageFetcher
from darkdata_scraper.discovery.pdp_classifier import PdpClassifier
from darkdata_scraper.discovery.sampler import compute_target_ranks
from darkdata_scraper.models import (
    ListingFilterFacet,
    RejectedUrl,
    SampledProductMeta,
)

_COUNT_PATTERNS = [
    re.compile(r"\bof\s+([\d,]+)\s+(?:items?|products?|results?|styles?)\b", re.I),
    re.compile(r"\b([\d,]+)\s+(?:items?|products?|styles?|results?)\b", re.I),
]
_PAGE_OF_PATTERNS = [
    re.compile(r"\bpage\s+\d+\s+of\s+([\d,]+)\b", re.I),
    re.compile(r"\b\d+\s*/\s*([\d,]+)\b"),
]
_IGNORED_FILTER_LABELS = frozenset(
    {"filter", "filters", "sort", "sort by", "show all filters", "clear all", "reset", "apply"}
)
_PRICE_RE = re.compile(r"(?:[$€£₹]|USD|EUR|GBP|INR)\s*[\d,]+(?:\.\d{1,2})?", re.I)
_REVIEW_COUNT_RE = re.compile(r"\((\d{1,5})\)|\b(\d{1,5})\s+reviews?\b", re.I)
_PAGINATION_PARAM_RE = re.compile(r"[?&](page|p|pg)=(\d+)", re.I)


@dataclass
class OrganicListingItem:
    """One organic PDP card extracted from a listing page."""

    url: str
    listing_page: int
    position_on_page: int
    title: str | None = None
    price: str | None = None
    review_count: int | None = None


@dataclass
class CrawlOutput:
    """Combined output of listing crawl + sampling."""

    sampled_products: list[SampledProductMeta]
    listing_filters: list[ListingFilterFacet]
    rejected_urls: list[RejectedUrl]
    total_products_detected: int
    pages_fetched: int
    traversal_mode: str


def _is_sponsored_container(tag: Tag, ad_indicators: list[str]) -> bool:
    attrs_blob = " ".join(
        [
            " ".join(tag.get("class", [])),
            tag.get("data-sponsored", ""),
            tag.get("data-ad", ""),
            tag.get("aria-label", ""),
        ]
    ).lower()
    if any(tok in attrs_blob for tok in ad_indicators):
        return True
    badge = tag.find(
        lambda el: el.name in {"span", "div", "small", "p"}
        and el.get_text(" ", strip=True).lower() in set(ad_indicators)
    )
    return badge is not None


def _find_card_container(anchor: Tag) -> Tag:
    """Locate the enclosing product card element for an anchor tag."""
    semantic = anchor.find_parent(["article", "li"])
    if semantic is not None:
        return semantic
    cur: Tag | None = anchor
    for _ in range(4):
        parent_div = cur.find_parent("div") if cur is not None else None
        if parent_div is None:
            break
        text_blob = parent_div.get_text(" ", strip=True)
        if len(text_blob) <= 500 and _PRICE_RE.search(text_blob):
            return parent_div
        cur = parent_div
    return anchor.find_parent("div") or anchor


def _extract_card_details(anchor: Tag) -> tuple[str | None, str | None, int | None]:
    container = _find_card_container(anchor)
    title_el = container.find(["h2", "h3", "h4"]) or anchor
    title = re.sub(r"\s+", " ", title_el.get_text(" ", strip=True)).strip() or None
    text_blob = container.get_text(" ", strip=True)
    price_m = _PRICE_RE.search(text_blob)
    price = price_m.group(0) if price_m else None
    rev_m = _REVIEW_COUNT_RE.search(text_blob)
    review_count: int | None = None
    if rev_m:
        raw_num = rev_m.group(1) or rev_m.group(2)
        if raw_num:
            review_count = int(raw_num)
    return title, price, review_count


def extract_listing_filters(soup: BeautifulSoup) -> list[ListingFilterFacet]:
    """Extract existing shopper filter facets & options from listing Page 1."""
    facets: list[ListingFilterFacet] = []
    seen_names: set[str] = set()

    filter_roots = soup.select(
        "aside, [data-testid*='filter' i], [id*='filter' i], "
        "[class*='filter' i], [class*='facet' i], [aria-label*='filter' i]"
    )
    for root in filter_roots:
        groups = root.select("details, fieldset, section, .filter-group, .facet-group")
        if not groups:
            groups = [root]
        for group in groups:
            heading_el = group.find(["summary", "legend", "h2", "h3", "h4", "button"])
            if heading_el is None:
                continue
            name = re.sub(r"\s+", " ", heading_el.get_text(" ", strip=True)).strip()
            if not name or len(name) > 50 or name.lower() in _IGNORED_FILTER_LABELS:
                continue
            if name.lower() in seen_names:
                continue
            options: list[str] = []
            for opt_el in group.select("label, a, li, option"):
                opt_txt = re.sub(r"\s+", " ", opt_el.get_text(" ", strip=True)).strip()
                # Strip trailing counts like "Black (14)"
                opt_txt = re.sub(r"\s*\(\d+\)\s*$", "", opt_txt).strip()
                if opt_txt and opt_txt.lower() != name.lower() and opt_txt not in options:
                    options.append(opt_txt)
            if options:
                seen_names.add(name.lower())
                facets.append(ListingFilterFacet(name=name, options=options[:50]))

    # Also capture collapsed quick-filter drawer buttons (e.g. modern React filter toolbars)
    for btn in soup.select(
        "[data-testid='filters-list'] button, [data-test-id='filter-button'], "
        "[data-testid*='quick-filter' i] button"
    ):
        raw_label = btn.get_text(" ", strip=True)
        if not raw_label:
            aria_el = btn.find(attrs={"aria-label": True})
            raw_label = aria_el.get("aria-label", "") if aria_el else (btn.get("aria-label") or "")
        name = re.sub(r"^filter\s+by\s+", "", re.sub(r"\s+", " ", raw_label).strip(), flags=re.I)
        if not name or len(name) > 50 or name.lower() in _IGNORED_FILTER_LABELS:
            continue
        if name.lower() not in seen_names:
            seen_names.add(name.lower())
            facets.append(ListingFilterFacet(name=name, options=[]))

    return facets


def _extract_total_pages(soup: BeautifulSoup) -> int | None:
    """Detect total page count from 'Page 1 of N' pagination banners or page links."""
    containers = soup.select(
        "[data-testid*='pagination' i], nav[aria-label*='pagination' i], .pagination"
    )
    search_nodes = list(containers)
    for el in containers:
        if el.parent is not None:
            search_nodes.append(el.parent)
    for node in search_nodes:
        txt = re.sub(r"\s+", " ", node.get_text(" ", strip=True))
        for pat in _PAGE_OF_PATTERNS:
            m = pat.search(txt)
            if m:
                val = int(m.group(1).replace(",", ""))
                if val > 1:
                    return val
    return None


def _extract_total_count(soup: BeautifulSoup) -> int | None:
    # Check JSON-LD ItemList numberOfItems first.
    for script in soup.find_all("script", type=re.compile(r"ld\+json", re.I)):
        try:
            payload = json.loads(script.string or "")
        except json.JSONDecodeError:
            continue
        blocks = payload if isinstance(payload, list) else [payload]
        for block in blocks:
            if isinstance(block, dict) and block.get("@type") == "ItemList":
                num = block.get("numberOfItems")
                if isinstance(num, int) and num > 0:
                    return num

    # Search visible product count banners.
    for el in soup.select("[data-testid*='count' i], [class*='count' i], [class*='total' i], h1, p, span"):
        txt = el.get_text(" ", strip=True)
        if len(txt) > 120:
            continue
        for pat in _COUNT_PATTERNS:
            m = pat.search(txt)
            if m:
                val = int(m.group(1).replace(",", ""))
                if val > 0:
                    return val
    return None


def _find_next_page_url(soup: BeautifulSoup, current_url: str) -> str | None:
    link_next = soup.find("link", rel=lambda r: r and "next" in r)
    if link_next and link_next.get("href"):
        return urljoin(current_url, link_next["href"])
    a_next = soup.find("a", rel=lambda r: r and "next" in r, href=True)
    if a_next:
        return urljoin(current_url, a_next["href"])
    for a in soup.select("a[aria-label*='next' i][href], a.next[href], .pagination a[href]"):
        txt = a.get_text(" ", strip=True).lower()
        aria = (a.get("aria-label") or "").lower()
        if "next" in txt or "next" in aria or txt in {">", "›", "»"}:
            return urljoin(current_url, a["href"])
    return None


def _detect_page_param(soup: BeautifulSoup, current_url: str) -> str | None:
    for el in soup.select("a[href], link[href]"):
        m = _PAGINATION_PARAM_RE.search(el["href"])
        if m:
            return m.group(1)
    parsed = urlparse(current_url)
    qs = parse_qs(parsed.query)
    for key in ("page", "p", "pg"):
        if key in qs:
            return key
    return None


def _with_page_param(url: str, param: str, page_num: int) -> str:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    qs[param] = [str(page_num)]
    return urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))


def _extract_page_items(
    html: str,
    page_url: str,
    page_num: int,
    classifier: PdpClassifier,
    settings: DiscoverySettings,
    rejected_out: list[RejectedUrl],
) -> tuple[list[OrganicListingItem], BeautifulSoup]:
    soup = BeautifulSoup(html, "lxml")
    items: list[OrganicListingItem] = []
    seen_on_page: set[str] = set()

    # Check JSON-LD ItemList URLs first.
    json_ld_urls: set[str] = set()
    for script in soup.find_all("script", type=re.compile(r"ld\+json", re.I)):
        try:
            data = json.loads(script.string or "")
        except json.JSONDecodeError:
            continue
        blocks = data if isinstance(data, list) else [data]
        for b in blocks:
            if isinstance(b, dict) and b.get("@type") == "ItemList":
                for elem in b.get("itemListElement", []):
                    if isinstance(elem, dict):
                        u = elem.get("url") or (
                            elem.get("item", {}).get("url")
                            if isinstance(elem.get("item"), dict)
                            else None
                        )
                        if u:
                            json_ld_urls.add(u)

    def _scan_scope(scope_node: Tag | BeautifulSoup) -> tuple[list[OrganicListingItem], list[RejectedUrl]]:
        found: list[OrganicListingItem] = []
        rejected_local: list[RejectedUrl] = []
        seen_on_page: set[str] = set()
        pos = 0
        for anchor in scope_node.find_all("a", href=True):
            if anchor.find_parent(["nav", "header", "footer"]):
                continue
            card = _find_card_container(anchor)
            if card is not anchor and _is_sponsored_container(card, settings.ad_indicators):
                rejected_local.append(
                    RejectedUrl(url=anchor["href"], reason="sponsored_or_ad_tile", source_page=page_url)
                )
                continue

            raw_href = anchor["href"]
            is_pdp, norm_url, reason = classifier.classify(
                raw_href,
                anchor_tag=anchor,
                from_json_ld=(raw_href in json_ld_urls),
            )
            if not is_pdp or norm_url is None:
                rejected_local.append(RejectedUrl(url=raw_href, reason=reason, source_page=page_url))
                continue
            if norm_url in seen_on_page:
                continue

            seen_on_page.add(norm_url)
            pos += 1
            title, price, review_count = _extract_card_details(anchor)
            found.append(
                OrganicListingItem(
                    url=norm_url,
                    listing_page=page_num,
                    position_on_page=pos,
                    title=title,
                    price=price,
                    review_count=review_count,
                )
            )
        return found, rejected_local

    # Prefer anchors inside main listing/grid containers, falling back to full document
    # when <main> holds only editorial/promo banners and the product grid sits outside it.
    primary_scope = soup.select_one("main, #main, #MainContent, [role='main']")
    items: list[OrganicListingItem] = []
    rejected_local: list[RejectedUrl] = []
    if primary_scope is not None:
        items, rejected_local = _scan_scope(primary_scope)
    if not items:
        items, rejected_local = _scan_scope(soup)
    rejected_out.extend(rejected_local)

    seen_on_page = {it.url for it in items}
    pos = len(items)

    # Supplement from JSON-LD ItemList if HTML anchors yielded nothing.
    if not items and json_ld_urls:
        for raw_u in json_ld_urls:
            is_pdp, norm_url, reason = classifier.classify(raw_u, from_json_ld=True)
            if is_pdp and norm_url and norm_url not in seen_on_page:
                seen_on_page.add(norm_url)
                pos += 1
                items.append(
                    OrganicListingItem(url=norm_url, listing_page=page_num, position_on_page=pos)
                )

    return items, soup


def _try_shopify_products_json(
    sorted_url: str,
    fetcher: ListingPageFetcher,
    settings: DiscoverySettings,
) -> list[OrganicListingItem] | None:
    parsed = urlparse(sorted_url)
    m = re.match(r"^(/collections/[^/]+)", parsed.path, re.I)
    if not m:
        return None
    coll_base = f"{parsed.scheme}://{parsed.netloc}{m.group(1)}/products.json"
    items: list[OrganicListingItem] = []
    seen: set[str] = set()
    for page in range(1, min(settings.max_pages, 10) + 1):
        resp = fetcher.fetch_page(f"{coll_base}?limit=250&page={page}")
        if not resp.ok:
            break
        try:
            payload = json.loads(resp.text)
        except json.JSONDecodeError:
            break
        products = payload.get("products", [])
        if not products:
            break
        for idx, prod in enumerate(products, start=1):
            handle = prod.get("handle")
            if not handle:
                continue
            pdp_url = f"{parsed.scheme}://{parsed.netloc}/products/{handle}"
            if pdp_url in seen:
                continue
            seen.add(pdp_url)
            price = None
            if prod.get("variants"):
                price = str(prod["variants"][0].get("price"))
            items.append(
                OrganicListingItem(
                    url=pdp_url,
                    listing_page=page,
                    position_on_page=idx,
                    title=prod.get("title"),
                    price=price,
                )
            )
        if len(products) < 250:
            break
    return items or None


def crawl_and_sample_listing(
    sorted_url: str,
    page1_html: str,
    fetcher: ListingPageFetcher,
    settings: DiscoverySettings,
    on_event: Callable[[str], None] | None = None,
) -> CrawlOutput:
    """
    Crawl organic PDP links in listing order, capture Page-1 filters, and apply 25-PDP sampling.
    """
    def _emit(msg: str) -> None:
        if on_event is not None:
            on_event(msg)

    classifier = PdpClassifier(sorted_url, settings)
    rejected: list[RejectedUrl] = []

    p1_items, p1_soup = _extract_page_items(page1_html, sorted_url, 1, classifier, settings, rejected)
    filters = extract_listing_filters(p1_soup)
    total_detected = _extract_total_count(p1_soup)
    _emit(
        f"Page 1 parsed: {len(p1_items)} organic PDPs, {len(filters)} filter facets, "
        f"total catalog={total_detected or 'unknown'}"
    )

    # Shopify JSON fallback if HTML grid was client-side JS rendered with 0 product links.
    if not p1_items and settings.shopify_json_fallback:
        shopify_items = _try_shopify_products_json(sorted_url, fetcher, settings)
        if shopify_items:
            total = len(shopify_items)
            slots = compute_target_ranks(
                total,
                sample_size=settings.sample_size,
                best_seller_pct=int(round(settings.best_seller_ratio * 100)),
                best_seller_count=settings.best_seller_count,
                long_tail_count=settings.long_tail_count,
            )
            sampled = [
                SampledProductMeta(
                    sample_index=slot.sample_index,
                    rank=slot.rank,
                    segment=slot.segment,
                    url=shopify_items[slot.rank - 1].url,
                    listing_page=shopify_items[slot.rank - 1].listing_page,
                    position_on_page=shopify_items[slot.rank - 1].position_on_page,
                    listing_title=shopify_items[slot.rank - 1].title,
                    listing_price=shopify_items[slot.rank - 1].price,
                    total_catalog_products=total,
                    discovery_strategy="shopify_json",
                )
                for slot in slots
            ]
            return CrawlOutput(
                sampled_products=sampled,
                listing_filters=filters,
                rejected_urls=rejected,
                total_products_detected=total,
                pages_fetched=1,
                traversal_mode="shopify_json",
            )

    page_size = len(p1_items)
    total_pages = _extract_total_pages(p1_soup)
    if total_detected is not None and total_pages is not None and total_pages > 1:
        page_size = max(page_size, math.ceil(total_detected / total_pages))
    page_param = _detect_page_param(p1_soup, sorted_url)

    # Page-Jump Mode for large catalogs with predictable page query param.
    if (
        total_detected is not None
        and total_detected >= settings.page_jump_threshold
        and page_size > 0
        and page_param is not None
    ):
        slots = compute_target_ranks(
            total_detected,
            sample_size=settings.sample_size,
            best_seller_pct=int(round(settings.best_seller_ratio * 100)),
            best_seller_count=settings.best_seller_count,
            long_tail_count=settings.long_tail_count,
        )
        page_cache: dict[int, list[OrganicListingItem]] = {1: p1_items}
        pages_fetched = 1
        sampled: list[SampledProductMeta] = []
        used_urls: set[str] = set()

        _emit(
            f"Using page_jump sampling across {total_detected} products "
            f"(page_size={page_size}, total_pages={total_pages or '?'})"
        )
        for slot in slots:
            target_page = (slot.rank - 1) // page_size + 1
            if total_pages is not None:
                target_page = min(target_page, total_pages)
            idx_on_page = (slot.rank - 1) % page_size
            if target_page not in page_cache:
                page_url = _with_page_param(sorted_url, page_param, target_page)
                _emit(f"Fetching listing page {target_page} for target rank #{slot.rank}")
                resp = fetcher.fetch_page(page_url)
                pages_fetched += 1
                if resp.ok:
                    items, _ = _extract_page_items(
                        resp.text, page_url, target_page, classifier, settings, rejected
                    )
                    page_cache[target_page] = items
                else:
                    page_cache[target_page] = []

            page_items = page_cache[target_page]
            if not page_items:
                continue
            chosen = page_items[min(idx_on_page, len(page_items) - 1)]
            if chosen.url in used_urls:
                for alt in page_items:
                    if alt.url not in used_urls:
                        chosen = alt
                        break
            if chosen.url in used_urls:
                continue
            used_urls.add(chosen.url)
            sampled.append(
                SampledProductMeta(
                    sample_index=slot.sample_index,
                    rank=slot.rank,
                    segment=slot.segment,
                    url=chosen.url,
                    listing_page=chosen.listing_page,
                    position_on_page=chosen.position_on_page,
                    listing_title=chosen.title,
                    listing_price=chosen.price,
                    listing_review_count=chosen.review_count,
                    total_catalog_products=total_detected,
                    discovery_strategy="page_jump",
                )
            )

        if sampled:
            return CrawlOutput(
                sampled_products=sampled,
                listing_filters=filters,
                rejected_urls=rejected,
                total_products_detected=total_detected,
                pages_fetched=pages_fetched,
                traversal_mode="page_jump",
            )

    # Full-Scan Mode: follow pagination sequentially up to max_pages.
    all_items: list[OrganicListingItem] = list(p1_items)
    seen_urls: set[str] = {it.url for it in p1_items}
    visited_page_urls: set[str] = {sorted_url}
    current_url = sorted_url
    current_soup = p1_soup
    pages_fetched = 1

    for page_num in range(2, settings.max_pages + 1):
        next_url = _find_next_page_url(current_soup, current_url)
        if not next_url and page_param:
            next_url = _with_page_param(sorted_url, page_param, page_num)
        if not next_url or next_url in visited_page_urls:
            break
        visited_page_urls.add(next_url)
        resp = fetcher.fetch_page(next_url)
        if not resp.ok:
            break
        pages_fetched += 1
        page_items, current_soup = _extract_page_items(
            resp.text, next_url, page_num, classifier, settings, rejected
        )
        added = 0
        for item in page_items:
            if item.url not in seen_urls:
                seen_urls.add(item.url)
                all_items.append(item)
                added += 1
        current_url = next_url
        if added == 0:
            break

    n_total = len(all_items)
    slots = compute_target_ranks(
        n_total,
        sample_size=settings.sample_size,
        best_seller_pct=int(round(settings.best_seller_ratio * 100)),
        best_seller_count=settings.best_seller_count,
        long_tail_count=settings.long_tail_count,
    )
    sampled = [
        SampledProductMeta(
            sample_index=slot.sample_index,
            rank=slot.rank,
            segment=slot.segment,
            url=all_items[slot.rank - 1].url,
            listing_page=all_items[slot.rank - 1].listing_page,
            position_on_page=all_items[slot.rank - 1].position_on_page,
            listing_title=all_items[slot.rank - 1].title,
            listing_price=all_items[slot.rank - 1].price,
            listing_review_count=all_items[slot.rank - 1].review_count,
            total_catalog_products=n_total,
            discovery_strategy="full_scan",
        )
        for slot in slots
        if 1 <= slot.rank <= n_total
    ]
    return CrawlOutput(
        sampled_products=sampled,
        listing_filters=filters,
        rejected_urls=rejected,
        total_products_detected=total_detected or n_total,
        pages_fetched=pages_fetched,
        traversal_mode="full_scan",
    )
