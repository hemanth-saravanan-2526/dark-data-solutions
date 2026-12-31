"""Sorted listing crawler: organic PDP ordering, Page-1 filters, and Page-Jump sampling."""

from __future__ import annotations

import json
import math
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup, Tag

from darkdata_scraper.config import DiscoverySettings
from darkdata_scraper.discovery.page_fetcher import ListingPageFetcher, MockFixtureFetcher
from darkdata_scraper.discovery.pdp_classifier import (
    PdpClassifier,
    _extract_locale_prefix,
    _registrable_host,
    extract_product_id,
)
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
        r"\bof\s+([\d][,\.\s\d]{0,12})\s+(?:items?|products?|results?|styles?|articles?|pieces?|offers?|artikel|produkte|produits|art[ií]culos|productos|resultados|articulos|r[eé]sultats|resultats|ergebnisse|risultati|prodotti|articoli)\b",
        re.I,
    ),
    re.compile(
        r"\b([\d][,\.\s\d]{0,12})\s+(?:items?|products?|styles?|results?|articles?|pieces?|offers?|artikel|produkte|produits|art[ií]culos|productos|resultados|articulos|r[eé]sultats|resultats|ergebnisse|risultati|prodotti|articoli)\b",
        re.I,
    ),
]
_STANDALONE_COUNT_RE = re.compile(r"^\(?\s*([\d][,\.\s\d]{0,10})\s*\)?$")
_PRICE_OR_PCT_DISQUALIFIER_RE = re.compile(r"[$€£₹%°]")
_HIDDEN_PAGE_PARAMS = ("page", "p", "cp", "currentPage", "__path__/numeric", "__path__/page")
_VISIBLE_PAGE_SIZE_PATTERNS = [
    re.compile(r"\bviewed\s+(\d+)\s+of\s+[\d,]+\b", re.I),
    re.compile(r"\bshowing\s+(?:\d+\s*[-–]\s*)?(\d+)\s+of\s+[\d,]+\b", re.I),
]
_PAGE_OF_PATTERNS = [
    re.compile(r"\bpage\s+\d+\s+of\s+([\d,]+)\b", re.I),
    re.compile(r"\b\d+\s*/\s*([\d,]+)\b"),
]
_JSON_TOTAL_PAGES_RE = re.compile(
    r'"(?:total_pages|totalPages|numPages|pageCount|lastPage)"\s*:\s*(\d+)',
    re.I,
)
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
_PRICE_RE = re.compile(
    r"(?:(?:[$€£₹]|USD|EUR|GBP|INR)\s*\d[\d.,]*|(?<![-\d.])\d[\d.,]*\s*(?:[$€£₹]|EUR|GBP|USD|INR)(?!\s*\d))",
    re.I,
)
_REVIEW_COUNT_RE = re.compile(r"\((\d{1,5})\)|\b(\d{1,5})\s+reviews?\b", re.I)
_PAGINATION_PARAM_RE = re.compile(r"[?&](page|p|pg|cp|currentPage|pageNumber|pn)=(\d+)", re.I)
_PATH_PAGE_SUFFIX_RE = re.compile(
    r"^/(?:(?P<num>\d+)|(?P<prefix>page|p|pg|pagina|seite)[/-]?(?P<pnum>\d+))$",
    re.I,
)
_TRAILING_PAGE_STRIP_RE = re.compile(
    r"/(?:\d+|(?:page|p|pg|pagina|seite)[/-]?\d+)$",
    re.I,
)
_NEXT_TEXT_TOKENS = (
    "next",
    "siguiente",
    "página siguiente",
    "pagina siguiente",
    "suivant",
    "page suivante",
    "weiter",
    "nächste",
    "nachste",
    "successiva",
    "avanti",
    "próxima",
    "proxima",
)
_NEXT_ARROW_TOKENS = {">", "›", "»", "→"}
_EXPLICIT_NEXT_ARIA_RE = re.compile(
    r"\b(?:next\s*page|go\s+to\s+next|p[aá]gina\s+siguiente|siguiente|page\s+suivante|n[aä]chste\s+seite|pagina\s+successiva)\b",
    re.I,
)
_REC_ATTR_TOKENS = (
    "recommend",
    "you-may-also",
    "also-bought",
    "also-viewed",
    "recently-viewed",
    "similar-products",
    "similar-items",
    "cross-sell",
    "upsell",
    "related-products",
    "complete-the-look",
    "customers-also",
)
_REC_HEADING_RE = re.compile(
    r"^(?:you\s+may\s+also\s+like|recommended\s+for\s+you|recently\s+viewed|customers\s+also\s+(?:bought|viewed)|similar\s+(?:products|items)|related\s+products)\b",
    re.I,
)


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


_ROUND_CAP_NUMBERS = frozenset({100, 200, 240, 250, 300, 400, 500, 600, 800, 1000})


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
    expected_catalog_count: int | None = None
    crawl_coverage_pct: float | None = None
    crawl_warnings: list[str] = field(default_factory=list)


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
    if title is None:
        raw_href = (anchor.get("href") or "").strip()
        if raw_href:
            for sib_a in container.find_all("a", href=True):
                if sib_a is anchor:
                    continue
                if (sib_a.get("href") or "").strip() == raw_href:
                    cand = re.sub(r"\s+", " ", sib_a.get_text(" ", strip=True)).strip()
                    if len(cand) >= 2:
                        title = cand
                        break
        if title is None:
            for attr_val in (anchor.get("title"), anchor.get("aria-label")):
                cand = re.sub(r"\s+", " ", str(attr_val or "")).strip()
                if len(cand) >= 2:
                    title = cand
                    break
        if title is None:
            img_el = anchor.find("img", alt=True)
            if img_el is not None:
                cand = re.sub(r"\s+", " ", str(img_el.get("alt") or "")).strip()
                if len(cand) >= 2:
                    title = cand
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
    """Detect total page count from 'Page 1 of N' pagination banners or embedded JSON metadata."""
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

    for script in soup.find_all("script"):
        raw = script.string or ""
        if not raw:
            continue
        for m in _JSON_TOTAL_PAGES_RE.finditer(raw):
            try:
                val = int(m.group(1))
            except ValueError:
                continue
            if 1 < val <= 5000:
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


