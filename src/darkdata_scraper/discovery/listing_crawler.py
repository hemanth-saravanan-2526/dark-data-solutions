"""Sorted listing crawler: organic PDP ordering, Page-1 filters, and Page-Jump sampling."""

from __future__ import annotations

import json
import math
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup, Tag

from darkdata_scraper.config import DiscoverySettings
from darkdata_scraper.discovery.page_fetcher import ListingPageFetcher, MockFixtureFetcher
from darkdata_scraper.discovery.pdp_classifier import PdpClassifier, extract_product_id
from darkdata_scraper.discovery.sampler import compute_target_ranks
from darkdata_scraper.models import (
    CatalogListItem,
    ListingFilterFacet,
    RejectedUrl,
    SampledProductMeta,
)

_COUNT_PATTERNS = [
    re.compile(r"\bof\s+([\d,]+)\s+(?:items?|products?|results?|styles?)\b", re.I),
    re.compile(r"\b([\d,]+)\s+(?:items?|products?|styles?|results?)\b", re.I),
]
_EXTENDED_COUNT_PATTERNS = [
    re.compile(
        r"\bof\s+([\d][,\.\s\d]{0,12})\s+(?:items?|products?|results?|styles?|articles?|pieces?|offers?|artikel|produkte|produits|artículos|articoli)\b",
        re.I,
    ),
    re.compile(
        r"\b([\d][,\.\s\d]{0,12})\s+(?:items?|products?|styles?|results?|articles?|pieces?|offers?|artikel|produkte|produits|artículos|articoli)\b",
        re.I,
    ),
]
_STANDALONE_COUNT_RE = re.compile(r"^\(?\s*([\d][,\.\s\d]{0,10})\s*\)?$")
_PRICE_OR_PCT_DISQUALIFIER_RE = re.compile(r"[$€£₹%°]")
_HIDDEN_PAGE_PARAMS = ("page", "p")
_VISIBLE_PAGE_SIZE_PATTERNS = [
    re.compile(r"\bviewed\s+(\d+)\s+of\s+[\d,]+\b", re.I),
    re.compile(r"\bshowing\s+(?:\d+\s*[-–]\s*)?(\d+)\s+of\s+[\d,]+\b", re.I),
]
_PAGE_OF_PATTERNS = [
    re.compile(r"\bpage\s+\d+\s+of\s+([\d,]+)\b", re.I),
    re.compile(r"\b\d+\s*/\s*([\d,]+)\b"),
]
UrlSignature = tuple[tuple[str, str | None], ...]
_SEGMENT_DIGITS_RE = re.compile(r"^\d+$")
_SEGMENT_HTML_RE = re.compile(r"\.html?$", re.I)
_IGNORED_FILTER_LABELS = frozenset(
    {
        "filter",
        "filters",
        "all filters",
        "show filters",
        "more filters",
        "show all filters",
        "sort",
        "sort by",
        "order by",
        "clear",
        "clear all",
        "reset",
        "apply",
        "close",
        "done",
        "view all",
    }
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
    product_id: str = ""
    brand: str | None = None
    sponsored: bool = False


@dataclass
class CrawlOutput:
    """Combined output of listing crawl + sampling."""

    sampled_products: list[SampledProductMeta]
    listing_filters: list[ListingFilterFacet]
    rejected_urls: list[RejectedUrl]
    total_products_detected: int
    pages_fetched: int
    traversal_mode: str
    raw_items_count: int = 0
    duplicates_removed: int = 0
    full_catalog_items: list[CatalogListItem] = field(default_factory=list)
    sponsored_items: list[CatalogListItem] = field(default_factory=list)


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


def _extract_card_details(anchor: Tag) -> tuple[str | None, str | None, int | None, str | None, Tag]:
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
    brand_hint: str | None = None
    brand_el = container.select_one(
        "[itemprop='brand'], [data-testid*='brand' i], [class*='brand' i]"
    )
    if brand_el is not None:
        bt = re.sub(r"\s+", " ", brand_el.get_text(" ", strip=True)).strip()
        if bt and len(bt) <= 50:
            brand_hint = bt
    return title, price, review_count, brand_hint, container


def _extract_embedded_json_facets(
    soup: BeautifulSoup,
    seen_names: set[str],
    *,
    max_facets: int = 25,
) -> list[ListingFilterFacet]:
    """Generic fallback extracting structured facets/refinements arrays from inline PLP JSON state."""
    results: list[ListingFilterFacet] = []
    decoder = json.JSONDecoder()

    def _walk_for_facets(node: Any, depth: int = 0) -> None:
        if depth > 6 or len(results) >= max_facets:
            return
        if isinstance(node, dict):
            for key, val in node.items():
                low_k = str(key).lower()
                if low_k in {"facets", "refinements", "filtergroups", "filters"} and isinstance(val, list):
                    for f_obj in val:
                        if not isinstance(f_obj, dict) or len(results) >= max_facets:
                            continue
                        raw_name = (
                            f_obj.get("name")
                            or f_obj.get("label")
                            or f_obj.get("displayName")
                            or f_obj.get("title")
                            or ""
                        )
                        name = re.sub(r"\s+", " ", str(raw_name)).strip()
                        if (
                            not name
                            or len(name) > 50
                            or name.lower() in _IGNORED_FILTER_LABELS
                            or name.lower() in {"price", "price range"}
                            or name.lower() in seen_names
                        ):
                            continue
                        raw_vals = (
                            f_obj.get("facetValues")
                            or f_obj.get("values")
                            or f_obj.get("options")
                            or f_obj.get("items")
                            or []
                        )
                        options: list[str] = []
                        if isinstance(raw_vals, list):
                            for ov in raw_vals[:60]:
                                if isinstance(ov, dict):
                                    o_label = ov.get("name") or ov.get("label") or ov.get("displayName") or ov.get("value") or ""
                                elif isinstance(ov, str):
                                    o_label = ov
                                else:
                                    o_label = ""
                                clean_opt = re.sub(r"\s*\(\d+\)\s*$", "", re.sub(r"\s+", " ", str(o_label)).strip())
                                if clean_opt and clean_opt.lower() != name.lower() and clean_opt not in options:
                                    options.append(clean_opt)
                        if options or low_k in {"facets", "refinements"}:
                            seen_names.add(name.lower())
                            results.append(ListingFilterFacet(name=name, options=options[:50]))
                else:
                    _walk_for_facets(val, depth + 1)
        elif isinstance(node, list):
            for item in node[:40]:
                _walk_for_facets(item, depth + 1)

    for sc in soup.find_all("script"):
        raw = (sc.string or sc.get_text() or "").strip()
        if not raw or len(raw) < 30 or len(raw) > 2_000_000:
            continue
        low = raw.lower()
        if '"facets"' not in low and '"refinements"' not in low and '"facetvalues"' not in low:
            continue
        parsed_any = False
        if raw.startswith("{") or raw.startswith("["):
            try:
                _walk_for_facets(json.loads(raw))
                parsed_any = True
            except Exception:
                pass
        if not parsed_any:
            for m in re.finditer(r'"(?:facets|refinements)"\s*:\s*\[', raw):
                try:
                    arr_val, _ = decoder.raw_decode(raw, m.end() - 1)
                    _walk_for_facets({"facets": arr_val})
                except Exception:
                    continue
        if len(results) >= max_facets:
            break
    return results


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

    # Additive capture for React filterDropdown pill/trigger controls (e.g. About You FilterBar)
    for chip in soup.select("[data-testid*='filterDropdown' i]"):
        label_el = chip.find(["button", "label", "span", "summary"]) or chip
        raw_label = label_el.get_text(" ", strip=True) or chip.get_text(" ", strip=True)
        name = re.sub(r"^filter\s+by\s+", "", re.sub(r"\s+", " ", raw_label).strip(), flags=re.I)
        if not name or len(name) > 50 or name.lower() in _IGNORED_FILTER_LABELS:
            continue
        if name.lower() not in seen_names:
            seen_names.add(name.lower())
            facets.append(ListingFilterFacet(name=name, options=[]))

    # Additive capture for modern React / SPA refinement accordions & filter bar buttons (e.g. ASOS, M&S, SFCC)
    for btn in soup.select(
        "[data-auto-id*='refinement' i] button, [data-auto-id*='filter' i] button, "
        "[data-testid*='facet' i] button, [class*='refinement' i] button, "
        "ul[data-auto-id='mediumRefinements'] li button"
    ):
        raw_label = btn.get_text(" ", strip=True) or (btn.get("aria-label") or "")
        raw_label = re.sub(r"\s*\(\d+\)\s*$", "", raw_label)
        name = re.sub(r"^filter\s+by\s+", "", re.sub(r"\s+", " ", raw_label).strip(), flags=re.I)
        if not name or len(name) > 50 or name.lower() in _IGNORED_FILTER_LABELS:
            continue
        if name.lower() not in seen_names:
            seen_names.add(name.lower())
            facets.append(ListingFilterFacet(name=name, options=[]))

    # Fallback: inspect inline JSON facets/refinements when DOM filter controls are collapsed/unrendered
    if len(facets) < 4:
        facets.extend(_extract_embedded_json_facets(soup, seen_names))

    return facets


def _extract_visible_page_size(soup: BeautifulSoup) -> int | None:
    """Detect visible per-page product count from banners like 'You've viewed 72 of 2,290 products'."""
    for el in soup.select("[data-testid*='count' i], [class*='count' i], [class*='progress' i], p, span"):
        txt = el.get_text(" ", strip=True)
        if len(txt) > 140:
            continue
        for pat in _VISIBLE_PAGE_SIZE_PATTERNS:
            m = pat.search(txt)
            if m:
                val = int(m.group(1))
                if 1 <= val <= 500:
                    return val
    return None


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


def _parse_formatted_int(raw: str) -> int | None:
    """Parse integer counts formatted with comma, dot, or whitespace thousand separators."""
    cleaned = re.sub(r"\s+", "", raw or "").strip()
    if not cleaned:
        return None
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+", cleaned):
        return int(cleaned.replace(",", ""))
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", cleaned):
        return int(cleaned.replace(".", ""))
    if re.fullmatch(r"\d{1,7}", cleaned):
        return int(cleaned)
    return None


def _iter_json_ld_blocks(payload: Any) -> list[dict[str, Any]]:
    """Flatten JSON-LD objects including @graph containers and mainEntity references."""
    out: list[dict[str, Any]] = []
    queue: list[Any] = payload if isinstance(payload, list) else [payload]
    while queue:
        node = queue.pop(0)
        if isinstance(node, list):
            queue.extend(node)
        elif isinstance(node, dict):
            out.append(node)
            if isinstance(node.get("@graph"), list):
                queue.extend(node["@graph"])
            if isinstance(node.get("mainEntity"), (dict, list)):
                queue.append(node["mainEntity"])
    return out


def _extract_total_count(soup: BeautifulSoup, min_count: int = 1) -> int | None:
    # 1. Check JSON-LD ItemList numberOfItems (including @graph / CollectionPage).
    for script in soup.find_all("script", type=re.compile(r"ld\+json", re.I)):
        try:
            payload = json.loads(script.string or "")
        except json.JSONDecodeError:
            continue
        for block in _iter_json_ld_blocks(payload):
            if block.get("@type") == "ItemList":
                num = block.get("numberOfItems")
                if isinstance(num, int) and num > 0:
                    return num

    # 2. Search visible product count banners using existing high-signal patterns first.
    count_candidates = soup.select("[data-testid*='count' i], [class*='count' i], [class*='total' i], h1, p, span")
    for el in count_candidates:
        txt = el.get_text(" ", strip=True)
        if len(txt) > 120:
            continue
        for pat in _COUNT_PATTERNS:
            m = pat.search(txt)
            if m:
                val = int(m.group(1).replace(",", ""))
                if val > 0:
                    return val

    # 3. Fallback: multilingual nouns & European dot/space thousand separators.
    floor_val = max(min_count, 2)
    for el in count_candidates:
        txt = el.get_text(" ", strip=True)
        if len(txt) > 120:
            continue
        for pat in _EXTENDED_COUNT_PATTERNS:
            m = pat.search(txt)
            if m:
                val = _parse_formatted_int(m.group(1))
                if val is not None and val >= floor_val:
                    return val

    # 4. Fallback: explicit count badges (e.g. data-testid="numberBadge") & H1-adjacent counters.
    badge_nodes = soup.select(
        "[data-testid*='numberBadge' i], [data-testid*='productCount' i], "
        "[data-testid*='resultCount' i], [data-testid*='totalCount' i], [data-testid*='itemCount' i]"
    )
    for node in badge_nodes:
        txt = re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()
        if _PRICE_OR_PCT_DISQUALIFIER_RE.search(txt):
            continue
        m = _STANDALONE_COUNT_RE.match(txt)
        if m:
            val = _parse_formatted_int(m.group(1))
            if val is not None and val >= floor_val:
                return val

    for h1 in soup.find_all("h1"):
        heading_adjacent: list[Tag] = list(h1.find_all(["span", "small", "em"]))
        if h1.parent is not None:
            heading_adjacent.extend(h1.parent.find_all(["span", "div", "small"], recursive=False))
        for sib in heading_adjacent:
            if sib is h1:
                continue
            txt = re.sub(r"\s+", " ", sib.get_text(" ", strip=True)).strip()
            if not txt or len(txt) > 20 or _PRICE_OR_PCT_DISQUALIFIER_RE.search(txt):
                continue
            m = _STANDALONE_COUNT_RE.match(txt)
            if m:
                val = _parse_formatted_int(m.group(1))
                if val is not None and val >= floor_val and not (1900 <= val <= 2099 and "," not in txt and "." not in txt):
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


def _infer_pdp_url_patterns(seed_urls: list[str]) -> list[UrlSignature]:
    """Infer structural URL path templates from confirmed PDP seeds on the page."""
    by_len: dict[int, list[list[str]]] = {}
    for url in seed_urls:
        segs = [s for s in urlparse(url).path.strip("/").split("/") if s]
        if len(segs) >= 2:
            by_len.setdefault(len(segs), []).append(segs)

    patterns: list[UrlSignature] = []
    for seg_len, rows in sorted(by_len.items()):
        if len(rows) < 3:
            continue
        sig: list[tuple[str, str | None]] = []
        for idx in range(seg_len):
            col = [r[idx] for r in rows]
            n = len(col)
            top_val, top_cnt = Counter(s.lower() for s in col).most_common(1)[0]
            if top_cnt / n >= 0.80:
                sig.append(("lit", top_val))
            elif sum(bool(_SEGMENT_DIGITS_RE.match(s)) for s in col) / n >= 0.80:
                sig.append(("num", None))
            elif sum(bool(_SEGMENT_HTML_RE.search(s)) for s in col) / n >= 0.80:
                sig.append(("html", None))
            elif sum(len(s) >= 2 and "." not in s for s in col) / n >= 0.80:
                sig.append(("slug", None))
            else:
                sig.append(("any", None))
        if any(kind in {"lit", "num", "html"} for kind, _ in sig):
            patterns.append(tuple(sig))
    return patterns


def _matches_inferred_pattern(url: str, patterns: list[UrlSignature]) -> bool:
    if not patterns:
        return False
    segs = [s for s in urlparse(url).path.strip("/").split("/") if s]
    for sig in patterns:
        if len(segs) != len(sig):
            continue
        matched = True
        for seg, (kind, literal) in zip(segs, sig):
            if kind == "lit":
                if seg.lower() != (literal or ""):
                    matched = False
                    break
            elif kind == "num":
                if not _SEGMENT_DIGITS_RE.match(seg):
                    matched = False
                    break
            elif kind == "html":
                if not _SEGMENT_HTML_RE.search(seg):
                    matched = False
                    break
            elif kind == "slug":
                if len(seg) < 2 or "." in seg:
                    matched = False
                    break
            elif not seg:
                matched = False
                break
        if matched:
            return True
    return False


def _extract_page_items(
    html: str,
    page_url: str,
    page_num: int,
    classifier: PdpClassifier,
    settings: DiscoverySettings,
    rejected_out: list[RejectedUrl],
    inferred_patterns: list[UrlSignature] | None = None,
    sponsored_out: list[OrganicListingItem] | None = None,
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

    def _scan_scope(scope_node: Tag | BeautifulSoup) -> tuple[list[OrganicListingItem], list[RejectedUrl], list[OrganicListingItem]]:
        accepted_with_idx: list[tuple[int, OrganicListingItem]] = []
        rejected_local: list[RejectedUrl] = []
        sponsored_local: list[OrganicListingItem] = []
        low_conf_candidates: list[tuple[int, Tag, str, str, int]] = []
        seen_local: set[str] = set()
        seen_sponsored: set[str] = set()
        for dom_idx, anchor in enumerate(scope_node.find_all("a", href=True)):
            if anchor.find_parent(["nav", "header", "footer"]):
                continue
            card = _find_card_container(anchor)
            if card is not anchor and _is_sponsored_container(card, settings.ad_indicators):
                sp_norm = classifier.normalize_url(anchor["href"])
                rejected_local.append(
                    RejectedUrl(url=anchor["href"], reason="sponsored_or_ad_tile", source_page=page_url)
                )
                if sp_norm and sp_norm not in seen_sponsored:
                    seen_sponsored.add(sp_norm)
                    title, price, review_count, brand_hint, _ = _extract_card_details(anchor)
                    sponsored_local.append(
                        OrganicListingItem(
                            url=sp_norm,
                            listing_page=page_num,
                            position_on_page=0,
                            title=title,
                            price=price,
                            review_count=review_count,
                            product_id=extract_product_id(sp_norm, card),
                            brand=brand_hint,
                            sponsored=True,
                        )
                    )
                continue

            raw_href = anchor["href"]
            is_pdp, norm_url, reason = classifier.classify(
                raw_href,
                anchor_tag=anchor,
                from_json_ld=(raw_href in json_ld_urls),
            )
            if not is_pdp or norm_url is None:
                rej_pos = len(rejected_local)
                rejected_local.append(RejectedUrl(url=raw_href, reason=reason, source_page=page_url))
                if reason.startswith("low_pdp_confidence:") and norm_url is not None:
                    low_conf_candidates.append((dom_idx, anchor, raw_href, norm_url, rej_pos))
                continue
            if norm_url in seen_local:
                continue

            seen_local.add(norm_url)
            title, price, review_count, brand_hint, card_el = _extract_card_details(anchor)
            accepted_with_idx.append(
                (
                    dom_idx,
                    OrganicListingItem(
                        url=norm_url,
                        listing_page=page_num,
                        position_on_page=0,
                        title=title,
                        price=price,
                        review_count=review_count,
                        product_id=extract_product_id(norm_url, card_el),
                        brand=brand_hint,
                    ),
                )
            )

        # Learn repeating PDP URL signatures from high-confidence seeds and rescue lazy-loaded cards.
        learned = _infer_pdp_url_patterns([it.url for _, it in accepted_with_idx])
        active_patterns: list[UrlSignature] = list(inferred_patterns or [])
        for sig in learned:
            if sig not in active_patterns:
                active_patterns.append(sig)
                if inferred_patterns is not None:
                    inferred_patterns.append(sig)

        if active_patterns and low_conf_candidates:
            rescued_rej_indices: set[int] = set()
            for dom_idx, anchor, _, norm_url, rej_pos in low_conf_candidates:
                if norm_url in seen_local:
                    rescued_rej_indices.add(rej_pos)
                    continue
                if _matches_inferred_pattern(norm_url, active_patterns):
                    seen_local.add(norm_url)
                    rescued_rej_indices.add(rej_pos)
                    title, price, review_count, brand_hint, card_el = _extract_card_details(anchor)
                    accepted_with_idx.append(
                        (
                            dom_idx,
                            OrganicListingItem(
                                url=norm_url,
                                listing_page=page_num,
                                position_on_page=0,
                                title=title,
                                price=price,
                                review_count=review_count,
                                product_id=extract_product_id(norm_url, card_el),
                                brand=brand_hint,
                            ),
                        )
                    )
            if rescued_rej_indices:
                rejected_local = [
                    r for idx, r in enumerate(rejected_local) if idx not in rescued_rej_indices
                ]

        accepted_with_idx.sort(key=lambda pair: pair[0])
        ordered_items: list[OrganicListingItem] = []
        for pos, (_, item) in enumerate(accepted_with_idx, start=1):
            item.position_on_page = pos
            ordered_items.append(item)
        return ordered_items, rejected_local, sponsored_local

    # Prefer anchors inside main listing/grid containers, falling back to full document
    # when <main> holds only editorial/promo banners and the product grid sits outside it.
    primary_scope = soup.select_one("main, #main, #MainContent, [role='main']")
    items: list[OrganicListingItem] = []
    rejected_local: list[RejectedUrl] = []
    sponsored_local: list[OrganicListingItem] = []
    if primary_scope is not None:
        items, rejected_local, sponsored_local = _scan_scope(primary_scope)
    if not items:
        items, rejected_local, sponsored_local = _scan_scope(soup)
    rejected_out.extend(rejected_local)
    if sponsored_out is not None and sponsored_local:
        sponsored_out.extend(sponsored_local)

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
                    OrganicListingItem(
                        url=norm_url,
                        listing_page=page_num,
                        position_on_page=pos,
                        product_id=extract_product_id(norm_url),
                    )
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
                    product_id=str(prod.get("id") or handle),
                    brand=prod.get("vendor"),
                )
            )
        if len(products) < 250:
            break
    return items or None