_NON_CATALOG_COUNT_TOKENS = (
    "filter",
    "facet",
    "refinement",
    "sidebar",
    "accordion",
    "drawer",
    "checkbox",
    "swatch",
)


def _in_non_catalog_count_container(tag: Tag) -> bool:
    """Ignore filter facet / nav / footer counts when detecting total category catalog size."""
    for ancestor in [tag, *tag.parents]:
        if not isinstance(ancestor, Tag) or ancestor.name in {"body", "html", "[document]"}:
            break
        if ancestor.name in {"header", "nav", "footer", "aside"}:
            return True
        attrs_blob = " ".join(
            [
                ancestor.get("id", ""),
                " ".join(ancestor.get("class", [])),
                ancestor.get("data-testid", ""),
                ancestor.get("aria-label", ""),
            ]
        ).lower()
        if any(tok in attrs_blob for tok in _NON_CATALOG_COUNT_TOKENS):
            return True
    return False


def _extract_total_count(soup: BeautifulSoup, min_count: int = 1) -> int | None:
    floor_val = max(min_count, 1)
    ext_floor = max(min_count, 2)

    # 1. Collect JSON-LD ItemList numberOfItems (some sites report page size instead of full catalog).
    jsonld_counts: list[int] = []
    for script in soup.find_all("script", type=re.compile(r"ld\+json", re.I)):
        try:
            payload = json.loads(script.string or "")
        except json.JSONDecodeError:
            continue
        for block in _iter_json_ld_blocks(payload):
            if block.get("@type") == "ItemList":
                num = block.get("numberOfItems")
                elem_list = block.get("itemListElement")
                is_page_only = isinstance(elem_list, list) and len(elem_list) == num
                if (
                    isinstance(num, int)
                    and num >= floor_val
                    and not (is_page_only and num <= floor_val)
                ):
                    jsonld_counts.append(num)
    best_jsonld = max(jsonld_counts) if jsonld_counts else None

    # 2. Search visible product count banners (ignoring filter/nav/footer chrome).
    count_candidates = soup.select(
        "[data-testid*='count' i], [class*='count' i], [class*='total' i], "
        "[id*='result' i], [class*='result' i], [data-testid*='result' i], h1, h2, p, span"
    )
    of_banner_counts: list[int] = []
    dom_counts: list[int] = []
    for el in count_candidates:
        if _in_non_catalog_count_container(el):
            continue
        txt = el.get_text(" ", strip=True)
        if len(txt) > 120:
            continue
        m_of = _COUNT_PATTERNS[0].search(txt)
        if m_of:
            val = int(m_of.group(1).replace(",", ""))
            if val >= floor_val:
                of_banner_counts.append(val)
                dom_counts.append(val)
            continue
        m_plain = _COUNT_PATTERNS[1].search(txt)
        if m_plain:
            val = int(m_plain.group(1).replace(",", ""))
            if val >= floor_val:
                dom_counts.append(val)

    best_dom = (
        max(of_banner_counts)
        if of_banner_counts
        else (max(dom_counts) if dom_counts else None)
    )
    if best_dom is not None and best_jsonld is not None:
        return max(best_dom, best_jsonld)
    if best_dom is not None:
        return best_dom
    if best_jsonld is not None:
        return best_jsonld

    # 3. Fallback: multilingual nouns & European dot/space thousand separators.
    for el in count_candidates:
        if _in_non_catalog_count_container(el):
            continue
        txt = el.get_text(" ", strip=True)
        if len(txt) > 120:
            continue
        for pat in _EXTENDED_COUNT_PATTERNS:
            m = pat.search(txt)
            if m:
                val = _parse_formatted_int(m.group(1))
                if val is not None and val >= ext_floor:
                    return val

    # 4. Fallback: explicit count badges (e.g. data-testid="numberBadge") & H1-adjacent counters.
    badge_nodes = soup.select(
        "[data-testid*='numberBadge' i], [data-testid*='productCount' i], "
        "[data-testid*='resultCount' i], [data-testid*='totalCount' i], [data-testid*='itemCount' i]"
    )
    for node in badge_nodes:
        if _in_non_catalog_count_container(node):
            continue
        txt = re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()
        if _PRICE_OR_PCT_DISQUALIFIER_RE.search(txt):
            continue
        m = _STANDALONE_COUNT_RE.match(txt)
        if m:
            val = _parse_formatted_int(m.group(1))
            if val is not None and val >= ext_floor:
                return val

    for h1 in soup.find_all("h1"):
        heading_adjacent: list[Tag] = list(h1.find_all(["span", "small", "em"]))
        if h1.parent is not None:
            heading_adjacent.extend(h1.parent.find_all(["span", "div", "small"], recursive=False))
        for sib in heading_adjacent:
            if sib is h1 or _in_non_catalog_count_container(sib):
                continue
            txt = re.sub(r"\s+", " ", sib.get_text(" ", strip=True)).strip()
            if not txt or len(txt) > 20 or _PRICE_OR_PCT_DISQUALIFIER_RE.search(txt):
                continue
            m = _STANDALONE_COUNT_RE.match(txt)
            if m:
                val = _parse_formatted_int(m.group(1))
                if val is not None and val >= ext_floor and not (1900 <= val <= 2099 and "," not in txt and "." not in txt):
                    return val

    return None


def _category_path_stem(path: str) -> str:
    cleaned = (path or "/").rstrip("/") or "/"
    stripped = _TRAILING_PAGE_STRIP_RE.sub("", cleaned)
    return stripped or "/"


def _is_same_category_pagination_url(candidate_url: str, base_url: str) -> bool:
    """Verify a candidate pagination URL stays on the same site and category path."""
    cand = urlparse(candidate_url)
    base = urlparse(base_url)
    if cand.scheme.lower() not in {"http", "https"} or not cand.netloc:
        return False
    if _registrable_host(cand.netloc) != _registrable_host(base.netloc):
        return False
    base_stem = _category_path_stem(base.path)
    cand_path = (cand.path or "/").rstrip("/") or "/"
    if cand_path == base_stem:
        return True
    if base_stem == "/":
        return bool(_PATH_PAGE_SUFFIX_RE.match(cand_path))
    if cand_path.startswith(base_stem + "/"):
        tail = cand_path[len(base_stem) :]
        return bool(_PATH_PAGE_SUFFIX_RE.match(tail))
    return False


def _is_recommendation_container(tag: Tag) -> bool:
    """Detect recommendation/cross-sell carousels so non-category widgets don't loop pagination."""
    for ancestor in [tag, *tag.parents]:
        if not isinstance(ancestor, Tag) or ancestor.name in {"body", "html", "[document]"}:
            break
        if ancestor.name in {"section", "aside", "div"}:
            attrs_blob = " ".join(
                [
                    ancestor.get("id", ""),
                    " ".join(ancestor.get("class", [])),
                    ancestor.get("data-testid", ""),
                    ancestor.get("aria-label", ""),
                ]
            ).lower()
            if any(tok in attrs_blob for tok in _REC_ATTR_TOKENS):
                return True
            if ancestor.name in {"section", "aside"} or "carousel" in attrs_blob:
                heading = ancestor.find(["h2", "h3", "h4"], recursive=False)
                if heading is None and ancestor.parent is not None and ancestor.name in {"section", "aside"}:
                    heading = ancestor.find(["h2", "h3", "h4"])
                if heading is not None:
                    htxt = re.sub(r"\s+", " ", heading.get_text(" ", strip=True)).strip()
                    if _REC_HEADING_RE.match(htxt):
                        return True
    return False


def _find_next_page_url(
    soup: BeautifulSoup,
    current_url: str,
    base_url: str | None = None,
) -> str | None:
    scope_base = base_url or current_url

    def _valid(raw_href: str | None) -> str | None:
        if not raw_href:
            return None
        href = raw_href.strip()
        if not href or href.startswith(("#", "javascript:")):
            return None
        resolved = urljoin(current_url, href)
        if resolved == current_url:
            return None
        if not _is_same_category_pagination_url(resolved, scope_base):
            return None
        return resolved

    link_next = soup.find("link", rel=lambda r: r and "next" in r)
    if link_next:
        res = _valid(link_next.get("href"))
        if res:
            return res

    a_next = soup.find("a", rel=lambda r: r and "next" in r, href=True)
    if a_next:
        res = _valid(a_next.get("href"))
        if res:
            return res

    # Scoped pagination containers (supports English + European labels and arrows)
    pag_selector = (
        "nav[aria-label*='pag' i] a[href], "
        "[class*='paginat' i] a[href], "
        "[id*='paginat' i] a[href], "
        "[data-testid*='paginat' i] a[href], "
        "[data-testid*='next' i][href], "
        "[role='navigation'][aria-label*='pag' i] a[href]"
    )
    for a in soup.select(pag_selector):
        txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True)).strip().lower()
        aria = (a.get("aria-label") or "").strip().lower()
        title = (a.get("title") or "").strip().lower()
        cls_blob = " ".join(a.get("class", [])).lower()
        blob = f"{txt} {aria} {title}"
        is_next = (
            any(tok in blob for tok in _NEXT_TEXT_TOKENS)
            or txt in _NEXT_ARROW_TOKENS
            or any(tok in cls_blob for tok in ("next", "siguiente", "suivant", "weiter"))
        )
        if is_next:
            res = _valid(a.get("href"))
            if res:
                return res

    # Fallback outside global nav/header/footer for minimalist storefronts (e.g. `<a href="?page=2">Next</a>`)
    for a in soup.find_all("a", href=True):
        if a.find_parent(["header", "footer"]) or _is_recommendation_container(a):
            continue
        if a.find_parent("nav") is not None:
            nav = a.find_parent("nav")
            nav_aria = (nav.get("aria-label") or "").lower() if nav else ""
            nav_cls = " ".join(nav.get("class", [])).lower() if nav else ""
            if "pag" not in nav_aria and "pag" not in nav_cls:
                continue
        txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True)).strip().lower()
        aria = (a.get("aria-label") or "").strip().lower()
        cls_blob = " ".join(a.get("class", [])).lower()
        if (
            txt in _NEXT_TEXT_TOKENS
            or txt in {f"{t} page" for t in ("next",)}
            or _EXPLICIT_NEXT_ARIA_RE.search(aria)
            or (a.name == "a" and "next" in cls_blob.split())
        ):
            res = _valid(a.get("href"))
            if res:
                return res
    return None