def _dedup_and_number_catalog(
    raw_items: list[OrganicListingItem],
    raw_sponsored: list[OrganicListingItem],
) -> tuple[list[CatalogListItem], list[CatalogListItem], int]:
    """
    Rule 3: Remove repeats by product ID keeping first position, then number ranks 1..N.
    """
    seen_ids: set[str] = set()
    catalog_items: list[CatalogListItem] = []
    dupes = 0
    for item in raw_items:
        pid = (item.product_id or extract_product_id(item.url)).strip()
        pid_key = pid.lower()
        if pid_key in seen_ids:
            dupes += 1
            continue
        seen_ids.add(pid_key)
        catalog_items.append(
            CatalogListItem(
                rank=len(catalog_items) + 1,
                product_id=pid,
                url=item.url,
                listing_page=item.listing_page,
                position_on_page=item.position_on_page,
                title=item.title,
                brand_raw=item.brand,
                price=item.price,
                review_count=item.review_count,
                sponsored=False,
            )
        )

    sponsored_catalog: list[CatalogListItem] = []
    seen_sp: set[str] = set()
    for sp in raw_sponsored:
        pid = (sp.product_id or extract_product_id(sp.url)).strip()
        if pid.lower() in seen_sp:
            continue
        seen_sp.add(pid.lower())
        sponsored_catalog.append(
            CatalogListItem(
                rank=0,
                product_id=pid,
                url=sp.url,
                listing_page=sp.listing_page,
                position_on_page=sp.position_on_page,
                title=sp.title,
                brand_raw=sp.brand,
                price=sp.price,
                review_count=sp.review_count,
                sponsored=True,
            )
        )
    return catalog_items, sponsored_catalog, dupes