def _detect_page_param(soup: BeautifulSoup, current_url: str) -> str | None:
    for el in soup.select("a[href], link[href]"):
        raw_href = (el.get("href") or "").strip()
        if not raw_href or raw_href.startswith(("#", "javascript:")):
            continue
        resolved = urljoin(current_url, raw_href)
        if not _is_same_category_pagination_url(resolved, current_url):
            continue
        m = _PAGINATION_PARAM_RE.search(resolved)
        if m:
            return m.group(1)
    parsed = urlparse(current_url)
    qs = parse_qs(parsed.query)
    for key in ("page", "p", "pg", "cp", "currentPage", "pageNumber", "pn"):
        if key in qs:
            return key
    return None


def _detect_path_pagination(soup: BeautifulSoup, base_url: str) -> str | None:
    """Detect path-segment pagination templates like `/category/2/` or `/category/page/2`."""
    base_stem = _category_path_stem(urlparse(base_url).path)
    for el in soup.select("a[href], link[href]"):
        raw_href = (el.get("href") or "").strip()
        if not raw_href or raw_href.startswith(("#", "javascript:")):
            continue
        resolved = urljoin(base_url, raw_href)
        if not _is_same_category_pagination_url(resolved, base_url):
            continue
        cand_path = (urlparse(resolved).path or "/").rstrip("/") or "/"
        if cand_path == base_stem:
            continue
        tail = cand_path[len(base_stem.rstrip("/")) :]
        m = _PATH_PAGE_SUFFIX_RE.match(tail)
        if m:
            if m.group("num"):
                return "__path__/numeric"
            pref = (m.group("prefix") or "page").lower()
            return f"__path__/{pref}"
    return None


def _with_page_param(url: str, param: str, page_num: int) -> str:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    qs[param] = [str(page_num)]
    return urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))


def _build_page_url(base_url: str, page_spec: str, page_num: int) -> str:
    """Construct a page URL from either a query-param name or `__path__/<mode>` template."""
    if not page_spec.startswith("__path__/"):
        return _with_page_param(base_url, page_spec, page_num)
    mode = page_spec.split("/", 1)[1]
    parsed = urlparse(base_url)
    had_trailing_slash = parsed.path.endswith("/")
    stem = _category_path_stem(parsed.path).rstrip("/")
    if page_num <= 1:
        new_path = f"{stem}/" if had_trailing_slash or not stem else stem
    elif mode == "numeric":
        new_path = f"{stem}/{page_num}/" if had_trailing_slash else f"{stem}/{page_num}"
    else:
        new_path = f"{stem}/{mode}/{page_num}/" if had_trailing_slash else f"{stem}/{mode}/{page_num}"
    return urlunparse(parsed._replace(path=new_path))


def _infer_pdp_url_patterns(seed_urls: list[str]) -> list[UrlSignature]:
    """Infer structural URL path templates from confirmed PDP seeds on the page."""
    by_len: dict[int, list[list[str]]] = {}
    for url in seed_urls:
        segs = [s for s in urlparse(url).path.strip("/").split("/") if s]
        if len(segs) >= 2:
            by_len.setdefault(len(segs), []).append(segs)

    patterns: list[UrlSignature] = []
    max_bucket = max((len(rows) for rows in by_len.values()), default=0)
    for seg_len, rows in sorted(by_len.items()):
        if len(rows) < 3:
            continue
        if max_bucket >= 6 and len(rows) < max(3, int(max_bucket * 0.25)):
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
        has_num = any(kind == "num" for kind, _ in sig)
        has_non_locale_lit = any(
            kind == "lit" and literal and _extract_locale_prefix(f"/{literal}") is None
            for kind, literal in sig
        )
        if has_num or has_non_locale_lit:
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

    def _scan_scope(
        scope_node: Tag | BeautifulSoup,
        *,
        skip_recommendations: bool = True,
    ) -> tuple[list[OrganicListingItem], list[RejectedUrl], list[OrganicListingItem]]:
        accepted_with_idx: list[tuple[int, OrganicListingItem]] = []
        rejected_local: list[RejectedUrl] = []
        sponsored_local: list[OrganicListingItem] = []
        low_conf_candidates: list[tuple[int, Tag, str, str, int]] = []
        seen_local: set[str] = set()
        items_by_url: dict[str, OrganicListingItem] = {}
        seen_sponsored: set[str] = set()
        for dom_idx, anchor in enumerate(scope_node.find_all("a", href=True)):
            if anchor.find_parent(["nav", "header", "footer"]):
                continue
            if skip_recommendations and _is_recommendation_container(anchor):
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
                existing = items_by_url.get(norm_url)
                if existing is not None and not existing.title:
                    cand_title = re.sub(r"\s+", " ", anchor.get_text(" ", strip=True)).strip()
                    if len(cand_title) < 2:
                        cand_title = re.sub(
                            r"\s+", " ", str(anchor.get("title") or anchor.get("aria-label") or "")
                        ).strip()
                    if len(cand_title) >= 2:
                        existing.title = cand_title
                continue

            seen_local.add(norm_url)
            title, price, review_count, brand_hint, card_el = _extract_card_details(anchor)
            new_item = OrganicListingItem(
                url=norm_url,
                listing_page=page_num,
                position_on_page=0,
                title=title,
                price=price,
                review_count=review_count,
                product_id=extract_product_id(norm_url, card_el),
                brand=brand_hint,
            )
            items_by_url[norm_url] = new_item
            accepted_with_idx.append((dom_idx, new_item))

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
        items, rejected_local, sponsored_local = _scan_scope(primary_scope, skip_recommendations=True)
    if not items:
        items, rejected_local, sponsored_local = _scan_scope(soup, skip_recommendations=True)
    if not items and page_num == 1:
        if primary_scope is not None:
            items, rejected_local, sponsored_local = _scan_scope(primary_scope, skip_recommendations=False)
        if not items:
            items, rejected_local, sponsored_local = _scan_scope(soup, skip_recommendations=False)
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
    initial_final_url: str | None = None,
    tier2_fallback_active: bool = False,
    tier2_enable_page_jump: bool = True,
    tier2_max_listing_pages: int = 15,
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
    path_page_spec = None if page_param is not None else _detect_path_pagination(p1_soup, sorted_url)
    active_page_spec: str | None = page_param or path_page_spec

    # Page-Jump Mode when explicitly enabled (full_list_capture=False) or automatically on Tier-2 fallback runs.
    if (
        (not settings.full_list_capture or (tier2_fallback_active and tier2_enable_page_jump))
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
            all_jump_raw = [it for p in sorted(page_cache.keys()) for it in page_cache[p]]
            jump_catalog, jump_sponsored, jump_dupes = _dedup_and_number_catalog(
                all_jump_raw, sponsored_raw
            )
            return CrawlOutput(
                sampled_products=sampled,
                listing_filters=filters,
                rejected_urls=rejected,
                total_products_detected=total_detected,
                pages_fetched=pages_fetched,
                traversal_mode="page_jump",
                raw_items_count=len(all_jump_raw),
                duplicates_removed=jump_dupes,
                full_catalog_items=jump_catalog,
                sponsored_items=jump_sponsored,
            )

    # Rule 2: Page through the full sorted category once and collect every item.
    raw_items: list[OrganicListingItem] = list(p1_items)
    p1_url_set = {it.url for it in p1_items}
    seen_pids: set[str] = {(it.product_id or extract_product_id(it.url)).lower() for it in p1_items}
    visited_page_urls: set[str] = {sorted_url}
    if initial_final_url:
        visited_page_urls.add(initial_final_url)
    current_url = initial_final_url or sorted_url
    current_soup = p1_soup
    pages_fetched = 1
    consecutive_failures = 0
    consecutive_empty = 0
    consecutive_low_yield = 0
    last_page_item_count = len(p1_items)
    skipped_wave_pages: list[tuple[int, str]] = []
    crawl_start_ts = time.monotonic()
    max_crawl_seconds = max(30, int(getattr(settings, "max_crawl_seconds", 300)))

    hard_max_pages = min(settings.max_pages, total_pages) if total_pages else settings.max_pages
    if tier2_fallback_active:
        hard_max_pages = min(hard_max_pages, max(1, int(tier2_max_listing_pages)))
    max_pages_limit = hard_max_pages
    if total_detected is not None and total_detected > len(p1_items) and len(p1_items) >= 4:
        expected_pages = math.ceil(total_detected / len(p1_items))
        generous_bound = max(expected_pages + 10, math.ceil(expected_pages * 1.6), 5)
        max_pages_limit = min(hard_max_pages, generous_bound)
    max_expected_items = (
        math.ceil(total_detected * 1.15)
        if (total_detected is not None and total_detected >= 10 and total_detected > len(p1_items))
        else None
    )
    start_page_num = 2
    used_infinite_scroll = False
    crawl_concurrency = max(1, min(8, int(getattr(settings, "listing_crawl_concurrency", 4))))

    def _fetch_page_with_retry_collect(page_url: str, page_idx: int) -> tuple[Any, list[str]]:
        retries = max(0, int(settings.page_fetch_retries))
        backoff = max(0.0, float(settings.page_retry_backoff_seconds))
        retry_msgs: list[str] = []
        last_resp = None
        for attempt in range(retries + 1):
            last_resp = fetcher.fetch_page(page_url)
            if last_resp.ok:
                return last_resp, retry_msgs
            if last_resp.status_code in {404, 410}:
                return last_resp, retry_msgs
            if attempt < retries:
                delay = backoff * (attempt + 1)
                retry_msgs.append(
                    f"Transient failure on listing page {page_idx} ({last_resp.error or last_resp.status_code}); "
                    f"retrying ({attempt + 1}/{retries})..."
                )
                if delay > 0:
                    time.sleep(delay)
        return last_resp, retry_msgs

    def _fetch_page_with_retry(page_url: str, page_idx: int):
        resp, retry_msgs = _fetch_page_with_retry_collect(page_url, page_idx)
        for msg in retry_msgs:
            _emit(msg)
        return resp

    # Strictly fallback-only: when Page 1 has no explicit Next link or ?page=/path param,
    # probe hidden URL pagination (?page=2, /2/, ?p=2, ?currentPage=2, /page/2) before falling back to infinite scroll.
    has_explicit_next = _find_next_page_url(p1_soup, current_url, base_url=sorted_url) is not None
    has_pagination_markup = bool(
        p1_soup.select(
            "nav[aria-label*='pag' i] a[href], [class*='paginat' i] a[href], a[aria-label*='next page' i]"
        )
    )
    should_probe_hidden_pagination = (
        not has_explicit_next
        and active_page_spec is None
        and bool(p1_items)
        and (total_detected is None or total_detected > len(p1_items) or has_pagination_markup)
    )
    if should_probe_hidden_pagination:
        sorted_path = urlparse(sorted_url).path.rstrip("/")
        probe_tiers: list[tuple[str, ...]] = [
            ("page", "__path__/numeric"),
            ("p", "cp", "currentPage", "__path__/page"),
        ]
        if crawl_concurrency <= 1 or isinstance(fetcher, MockFixtureFetcher):
            probe_tiers = [tuple(_HIDDEN_PAGE_PARAMS)]

        def _accept_probe(
            candidate_spec: str, probe_url: str, probe_resp: Any
        ) -> bool:
            nonlocal active_page_spec, pages_fetched, current_url, current_soup, start_page_num
            if not probe_resp.ok:
                return False
            probe_final = probe_resp.final_url or probe_url
            if not _is_same_category_pagination_url(probe_final, sorted_url):
                return False
            final_parsed = urlparse(probe_final)
            final_qs = parse_qs(final_parsed.query)
            if candidate_spec.startswith("__path__/"):
                if final_parsed.path.rstrip("/") == sorted_path:
                    return False
            elif final_parsed.path.rstrip("/") == sorted_path and candidate_spec not in final_qs:
                return False
            probe_items, probe_soup = _extract_page_items(
                probe_resp.text,
                probe_final,
                2,
                classifier,
                settings,
                rejected,
                inferred_patterns=inferred_patterns,
                sponsored_out=sponsored_raw,
            )
            if not probe_items:
                return False
            overlap_ratio = (
                len({it.url for it in probe_items} & p1_url_set) / len(probe_items)
                if p1_url_set
                else 0.0
            )
            if overlap_ratio >= 0.80:
                return False

            active_page_spec = candidate_spec
            pages_fetched += 1
            visited_page_urls.add(probe_final)
            current_url = probe_final
            current_soup = probe_soup
            for item in probe_items:
                pid_low = (item.product_id or extract_product_id(item.url)).lower()
                if pid_low not in seen_pids:
                    seen_pids.add(pid_low)
                raw_items.append(item)
            start_page_num = 3
            label = probe_url if candidate_spec.startswith("__path__/") else f"?{candidate_spec}=2"
            _emit(f"Detected hidden URL pagination ({label} yielded {len(probe_items)} items)")
            return True

        for tier in probe_tiers:
            tier_candidates: list[tuple[str, str]] = []
            for candidate_spec in tier:
                if candidate_spec not in _HIDDEN_PAGE_PARAMS:
                    continue
                probe_url = _build_page_url(sorted_url, candidate_spec, 2)
                if probe_url in visited_page_urls:
                    continue
                visited_page_urls.add(probe_url)
                tier_candidates.append((candidate_spec, probe_url))
            if not tier_candidates:
                continue

            if len(tier_candidates) > 1 and crawl_concurrency > 1 and not isinstance(fetcher, MockFixtureFetcher):
                with ThreadPoolExecutor(max_workers=min(len(tier_candidates), crawl_concurrency)) as pool:
                    tier_resps = list(pool.map(lambda pair: fetcher.fetch_page(pair[1]), tier_candidates))
                for (candidate_spec, probe_url), probe_resp in zip(tier_candidates, tier_resps):
                    if _accept_probe(candidate_spec, probe_url, probe_resp):
                        break
            else:
                for candidate_spec, probe_url in tier_candidates:
                    if _accept_probe(candidate_spec, probe_url, fetcher.fetch_page(probe_url)):
                        break
            if active_page_spec is not None:
                break

        if active_page_spec is None and settings.infinite_scroll_enabled and (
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

    def _consume_fetched_page(
        page_num: int,
        next_url: str,
        resp: Any,
        *,
        track_skip: bool = False,
    ) -> str:
        """Process one fetched page response in strict ascending page order. Returns 'ok'|'skip'|'stop'."""
        nonlocal consecutive_failures, consecutive_empty, consecutive_low_yield, last_page_item_count
        nonlocal pages_fetched, current_url, current_soup
        if resp is None or not resp.ok:
            if resp is not None and resp.status_code in {404, 410}:
                return "stop"
            consecutive_failures += 1
            if track_skip:
                skipped_wave_pages.append((page_num, next_url))
            if consecutive_failures >= max(1, settings.max_consecutive_page_failures) or not active_page_spec:
                _emit(
                    f"Stopping full-list crawl after {consecutive_failures} consecutive failed page(s) at page {page_num}."
                )
                return "stop"
            _emit(
                f"Skipping listing page {page_num} after retries ({resp.error if resp else 'error'}); "
                f"advancing to page {page_num + 1}..."
            )
            return "skip"

        consecutive_failures = 0
        final_page_url = resp.final_url or next_url
        if (final_page_url != next_url and final_page_url in visited_page_urls) or not _is_same_category_pagination_url(
            final_page_url, sorted_url
        ):
            _emit(
                f"Stopping listing crawl at page {page_num}: redirected back or outside category ({final_page_url})."
            )
            return "stop"
        visited_page_urls.add(final_page_url)
        pages_fetched += 1
        page_items, current_soup = _extract_page_items(
            resp.text,
            final_page_url,
            page_num,
            classifier,
            settings,
            rejected,
            inferred_patterns=inferred_patterns,
            sponsored_out=sponsored_raw,
        )
        if not page_items:
            consecutive_empty += 1
            if consecutive_empty >= 2 or (total_detected is not None and len(seen_pids) >= total_detected):
                return "stop"
            _emit(f"Listing page {page_num} returned 0 items; checking next page once before stopping.")
            return "skip"
        consecutive_empty = 0
        last_page_item_count = len(page_items)
        if p1_url_set and (len({it.url for it in page_items} & p1_url_set) / len(page_items)) >= 0.80:
            return "stop"
        already_seen_count = sum(
            1 for it in page_items if (it.product_id or extract_product_id(it.url)).lower() in seen_pids
        )
        if (already_seen_count / len(page_items)) >= 0.85:
            _emit(
                f"Stopping listing crawl at page {page_num}: {already_seen_count}/{len(page_items)} products already seen."
            )
            return "stop"
        new_pid_added = 0
        for item in page_items:
            pid_low = (item.product_id or extract_product_id(item.url)).lower()
            if pid_low not in seen_pids:
                seen_pids.add(pid_low)
                new_pid_added += 1
            raw_items.append(item)
        current_url = final_page_url
        if new_pid_added == 0:
            return "stop"
        if new_pid_added < 2:
            consecutive_low_yield += 1
            if consecutive_low_yield >= 2:
                _emit(f"Stopping listing crawl at page {page_num}: consecutive pages added fewer than 2 new products.")
                return "stop"
        else:
            consecutive_low_yield = 0
        return "ok"

    if not used_infinite_scroll:
        if active_page_spec and crawl_concurrency > 1 and not isinstance(fetcher, MockFixtureFetcher):
            page_num = start_page_num
            while page_num <= max_pages_limit:
                if (time.monotonic() - crawl_start_ts) >= max_crawl_seconds:
                    _emit(
                        f"Stopping listing crawl at page {page_num - 1}: reached time budget ({max_crawl_seconds}s)."
                    )
                    break
                if max_expected_items is not None and len(seen_pids) >= max_expected_items:
                    _emit(
                        f"Stopping listing crawl at page {page_num - 1}: collected {len(seen_pids)} unique products (catalog target ~{total_detected})."
                    )
                    break

                explicit_next = (
                    None
                    if consecutive_failures > 0
                    else _find_next_page_url(current_soup, current_url, base_url=sorted_url)
                )
                if explicit_next is None and total_detected is not None and len(seen_pids) >= total_detected:
                    break

                remaining_pages = max_pages_limit - page_num + 1
                if total_detected is not None and total_detected > len(seen_pids) and len(p1_items) >= 4:
                    est_per_page = max(len(raw_items) / max(pages_fetched, 1), len(p1_items))
                    remaining_est = max(1, math.ceil((total_detected - len(seen_pids)) / max(est_per_page, 1.0)))
                    wave_size = min(crawl_concurrency, remaining_pages, remaining_est)
                elif total_detected is not None and len(seen_pids) >= total_detected:
                    wave_size = 1
                else:
                    wave_size = min(crawl_concurrency, remaining_pages)

                wave_tasks: list[tuple[int, str]] = []
                for offset in range(wave_size):
                    p_idx = page_num + offset
                    if offset == 0 and explicit_next is not None:
                        cand_u = explicit_next
                    else:
                        cand_u = _build_page_url(sorted_url, active_page_spec, p_idx)
                    if (
                        not cand_u
                        or cand_u in visited_page_urls
                        or not _is_same_category_pagination_url(cand_u, sorted_url)
                    ):
                        continue
                    visited_page_urls.add(cand_u)
                    wave_tasks.append((p_idx, cand_u))

                if not wave_tasks:
                    break

                if len(wave_tasks) == 1:
                    _emit(
                        f"Crawling listing page {wave_tasks[0][0]}/{max_pages_limit} ({len(seen_pids)} unique products captured)..."
                    )
                    resp_one = _fetch_page_with_retry(wave_tasks[0][1], wave_tasks[0][0])
                    wave_results = [(wave_tasks[0][0], wave_tasks[0][1], resp_one, [])]
                else:
                    _emit(
                        f"Crawling listing pages {wave_tasks[0][0]}–{wave_tasks[-1][0]}/{max_pages_limit} ({len(seen_pids)} unique products captured)..."
                    )
                    with ThreadPoolExecutor(max_workers=len(wave_tasks)) as pool:
                        fetched_list = list(
                            pool.map(lambda pair: _fetch_page_with_retry_collect(pair[1], pair[0]), wave_tasks)
                        )
                    wave_results = [
                        (p_idx, p_url, resp_obj, r_msgs)
                        for (p_idx, p_url), (resp_obj, r_msgs) in zip(wave_tasks, fetched_list)
                    ]

                stop_crawl = False
                for p_idx, p_url, resp_obj, r_msgs in wave_results:
                    for msg in r_msgs:
                        _emit(msg)
                    if max_expected_items is not None and len(seen_pids) >= max_expected_items:
                        _emit(
                            f"Stopping listing crawl at page {p_idx - 1}: collected {len(seen_pids)} unique products (catalog target ~{total_detected})."
                        )
                        stop_crawl = True
                        break
                    outcome = _consume_fetched_page(p_idx, p_url, resp_obj, track_skip=True)
                    if outcome == "stop":
                        stop_crawl = True
                        break
                if stop_crawl:
                    break
                # Dynamically extend page limit if observed avg items/page is smaller than Page 1
                if (
                    total_detected is not None
                    and len(seen_pids) < int(total_detected * 0.95)
                    and pages_fetched >= 2
                    and max_pages_limit < hard_max_pages
                ):
                    obs_avg = len(raw_items) / max(pages_fetched, 1)
                    if obs_avg > 0 and obs_avg < len(p1_items):
                        dyn_needed = pages_fetched + math.ceil((total_detected - len(seen_pids)) / obs_avg) + 3
                        max_pages_limit = min(hard_max_pages, max(max_pages_limit, dyn_needed))
                page_num = wave_tasks[-1][0] + 1

            # One sequential recovery pass for transiently skipped wave pages when below 90% coverage
            if (
                skipped_wave_pages
                and total_detected is not None
                and len(seen_pids) < int(total_detected * 0.90)
                and (time.monotonic() - crawl_start_ts) < max_crawl_seconds
            ):
                _emit(
                    f"Running recovery retry pass for {min(len(skipped_wave_pages), 8)} skipped listing page(s)..."
                )
                for p_idx, p_url in skipped_wave_pages[:8]:
                    if (time.monotonic() - crawl_start_ts) >= max_crawl_seconds:
                        break
                    if max_expected_items is not None and len(seen_pids) >= max_expected_items:
                        break
                    rec_resp = _fetch_page_with_retry(p_url, p_idx)
                    if rec_resp is not None and rec_resp.ok:
                        rec_items, _ = _extract_page_items(
                            rec_resp.text,
                            rec_resp.final_url or p_url,
                            p_idx,
                            classifier,
                            settings,
                            rejected,
                            inferred_patterns=inferred_patterns,
                            sponsored_out=sponsored_raw,
                        )
                        added_rec = 0
                        for it in rec_items:
                            pid_low = (it.product_id or extract_product_id(it.url)).lower()
                            if pid_low not in seen_pids:
                                seen_pids.add(pid_low)
                                raw_items.append(it)
                                added_rec += 1
                        if added_rec > 0:
                            pages_fetched += 1
                            _emit(f"Recovered {added_rec} new product(s) from listing page {p_idx}.")
        else:
            for page_num in range(start_page_num, max_pages_limit + 1):
                if (time.monotonic() - crawl_start_ts) >= max_crawl_seconds:
                    _emit(f"Stopping listing crawl at page {page_num - 1}: reached time budget ({max_crawl_seconds}s).")
                    break
                if max_expected_items is not None and len(seen_pids) >= max_expected_items:
                    _emit(
                        f"Stopping listing crawl at page {page_num - 1}: collected {len(seen_pids)} unique products (catalog target ~{total_detected})."
                    )
                    break
                if consecutive_failures > 0 and active_page_spec:
                    next_url = _build_page_url(sorted_url, active_page_spec, page_num)
                else:
                    next_url = _find_next_page_url(current_soup, current_url, base_url=sorted_url)
                    if not next_url and active_page_spec and (total_detected is None or len(seen_pids) < total_detected):
                        next_url = _build_page_url(sorted_url, active_page_spec, page_num)
                if (
                    not next_url
                    or next_url in visited_page_urls
                    or not _is_same_category_pagination_url(next_url, sorted_url)
                ):
                    break
                visited_page_urls.add(next_url)
                _emit(
                    f"Crawling listing page {page_num}/{max_pages_limit} ({len(seen_pids)} unique products captured)..."
                )
                resp = _fetch_page_with_retry(next_url, page_num)
                if _consume_fetched_page(page_num, next_url, resp) == "stop":
                    break

    strategy_label = (
        "infinite_scroll"
        if used_infinite_scroll
        else ("full_list" if settings.full_list_capture else "full_scan")
    )

    full_catalog, sponsored_catalog, dupes = _dedup_and_number_catalog(raw_items, sponsored_raw)
    n_total = len(full_catalog)

    # Backend-only crawl shortfall (#1) & round-number cap (#2) warnings (never exposed to customer dashboard)
    expected_catalog_count = total_detected
    crawl_coverage_pct = (
        round((n_total / total_detected) * 100.0, 1)
        if (total_detected is not None and total_detected > 0)
        else None
    )
    crawl_warnings: list[str] = []
    warn_ratio = float(getattr(settings, "min_crawl_coverage_warn_ratio", 0.85))
    if total_detected is not None and total_detected >= 20 and (n_total / total_detected) < warn_ratio:
        shortfall_msg = (
            f"Crawl coverage shortfall: captured {n_total} of {total_detected} catalog products "
            f"({crawl_coverage_pct}%)."
        )
        crawl_warnings.append(shortfall_msg)
        _emit(f"[WARN] {shortfall_msg}")
        if bool(getattr(settings, "fail_on_incomplete_crawl", False)):
            raise RuntimeError(shortfall_msg)

    is_round_cap = (n_total in _ROUND_CAP_NUMBERS) or (n_total >= 100 and n_total % 100 == 0)
    if is_round_cap and (
        (total_detected is not None and total_detected > n_total)
        or pages_fetched >= max_pages_limit
        or (last_page_item_count >= max(10, int(len(p1_items) * 0.8)) and len(p1_items) > 0)
    ):
        cap_msg = f"Possible round-number catalog cap: captured exactly {n_total} products."
        crawl_warnings.append(cap_msg)
        _emit(f"[WARN] {cap_msg}")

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
        expected_catalog_count=expected_catalog_count,
        crawl_coverage_pct=crawl_coverage_pct,
        crawl_warnings=crawl_warnings,
    )