def crawl_and_sample_listing(
    sorted_url: str,
    page1_html: str,
    fetcher: ListingPageFetcher,
    settings: DiscoverySettings,
    on_event: Callable[[str], None] | None = None,
    infinite_scroll_fn: Callable[..., tuple[list[OrganicListingItem], int]] | None = None,
) -> CrawlOutput:
    """
    Crawl organic PDP links in listing order, capture Page-1 filters, and apply 25-PDP sampling.
    """
    def _emit(msg: str) -> None:
        if on_event is not None:
            on_event(msg)

    classifier = PdpClassifier(sorted_url, settings)
    rejected: list[RejectedUrl] = []
    sponsored_raw: list[OrganicListingItem] = []
    inferred_patterns: list[UrlSignature] = []

    p1_items, p1_soup = _extract_page_items(
        page1_html,
        sorted_url,
        1,
        classifier,
        settings,
        rejected,
        inferred_patterns=inferred_patterns,
        sponsored_out=sponsored_raw,
    )
    filters = extract_listing_filters(p1_soup)
    total_detected = _extract_total_count(p1_soup, min_count=max(2, len(p1_items)))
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
            full_catalog, _, dupes = _dedup_and_number_catalog(shopify_items, [])
            return CrawlOutput(
                sampled_products=sampled,
                listing_filters=filters,
                rejected_urls=rejected,
                total_products_detected=len(full_catalog),
                pages_fetched=1,
                traversal_mode="shopify_json",
                raw_items_count=len(shopify_items),
                duplicates_removed=dupes,
                full_catalog_items=full_catalog,
            )

    page_size = len(p1_items)
    visible_ps = _extract_visible_page_size(p1_soup)
    if visible_ps is not None:
        page_size = max(page_size, visible_ps)
    total_pages = _extract_total_pages(p1_soup)
    if total_detected is not None and total_pages is not None and total_pages > 1:
        page_size = max(page_size, math.ceil(total_detected / total_pages))
    page_param = _detect_page_param(p1_soup, sorted_url)

    # Page-Jump Mode only when explicitly enabled (full_list_capture=False).
    if (
        not settings.full_list_capture
        and total_detected is not None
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
        p1_url_set = {it.url for it in p1_items}
        effective_max_page = total_pages
        pages_fetched = 1
        sampled: list[SampledProductMeta] = []
        used_urls: set[str] = set()
        missed_slots: list[Any] = []

        def _make_meta(slot_obj: Any, chosen_item: OrganicListingItem) -> SampledProductMeta:
            return SampledProductMeta(
                sample_index=slot_obj.sample_index,
                rank=slot_obj.rank,
                segment=slot_obj.segment,
                url=chosen_item.url,
                listing_page=chosen_item.listing_page,
                position_on_page=chosen_item.position_on_page,
                listing_title=chosen_item.title,
                listing_price=chosen_item.price,
                listing_review_count=chosen_item.review_count,
                total_catalog_products=total_detected,
                discovery_strategy="page_jump",
            )

        def _fetch_jump_page(p_num: int, log_label: str) -> list[OrganicListingItem]:
            nonlocal pages_fetched, effective_max_page
            if p_num in page_cache:
                return page_cache[p_num]
            if effective_max_page is not None and p_num > effective_max_page:
                page_cache[p_num] = []
                return []
            page_url = _with_page_param(sorted_url, page_param, p_num)
            _emit(log_label)
            resp = fetcher.fetch_page(page_url)
            pages_fetched += 1
            if not resp.ok:
                page_cache[p_num] = []
                return []
            items, _ = _extract_page_items(
                resp.text,
                page_url,
                p_num,
                classifier,
                settings,
                rejected,
                inferred_patterns=inferred_patterns,
            )
            # Detect out-of-range pages that wrap/loop back onto Page 1 items
            if p_num > 1:
                if not items:
                    effective_max_page = min(effective_max_page, p_num - 1) if effective_max_page else (p_num - 1)
                elif p1_url_set:
                    overlap_ratio = len({it.url for it in items} & p1_url_set) / len(items)
                    if overlap_ratio >= 0.80:
                        items = []
                        effective_max_page = min(effective_max_page, p_num - 1) if effective_max_page else (p_num - 1)
            page_cache[p_num] = items
            return items

        _emit(
            f"Using page_jump sampling across {total_detected} products "
            f"(page_size={page_size}, total_pages={total_pages or '?'})"
        )
        for slot in slots:
            target_page = (slot.rank - 1) // page_size + 1
            if effective_max_page is not None:
                target_page = min(target_page, effective_max_page)
            idx_on_page = (slot.rank - 1) % page_size
            page_items = _fetch_jump_page(
                target_page,
                f"Fetching listing page {target_page} for target rank #{slot.rank}",
            )
            if not page_items:
                missed_slots.append(slot)
                continue
            chosen = page_items[min(idx_on_page, len(page_items) - 1)]
            if chosen.url in used_urls:
                for alt in page_items:
                    if alt.url not in used_urls:
                        chosen = alt
                        break
            if chosen.url in used_urls:
                missed_slots.append(slot)
                continue
            used_urls.add(chosen.url)
            sampled.append(_make_meta(slot, chosen))

        # Backfill any missed slots from cached pages or adjacent valid pages so sample_size is met.
        target_sample_total = min(settings.sample_size, total_detected)
        if missed_slots and len(sampled) < target_sample_total:
            still_missed: list[Any] = []
            for slot in missed_slots:
                if len(sampled) >= target_sample_total:
                    break
                desired_page = (slot.rank - 1) // page_size + 1
                chosen_alt: OrganicListingItem | None = None
                for cand_page in sorted(page_cache.keys(), key=lambda p: (abs(p - desired_page), p)):
                    for item in page_cache[cand_page]:
                        if item.url not in used_urls:
                            chosen_alt = item
                            break
                    if chosen_alt is not None:
                        break
                if chosen_alt is not None:
                    used_urls.add(chosen_alt.url)
                    sampled.append(_make_meta(slot, chosen_alt))
                else:
                    still_missed.append(slot)

            max_scan = min(settings.max_pages, effective_max_page or settings.max_pages)
            next_seq_page = 2
            while still_missed and len(sampled) < target_sample_total and next_seq_page <= max_scan:
                if next_seq_page in page_cache:
                    seq_items = page_cache[next_seq_page]
                else:
                    seq_items = _fetch_jump_page(
                        next_seq_page,
                        f"Backfilling missed sample slot from listing page {next_seq_page}",
                    )
                for item in seq_items:
                    if not still_missed or len(sampled) >= target_sample_total:
                        break
                    if item.url in used_urls:
                        continue
                    slot = still_missed.pop(0)
                    used_urls.add(item.url)
                    sampled.append(_make_meta(slot, item))
                max_scan = min(settings.max_pages, effective_max_page or settings.max_pages)
                next_seq_page += 1

        if sampled:
            sampled.sort(key=lambda s: s.sample_index)
            return CrawlOutput(
                sampled_products=sampled,
                listing_filters=filters,
                rejected_urls=rejected,
                total_products_detected=total_detected,
                pages_fetched=pages_fetched,
                traversal_mode="page_jump",
            )

    # Rule 2: Page through the full sorted category once and collect every item.
    raw_items: list[OrganicListingItem] = list(p1_items)
    p1_url_set = {it.url for it in p1_items}
    seen_pids: set[str] = {(it.product_id or extract_product_id(it.url)).lower() for it in p1_items}
    visited_page_urls: set[str] = {sorted_url}
    current_url = sorted_url
    current_soup = p1_soup
    pages_fetched = 1
    consecutive_failures = 0
    max_pages_limit = min(settings.max_pages, total_pages) if total_pages else settings.max_pages
    start_page_num = 2
    used_infinite_scroll = False

    def _fetch_page_with_retry(page_url: str, page_idx: int):
        retries = max(0, int(settings.page_fetch_retries))
        backoff = max(0.0, float(settings.page_retry_backoff_seconds))
        last_resp = None
        for attempt in range(retries + 1):
            last_resp = fetcher.fetch_page(page_url)
            if last_resp.ok:
                return last_resp
            if last_resp.status_code in {404, 410}:
                return last_resp
            if attempt < retries:
                delay = backoff * (attempt + 1)
                _emit(
                    f"Transient failure on listing page {page_idx} ({last_resp.error or last_resp.status_code}); "
                    f"retrying ({attempt + 1}/{retries})..."
                )
                if delay > 0:
                    time.sleep(delay)
        return last_resp

    # Strictly fallback-only: when Page 1 has no explicit Next link or ?page= param,
    # probe hidden URL pagination (?page=2 / ?p=2) before falling back to infinite scroll.
    has_explicit_next = _find_next_page_url(p1_soup, sorted_url) is not None
    should_probe_hidden_pagination = (
        not has_explicit_next
        and page_param is None
        and bool(p1_items)
        and (total_detected is None or total_detected > len(p1_items))
    )
    if should_probe_hidden_pagination:
        sorted_path = urlparse(sorted_url).path
        for candidate_param in _HIDDEN_PAGE_PARAMS:
            probe_url = _with_page_param(sorted_url, candidate_param, 2)
            if probe_url in visited_page_urls:
                continue
            visited_page_urls.add(probe_url)
            probe_resp = fetcher.fetch_page(probe_url)
            if not probe_resp.ok:
                continue
            final_parsed = urlparse(probe_resp.final_url)
            final_qs = parse_qs(final_parsed.query)
            if final_parsed.path == sorted_path and candidate_param not in final_qs:
                continue
            probe_items, probe_soup = _extract_page_items(
                probe_resp.text,
                probe_url,
                2,
                classifier,
                settings,
                rejected,
                inferred_patterns=inferred_patterns,
                sponsored_out=sponsored_raw,
            )
            if not probe_items:
                continue
            overlap_ratio = (
                len({it.url for it in probe_items} & p1_url_set) / len(probe_items)
                if p1_url_set
                else 0.0
            )
            if overlap_ratio >= 0.80:
                continue

            page_param = candidate_param
            pages_fetched += 1
            current_url = probe_url
            current_soup = probe_soup
            for item in probe_items:
                pid_low = (item.product_id or extract_product_id(item.url)).lower()
                if pid_low not in seen_pids:
                    seen_pids.add(pid_low)
                raw_items.append(item)
            start_page_num = 3
            _emit(f"Detected hidden URL pagination (?{candidate_param}=2 yielded {len(probe_items)} items)")
            break

        if page_param is None and settings.infinite_scroll_enabled and (
            infinite_scroll_fn is not None or not isinstance(fetcher, MockFixtureFetcher)
        ):
            _emit("No URL pagination found (?page=2 unchanged); trying headless infinite-scroll capture...")
            scroll_fn = infinite_scroll_fn
            if scroll_fn is None:
                from darkdata_scraper.discovery.infinite_scroll import scroll_collect_listing_items

                scroll_fn = scroll_collect_listing_items
            scrolled_items, scroll_steps = scroll_fn(
                sorted_url,
                classifier,
                settings,
                inferred_patterns,
                rejected,
                sponsored_raw,
                total_expected=total_detected,
                on_event=on_event,
            )
            if scrolled_items:
                added_from_scroll = 0
                for sc_item in scrolled_items:
                    sc_pid = (sc_item.product_id or extract_product_id(sc_item.url)).lower()
                    if sc_pid not in seen_pids:
                        seen_pids.add(sc_pid)
                        raw_items.append(sc_item)
                        added_from_scroll += 1
                if added_from_scroll > 0:
                    used_infinite_scroll = True
                    pages_fetched = max(pages_fetched, scroll_steps)
                    _emit(
                        f"Infinite-scroll capture complete: {len(seen_pids)} unique products collected across {scroll_steps} scroll step(s)"
                    )

    if not used_infinite_scroll:
        for page_num in range(start_page_num, max_pages_limit + 1):
            if consecutive_failures > 0 and page_param:
                next_url = _with_page_param(sorted_url, page_param, page_num)
            else:
                next_url = _find_next_page_url(current_soup, current_url)
                if not next_url and page_param:
                    next_url = _with_page_param(sorted_url, page_param, page_num)
            if not next_url or next_url in visited_page_urls:
                break
            visited_page_urls.add(next_url)
            resp = _fetch_page_with_retry(next_url, page_num)
            if resp is None or not resp.ok:
                if resp is not None and resp.status_code in {404, 410}:
                    break
                consecutive_failures += 1
                if consecutive_failures >= max(1, settings.max_consecutive_page_failures) or not page_param:
                    _emit(
                        f"Stopping full-list crawl after {consecutive_failures} consecutive failed page(s) at page {page_num}."
                    )
                    break
                _emit(
                    f"Skipping listing page {page_num} after retries ({resp.error if resp else 'error'}); "
                    f"advancing to page {page_num + 1}..."
                )
                continue
            consecutive_failures = 0
            pages_fetched += 1
            page_items, current_soup = _extract_page_items(
                resp.text,
                next_url,
                page_num,
                classifier,
                settings,
                rejected,
                inferred_patterns=inferred_patterns,
                sponsored_out=sponsored_raw,
            )
            if not page_items:
                break
            if p1_url_set and (len({it.url for it in page_items} & p1_url_set) / len(page_items)) >= 0.80:
                break
            new_pid_added = 0
            for item in page_items:
                pid_low = (item.product_id or extract_product_id(item.url)).lower()
                if pid_low not in seen_pids:
                    seen_pids.add(pid_low)
                    new_pid_added += 1
                raw_items.append(item)
            current_url = next_url
            if page_num % 10 == 0:
                _emit(f"Full-list crawl page {page_num}: {len(seen_pids)} unique products captured so far...")
            if new_pid_added == 0:
                break

    strategy_label = (
        "infinite_scroll"
        if used_infinite_scroll
        else ("full_list" if settings.full_list_capture else "full_scan")
    )

    full_catalog, sponsored_catalog, dupes = _dedup_and_number_catalog(raw_items, sponsored_raw)
    n_total = len(full_catalog)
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
            target_rank=slot.rank,
            segment=slot.segment,
            url=full_catalog[slot.rank - 1].url,
            product_id=full_catalog[slot.rank - 1].product_id,
            listing_page=full_catalog[slot.rank - 1].listing_page,
            position_on_page=full_catalog[slot.rank - 1].position_on_page,
            listing_title=full_catalog[slot.rank - 1].title,
            listing_price=full_catalog[slot.rank - 1].price,
            listing_review_count=full_catalog[slot.rank - 1].review_count,
            total_catalog_products=n_total,
            discovery_strategy=strategy_label,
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
        traversal_mode=strategy_label,
        raw_items_count=len(raw_items),
        duplicates_removed=dupes,
        full_catalog_items=full_catalog,
        sponsored_items=sponsored_catalog,
    )
