"""Stage 1 sampling eligibility rules (5a-5e) and audit logging (Rule 6)."""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from darkdata_scraper.config import DiscoverySettings, RunContext
from darkdata_scraper.discovery.pdp_classifier import (
    PdpClassifier,
    _extract_locale_prefix,
    _registrable_host,
    extract_product_id,
)
from darkdata_scraper.discovery.sampler import compute_target_ranks
from darkdata_scraper.extraction.brand_utils import (
    resolve_product_brand,
    strip_site_suffix,
)
from darkdata_scraper.extraction.pre_extractors import ParsedPage, parse_html_page
from darkdata_scraper.models import (
    CatalogListItem,
    CategoryPollutionSummary,
    FetchManifestRecord,
    FetchResult,
    ListingFilterFacet,
    SampledProductMeta,
    SamplingAuditReport,
    SamplingPickRecord,
    SamplingSkipRecord,
)
from darkdata_scraper.orchestrator.batch_runner import FetchClientProtocol, _save_html

_COLOUR_MODIFIERS = frozenset(
    {
        "dark",
        "light",
        "pale",
        "deep",
        "bright",
        "soft",
        "washed",
        "muted",
        "rich",
        "warm",
        "cool",
        "pastel",
        "neon",
        "metallic",
        "matte",
        "shiny",
        "faded",
    }
)
_BASE_COLOURS = frozenset(
    {
        "black",
        "white",
        "brown",
        "tan",
        "beige",
        "cream",
        "ecru",
        "ivory",
        "oatmeal",
        "sand",
        "taupe",
        "stone",
        "camel",
        "khaki",
        "olive",
        "green",
        "sage",
        "emerald",
        "forest",
        "mint",
        "lime",
        "blue",
        "navy",
        "cobalt",
        "indigo",
        "teal",
        "aqua",
        "cyan",
        "red",
        "burgundy",
        "wine",
        "maroon",
        "oxblood",
        "rust",
        "terracotta",
        "pink",
        "blush",
        "rose",
        "magenta",
        "coral",
        "orange",
        "yellow",
        "mustard",
        "gold",
        "silver",
        "grey",
        "gray",
        "charcoal",
        "slate",
        "purple",
        "lilac",
        "lavender",
        "plum",
        "violet",
        "chocolate",
        "espresso",
        "coffee",
        "chestnut",
        "cognac",
        "mahogany",
        "multi",
        "multicolour",
        "multicolor",
        "leopard",
        "animal",
        "snake",
        "neutral",
        "anthracite",
        "graphite",
        "turquoise",
        "petrol",
        "cinder",
        "ochre",
        "amber",
        "copper",
        "bronze",
        "champagne",
        "oak",
        "walnut",
        "ash",
        "birch",
        "pewter",
        "gunmetal",
        "denim",
        "sky",
        "royal",
        "midnight",
        "moss",
        "pine",
        "spruce",
        "fern",
        "mauve",
        "fuchsia",
        "berry",
        "peach",
        "apricot",
        "salmon",
        "brick",
        "caramel",
        "mocha",
        "latte",
        "oat",
        "linen",
        "chalk",
        "pearl",
        "bone",
        "alabaster",
        "jet",
        "onyx",
        "obsidian",
        "carbon",
        "titanium",
        "chrome",
        "nickel",
        "brass",
        "platinum",
        "rosewood",
        "noir",
        "blanc",
        "gris",
        "vert",
        "bleu",
        "rouge",
        "jaune",
        "marron",
        "schwarz",
        "weiss",
        "grau",
        "grun",
        "blau",
        "rot",
        "braun",
        "negro",
        "blanco",
        "verde",
        "azul",
        "rojo",
        "zwart",
        "wit",
        "grijs",
        "groen",
        "blauw",
        "rood",
    }
)
_ACCESSORY_NOUNS = frozenset(
    {
        "sock",
        "socks",
        "lace",
        "laces",
        "polish",
        "cleaner",
        "spray",
        "insole",
        "insoles",
        "protector",
        "brush",
        "horn",
        "bag",
        "bags",
        "care",
    }
)
_ERROR_PAGE_PATTERNS = (
    re.compile(r"\bpage\s+not\s+found\b", re.I),
    re.compile(r"\b(?:404|item|product)\s+not\s+found\b", re.I),
    re.compile(r"\bsorry,\s+we\s+couldn['’]?t\s+find\s+that\s+page\b", re.I),
    re.compile(r"\bno\s+longer\s+available\b", re.I),
    re.compile(r"\bthis\s+product\s+has\s+been\s+discontinued\b", re.I),
    re.compile(r"\bthis\s+item\s+is\s+(?:no\s+longer\s+available|discontinued)\b", re.I),
    re.compile(r"\bwe\s+could\s+not\s+find\s+(?:the|this)\s+product\b", re.I),
)


def _strip_subline_suffixes(brand_text: str, subline_suffixes: list[str]) -> str:
    cleaned = re.sub(r"\s+", " ", (brand_text or "").strip(" -–|/"))
    if not cleaned:
        return ""
    ordered_suffixes = sorted({s.strip() for s in subline_suffixes if s.strip()}, key=len, reverse=True)
    changed = True
    while changed and cleaned:
        changed = False
        for suf in ordered_suffixes:
            pat = re.compile(rf"(?:\s+|[-–/|&]+)\b{re.escape(suf)}\b\.?$", re.I)
            updated = pat.sub("", cleaned).strip(" -–|/")
            if updated and updated != cleaned:
                cleaned = updated
                changed = True
    return re.sub(r"\s+", " ", cleaned).strip()


def build_known_brands_index(
    raw_brands: list[str | None],
    subline_suffixes: list[str],
) -> list[str]:
    """Build sorted unique base brand strings for dynamic catalog prefix collapsing."""
    base_set: set[str] = set()
    for rb in raw_brands:
        if not rb:
            continue
        stripped = _strip_subline_suffixes(rb, subline_suffixes).lower()
        if len(stripped) >= 2:
            base_set.add(stripped)
    return sorted(base_set, key=len)


def canonicalize_brand(
    raw_brand: str | None,
    known_brands: list[str],
    subline_suffixes: list[str],
) -> str | None:
    """
    Normalize a brand string (Rule 5a) by stripping generic fit/range suffixes
    and collapsing sub-lines onto shorter known base brands in the same catalog.
    """
    if not raw_brand or not raw_brand.strip():
        return None
    stripped = _strip_subline_suffixes(raw_brand, subline_suffixes).lower()
    if not stripped:
        return None
    for base in known_brands:
        if len(base) >= 3 and (stripped == base or stripped.startswith(f"{base} ")):
            return base
    return stripped


def extract_dynamic_colours(listing_filters: list[ListingFilterFacet]) -> set[str]:
    """Extract lowercase colour vocabulary dynamically from Page-1 listing filters."""
    colours: set[str] = set()
    for facet in listing_filters:
        if any(k in facet.name.lower() for k in ("colour", "color", "shade")):
            for opt in facet.options:
                for tok in re.findall(r"[a-z]{3,}", opt.lower()):
                    colours.add(tok)
    return colours


_BRAND_FACET_TOKENS = ("brand", "marke", "marca", "marque", "merk")


def extract_dynamic_brands(
    listing_filters: list[ListingFilterFacet],
    subline_suffixes: list[str],
) -> list[str]:
    """Extract normalized brand options dynamically from Page-1 listing filters."""
    brands: list[str] = []
    for facet in listing_filters:
        if any(k in facet.name.lower() for k in _BRAND_FACET_TOKENS):
            for opt in facet.options:
                stripped = _strip_subline_suffixes(opt, subline_suffixes).lower()
                if len(stripped) >= 3:
                    brands.append(stripped)
    return brands


def _infer_capped_brand_from_text(
    title: str | None,
    url: str,
    capped_brands: set[str],
) -> str | None:
    """Match title or final URL slug prefix against already-capped brands (token-level)."""
    if not capped_brands:
        return None
    candidates: list[tuple[str, list[str]]] = []
    for b in capped_brands:
        if len(b) < 3:
            continue
        b_tokens = re.findall(r"[a-z0-9]+", b.lower())
        if b_tokens:
            candidates.append((b, b_tokens))
    if not candidates:
        return None
    candidates.sort(key=lambda pair: (-len(pair[1]), -len(pair[0])))

    if title:
        t_tokens = re.findall(r"[a-z0-9]+", title.lower())
        for b, b_tokens in candidates:
            if len(t_tokens) >= len(b_tokens) and t_tokens[: len(b_tokens)] == b_tokens:
                return b
        return None

    segs = [s for s in urlparse(url).path.strip("/").split("/") if s]
    if not segs:
        return None
    slug = re.sub(r"\.html?$", "", segs[-1], flags=re.I)
    s_tokens = re.findall(r"[a-z0-9]+", slug.lower())
    for b, b_tokens in candidates:
        if len(s_tokens) >= len(b_tokens) and s_tokens[: len(b_tokens)] == b_tokens:
            return b
    return None


_UNIT_MODEL_CODE_RE = re.compile(
    r"^\d+(?:\.\d+)?(?:v|w|kw|l|ml|kg|g|cm|mm|m|in|hz|ah|wh|oz|ft|yd|mah|db|bar|psi)$",
    re.I,
)
_ALNUM_MODEL_CODE_RE = re.compile(
    r"\b(?=[A-Za-z0-9 -]*\d)(?=[A-Za-z0-9 -]*[A-Za-z])([A-Za-z]{2,8}[\s-]?\d{2,5}[A-Za-z]?|\d[A-Za-z]{2,5}\d{2,5}[A-Za-z]?)\b"
)
_SIZE_VARIANT_RE = re.compile(
    r"\b(?:\d+(?:\.\d+)?\s*(?:\"|''|”|inch(?:es)?|in|cm|mm)|"
    r"\d+\s*[-–]?\s*seater|"
    r"size\s+(?:xxs|xs|s|m|l|xl|xxl|xxxl|\d{1,2})|"
    r"xxs|xs|xxl|xxxl)\b",
    re.I,
)
_COMMON_DESCRIPTOR_PREFIX_CODES = frozenset(
    {
        "mk1", "mk2", "mk3", "sp1", "sp2", "pack2", "pack3", "pack4", "set2", "set3", "set4",
        "x2", "x3", "x4", "2in1", "3in1", "4in1",
    }
)


def _extract_model_code(
    title: str | None,
    brand_canonical: str | None = None,
    url: str = "",
) -> str | None:
    """Extract a normalized alphanumeric model identifier (e.g. 'EXPL 100' -> 'expl100')."""
    if not title:
        return None
    cleaned = strip_site_suffix(title, url=url) or title
    if brand_canonical:
        cleaned = re.sub(rf"^{re.escape(brand_canonical)}\b", "", cleaned, flags=re.I).strip()
    for m in _ALNUM_MODEL_CODE_RE.finditer(cleaned):
        raw_code = m.group(1).strip()
        compact = re.sub(r"[\s-]+", "", raw_code).lower()
        if len(compact) < 4 or _UNIT_MODEL_CODE_RE.match(compact):
            continue
        if compact in _COMMON_DESCRIPTOR_PREFIX_CODES:
            continue
        # Reject pure size/dimension strings with unit prefix like 'x100' or 'size10'
        if re.fullmatch(r"(?:size|pack|set|qty|age|gen|yr|year|ver|vol|no|num)\d+", compact):
            continue
        return compact
    return None


def _is_near_duplicate_model(tokens_a: set[str], tokens_b: set[str]) -> bool:
    """Return True when two same-brand titles share >=85% of their normalized non-variant tokens."""
    if len(tokens_a) < 3 or len(tokens_b) < 3:
        return False
    inter = len(tokens_a & tokens_b)
    union = len(tokens_a | tokens_b)
    return union > 0 and (inter / union) >= 0.85


def normalize_style_key(
    title: str | None,
    url: str,
    brand_canonical: str | None = None,
    dynamic_colours: set[str] | None = None,
) -> str:
    """
    Build a colour- and size-agnostic style key (Rule 5b) so different colourways or
    sizes of the same model collapse to the same key while distinct models keep unique keys.
    """
    colour_vocab = set(_BASE_COLOURS)
    if dynamic_colours:
        colour_vocab.update(c.lower() for c in dynamic_colours if c)

    source = (strip_site_suffix(title, url=url) or "").strip()
    if not source:
        segs = [s for s in urlparse(url).path.strip("/").split("/") if s]
        slug = segs[1] if len(segs) >= 3 and segs[-2].lower() in {"prd", "p", "pd", "item"} else (segs[-1] if segs else "")
        source = re.sub(r"\.html?$", "", slug, flags=re.I)
        source = re.sub(r"--?\d+(?:-\d+)?$", "", source)
        source = source.replace("-", " ")

    text = re.sub(r"\s+", " ", source).strip().lower()
    if brand_canonical and text.startswith(f"{brand_canonical.lower()} "):
        text = text[len(brand_canonical) :].strip(" -–|:")

    # Strip size/wheel/dimension variant tokens before colour stripping
    text = _SIZE_VARIANT_RE.sub(" ", text)

    # Strip trailing 'in <colour>' / '- <colour>' / '/ <colour>' / ', <colour>' clauses
    m_in = re.search(r"\s+(?:in|with|[-–—/,])\s+([a-z/& ]+)$", text)
    if m_in:
        tail_words = [w for w in re.split(r"[\s/&]+", m_in.group(1).strip()) if w]
        if tail_words and all(w in colour_vocab or w in _COLOUR_MODIFIERS for w in tail_words):
            text = text[: m_in.start()].strip()

    tokens = re.findall(r"[a-z0-9]+", text)
    kept: list[str] = []
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        nxt = tokens[idx + 1] if idx + 1 < len(tokens) else ""
        if tok in _COLOUR_MODIFIERS and nxt in colour_vocab:
            idx += 2
            continue
        if tok in colour_vocab:
            idx += 1
            continue
        kept.append(tok)
        idx += 1

    key = " ".join(kept).strip()
    return key or re.sub(r"[^a-z0-9]+", " ", text).strip() or url.lower()


def _stem_variants(term: str) -> set[str]:
    low = re.sub(r"\s+", " ", term.strip().lower())
    if not low:
        return set()
    variants = {low}
    if low.endswith("ies") and len(low) > 4:
        variants.add(low[:-3] + "y")
        variants.add(low[:-1])
    elif low.endswith("y") and len(low) > 3 and low[-2] not in "aeiou":
        variants.add(low[:-1] + "ies")
    if low.endswith("es") and len(low) > 3:
        variants.add(low[:-2])
        variants.add(low[:-1])
    elif low.endswith("s") and len(low) > 3:
        variants.add(low[:-1])
    else:
        variants.add(low + "s")
    return variants


def matches_core_product_type(
    text_sources: list[str | None],
    core_types: list[str],
) -> bool:
    """
    Check Rule 5c against user-supplied core product types using generic stem matching.
    Returns True immediately if no core types were configured.
    """
    clean_types = [t.strip() for t in core_types if t and t.strip()]
    if not clean_types:
        return True

    allowed_terms: set[str] = set()
    for t in clean_types:
        allowed_terms.update(_stem_variants(t))
        for part in re.findall(r"[a-z]{3,}", t.lower()):
            allowed_terms.update(_stem_variants(part))

    blob = " ".join(
        re.sub(r"[-_/]+", " ", str(s or "")).lower()
        for s in text_sources
        if s
    )
    if not blob.strip():
        return False

    # Reject accessory/care items whose primary title ends with an accessory noun not in core_types
    first_title = re.sub(r"\s+", " ", str(text_sources[0] or "")).strip().lower()
    if first_title:
        title_before_color = re.split(r"\s+(?:in|with)\s+", first_title)[0].strip()
        title_words = re.findall(r"[a-z]+", title_before_color)
        if title_words and title_words[-1] in _ACCESSORY_NOUNS and title_words[-1] not in allowed_terms:
            return False

    for variant in sorted(allowed_terms, key=len, reverse=True):
        if len(variant) < 3:
            continue
        if re.search(rf"\b{re.escape(variant)}\b", blob):
            return True
    return False


_BRAND_SPEC_KEYS = frozenset(
    {
        "brand",
        "brand name",
        "manufacturer",
        "manufacturer name",
        "make",
        "designer",
        "marke",
        "marca",
        "marque",
        "merk",
    }
)
_PLACEHOLDER_BRANDS = frozenset({"unbranded", "generic", "n/a", "na", "none", "unknown", "-"})
_PRICE_POSITIVE_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_SCRIPT_PRICE_RE = re.compile(
    r'"(?:price|currentPrice|regularPrice|salePrice|formattedPrice|sellingPrice)"\s*:\s*(?:"([^"]*?\d[\d.,]*[^"]*)"|(\d+(?:\.\d+)?))',
    re.I,
)
_CURRENCY_PRICE_RE = re.compile(
    r"(?:[$€£₹]|USD|EUR|GBP|CAD|AUD)\s*(\d[\d,]*(?:\.\d{1,2})?)",
    re.I,
)
_UNAVAILABLE_PHRASE_RE = re.compile(
    r"\b(?:currently unavailable|out of stock|sold out|temporarily out of stock|unavailable online)\b",
    re.I,
)
_NON_PDP_PRICE_TOKENS = (
    "recommend",
    "you-may-also",
    "also-bought",
    "also-viewed",
    "recently-viewed",
    "similar-product",
    "similar-item",
    "cross-sell",
    "upsell",
    "related-product",
    "customers-also",
    "carousel",
)


def _clean_brand_text(val: Any) -> str | None:
    if isinstance(val, dict):
        val = val.get("name") or val.get("label") or val.get("brand")
    if val is None:
        return None
    txt = re.sub(r"\s+", " ", str(val)).strip()
    if not txt or len(txt) > 60 or txt.lower() in _PLACEHOLDER_BRANDS:
        return None
    return txt


def _parse_positive_price(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val) if val > 0 else None
    text = str(val).strip()
    if not text:
        return None
    m = _PRICE_POSITIVE_NUM_RE.search(text)
    if not m:
        return None
    try:
        parsed = float(m.group(0).replace(",", ""))
        return parsed if parsed > 0 else None
    except ValueError:
        return None


def _in_chrome_or_rec(tag: Tag) -> bool:
    for anc in [tag, *tag.parents]:
        if not isinstance(anc, Tag) or anc.name in {"body", "html", "[document]"}:
            break
        if anc.name in {"header", "nav", "footer"}:
            return True
        blob = " ".join(
            [
                str(anc.get("id") or ""),
                " ".join(anc.get("class", [])),
                str(anc.get("data-testid") or ""),
                str(anc.get("aria-label") or ""),
            ]
        ).lower()
        if any(tok in blob for tok in _NON_PDP_PRICE_TOKENS):
            return True
    return False


def extract_pdp_price_status(page: ParsedPage) -> tuple[bool, bool, str]:
    """
    Detect whether a loaded PDP has a valid numeric price (> 0) and/or is explicitly out of stock.

    Returns (has_price, explicitly_unavailable, detail).
    """
    has_price = False
    detail = ""
    avail_values: list[str] = []

    # 1. JSON-LD Product/ProductGroup offers (price, lowPrice, highPrice, priceSpecification)
    for script in page.soup.find_all("script", type=re.compile(r"ld\+json", re.I)):
        try:
            payload = json.loads(script.string or "")
        except json.JSONDecodeError:
            continue
        stack: list[Any] = [payload]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
            elif isinstance(node, dict):
                t_val = node.get("@type")
                types = [str(x).lower() for x in (t_val if isinstance(t_val, list) else [t_val])]
                if "product" in types or "productgroup" in types:
                    offers = node.get("offers")
                    offer_list = offers if isinstance(offers, list) else ([offers] if isinstance(offers, dict) else [])
                    for off in offer_list:
                        if not isinstance(off, dict):
                            continue
                        if off.get("availability"):
                            avail_values.append(str(off["availability"]).lower())
                        price_spec = off.get("priceSpecification")
                        spec_price = price_spec.get("price") if isinstance(price_spec, dict) else None
                        for cand in (off.get("price"), off.get("lowPrice"), off.get("highPrice"), spec_price):
                            if _parse_positive_price(cand) is not None:
                                has_price = True
                                detail = "json_ld_offer_price"
                                break
                for v in node.values():
                    if isinstance(v, (dict, list)):
                        stack.append(v)

    has_in_stock = any(
        tok in a for a in avail_values for tok in ("instock", "preorder", "limitedavailability", "backorder")
    )
    has_out_of_stock = any(
        tok in a for a in avail_values for tok in ("outofstock", "soldout", "discontinued")
    )
    explicitly_unavailable = has_out_of_stock and not has_in_stock

    if has_price:
        return True, explicitly_unavailable, detail

    # 2. Meta tags
    for meta_key in ("product:price:amount", "og:price:amount"):
        if _parse_positive_price(page.meta_tags.get(meta_key)) is not None:
            return True, explicitly_unavailable, f"meta:{meta_key}"
    tw1 = page.meta_tags.get("twitter:data1")
    if tw1 and _CURRENCY_PRICE_RE.search(tw1):
        return True, explicitly_unavailable, "meta:twitter:data1"

    # 3. DOM price elements outside global chrome & recommendation widgets
    for el in page.soup.select(
        "[itemprop='price'], [data-testid*='price' i], [data-auto-id*='price' i], "
        ".product-price, .price-item--regular, .price, [class*='product-price' i], [class*='price-value' i]"
    ):
        if _in_chrome_or_rec(el):
            continue
        raw_p = el.get("content") or el.get_text(" ", strip=True)
        if _parse_positive_price(raw_p) is not None:
            return True, explicitly_unavailable, "dom_price"

    # 4. Inline <script> JSON price fields
    for sc in page.soup.find_all("script"):
        if "ld+json" in str(sc.get("type") or "").lower():
            continue
        raw = (sc.string or "").strip()
        if not raw or len(raw) > 500_000:
            continue
        for m in _SCRIPT_PRICE_RE.finditer(raw):
            cand = m.group(1) or m.group(2)
            if _parse_positive_price(cand) is not None:
                return True, explicitly_unavailable, "script_json_price"

    # 5. Currency-prefixed price text inside <main> (or <body> when no <main> landmark exists)
    main_el = page.soup.select_one("main, #main, #MainContent, [role='main']") or page.soup.body
    if main_el is not None:
        for el in main_el.find_all(["span", "div", "p", "strong", "b"]):
            if el.find(["div", "section", "article"]):
                continue
            if _in_chrome_or_rec(el):
                continue
            txt = el.get_text(" ", strip=True)
            if len(txt) <= 40 and _CURRENCY_PRICE_RE.search(txt):
                return True, explicitly_unavailable, "main_currency_price"

    # Check visible unavailable / sold-out banners when no price exists
    if not explicitly_unavailable:
        probe_root = main_el or page.soup.body
        probe_txt = re.sub(r"\s+", " ", (probe_root.get_text(" ", strip=True) if probe_root else ""))[:2500]
        if _UNAVAILABLE_PHRASE_RE.search(probe_txt):
            explicitly_unavailable = True

    return False, explicitly_unavailable, "no_price_found"


def extract_pdp_brand(
    page: ParsedPage,
    *,
    product_name: str | None = None,
    url: str = "",
    known_brands: list[str] | None = None,
) -> str | None:
    """Extract seller-free brand name from JSON-LD, meta tags, spec table, DOM, or title."""
    eff_name = product_name
    if not eff_name:
        h1_el = page.soup.find("h1")
        eff_name = (h1_el.get_text(" ", strip=True) if h1_el else None) or page.title
    return resolve_product_brand(
        None,
        product_name=eff_name,
        page=page,
        url=url or page.url,
        known_brands=known_brands,
        seller_names=getattr(page, "seller_names", None),
    )


def extract_pdp_product_type(page: ParsedPage) -> str | None:
    """Extract product type / category hint from JSON-LD or breadcrumbs on a loaded PDP."""
    parts: list[str] = []
    for script in page.soup.find_all("script", type=re.compile(r"ld\+json", re.I)):
        try:
            payload = json.loads(script.string or "")
        except json.JSONDecodeError:
            continue
        stack = [payload]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
            elif isinstance(node, dict):
                if str(node.get("@type") or "").lower() == "product" and node.get("category"):
                    parts.append(str(node["category"]).strip())
                for v in node.values():
                    if isinstance(v, (dict, list)):
                        stack.append(v)
    if page.breadcrumbs:
        parts.extend(page.breadcrumbs)
    joined = " · ".join(dict.fromkeys(p for p in parts if p))
    return joined or None


def extract_swatch_product_ids(
    soup: BeautifulSoup,
    page_url: str,
    own_product_id: str,
    classifier: PdpClassifier,
) -> set[str]:
    """Detect sibling colour-variant product IDs linked in swatch controls on the PDP."""
    swatches: set[str] = set()
    containers = soup.select(
        "[data-testid*='swatch' i], [data-testid*='colour' i], [data-testid*='color' i], "
        "[class*='swatch' i], [class*='colour' i], [class*='color-selector' i]"
    )
    for box in containers:
        for a in box.find_all("a", href=True):
            norm = classifier.normalize_url(a["href"])
            if not norm:
                continue
            pid = extract_product_id(norm, a).lower()
            if pid and pid != own_product_id.lower():
                swatches.add(pid)
    return swatches


def _has_product_details(page: ParsedPage) -> bool:
    dd = page.dark_data or {}
    if (dd.get("description_text") or "").strip():
        return True
    if dd.get("product_bullets") or dd.get("accordions"):
        return True
    if page.specifications or page.kv_pairs or page.composition:
        return True
    if page.measurements or page.fit_and_sizing_notes:
        return True
    for sc in page.soup.find_all("script", type=re.compile(r"ld\+json", re.I)):
        try:
            data = json.loads(sc.string or "")
        except json.JSONDecodeError:
            continue
        txt = json.dumps(data)
        if '"Product"' in txt and ('"description"' in txt or '"offers"' in txt or '"sku"' in txt):
            return True
    return False


def verify_pdp_page_loads(
    candidate: CatalogListItem,
    category_url: str,
    classifier: PdpClassifier,
    fetch_client: FetchClientProtocol,
    run_id: str,
    *,
    require_price: bool = True,
) -> tuple[bool, str, str, ParsedPage | None, FetchResult | None]:
    """Verify Rule 5e on a candidate PDP via the active fetcher."""
    res = fetch_client.fetch_url(candidate.url, run_id=run_id)
    if not res.ok or not res.html_content:
        code = res.upstream_status_code or res.http_status
        return (
            False,
            "5e_page_load",
            f"Fetch failed ({res.agent_result}, status={code or '-'})",
            None,
            res,
        )

    if res.upstream_status_code in {404, 410} or (res.upstream_status_code and res.upstream_status_code >= 500):
        return False, "5e_page_load", f"Upstream HTTP {res.upstream_status_code}", None, res

    final_url = res.final_url or candidate.url
    exp_parsed = urlparse(category_url)
    act_parsed = urlparse(final_url)
    if act_parsed.netloc and _registrable_host(act_parsed.netloc) != _registrable_host(exp_parsed.netloc):
        return False, "5e_page_load", f"Wrong store host ({act_parsed.netloc})", None, res

    exp_locale = _extract_locale_prefix(exp_parsed.path)
    act_locale = _extract_locale_prefix(act_parsed.path)
    if exp_locale and act_locale and exp_locale != act_locale:
        return False, "5e_page_load", f"Wrong country store locale ({act_locale} != {exp_locale})", None, res

    act_path_key = (act_parsed.path or "/").rstrip("/").lower() or "/"
    if act_path_key == "/" or act_path_key == classifier.base_path or any(tok in act_path_key for tok in ("/search", "/not-found", "/404")):
        return False, "5e_page_load", f"Redirected off PDP to {act_parsed.path}", None, res

    cand_norm = classifier.normalize_url(candidate.url) or candidate.url
    final_norm = classifier.normalize_url(final_url) or final_url
    cand_url_pid = extract_product_id(cand_norm)
    final_pid = extract_product_id(final_norm)
    # Guard against redirects to a completely different product ID (compare URL IDs when redirected).
    if (
        final_norm != cand_norm
        and re.search(r"\d", cand_url_pid)
        and re.search(r"\d", final_pid)
        and final_pid.lower() != cand_url_pid.lower()
    ):
        return False, "5e_page_load", f"Redirected to different product ID ({final_pid} != {cand_url_pid})", None, res

    page = parse_html_page(final_norm, res.html_content)
    head_title = (page.title or "").strip()
    h1_el = page.soup.find("h1")
    h1_txt = h1_el.get_text(" ", strip=True) if h1_el else ""
    body_sample = re.sub(r"\s+", " ", (page.soup.body.get_text(" ", strip=True) if page.soup.body else ""))[:1800]
    probe_txt = f"{head_title} | {h1_txt} | {body_sample}"
    for pat in _ERROR_PAGE_PATTERNS:
        m = pat.search(probe_txt)
        if m:
            return False, "5e_page_load", f"Error or discontinued page ('{m.group(0)}')", page, res

    if not _has_product_details(page):
        return False, "5e_page_load", "Missing PDP description and product details", page, res

    if require_price:
        has_price, explicitly_unavail, _ = extract_pdp_price_status(page)
        if not has_price:
            return (
                False,
                "5e_no_price",
                "Out of stock / no price on PDP"
                if explicitly_unavail
                else "No price on PDP (unavailable)",
                page,
                res,
            )

    return True, "", "ok", page, res


def _segment_candidate_order(target_rank: int, seg_start: int, seg_end: int) -> list[int]:
    if seg_start > seg_end:
        return []
    clamped = max(seg_start, min(target_rank, seg_end))
    return list(range(clamped, seg_end + 1)) + list(range(seg_start, clamped))


def _record_verified_fetch(
    run_ctx: RunContext,
    url: str,
    fetch_res: FetchResult,
) -> None:
    if not fetch_res.ok or fetch_res.html_content is None:
        return
    run_ctx.ensure_dirs()
    rel_path = _save_html(run_ctx, url, fetch_res.html_content, compress=False)
    manifest_rec = FetchManifestRecord(
        url=url,
        ok=True,
        agent_result=fetch_res.agent_result,
        strategy=fetch_res.strategy,
        attempts=fetch_res.attempts,
        http_status=fetch_res.http_status,
        upstream_status_code=fetch_res.upstream_status_code,
        final_url=fetch_res.final_url,
        service=fetch_res.service,
        tat_ms=fetch_res.tat_ms,
        fetched_ip=fetch_res.fetched_ip,
        content_length=fetch_res.content_length or len(fetch_res.html_content),
        content_encoding=fetch_res.content_encoding,
        truncated=fetch_res.truncated,
        permanent_failure=False,
        html_path=rel_path,
        error=None,
        timestamp=datetime.now(timezone.utc).isoformat(),
    )
    with run_ctx.fetch_manifest_path.open("a", encoding="utf-8") as mf:
        mf.write(manifest_rec.model_dump_json() + "\n")


def select_eligible_25(
    *,
    catalog_items: list[CatalogListItem],
    sponsored_items: list[CatalogListItem],
    raw_items_count: int,
    duplicates_removed: int,
    listing_filters: list[ListingFilterFacet],
    category_url: str,
    resolved_sorted_url: str,
    sort_source: Any,
    classifier: PdpClassifier,
    settings: DiscoverySettings,
    run_ctx: RunContext,
    pdp_verifier_client: FetchClientProtocol | None = None,
    on_event: Callable[[str], None] | None = None,
    non_core_by_rank: dict[int, tuple[str, str]] | None = None,
    category_pollution: CategoryPollutionSummary | None = None,
) -> tuple[list[SampledProductMeta], SamplingAuditReport]:
    """
    Execute Rules 4, 5 (5a-5e), and 6 around the unchanged sampler formula.
    Returns (sampled_products_meta, sampling_audit_report).
    """
    def _emit(msg: str) -> None:
        if on_event is not None:
            on_event(msg)

    n_unique = len(catalog_items)
    cutoff_c = (int(round(settings.best_seller_ratio * 100)) * n_unique) // 100
    slots = compute_target_ranks(
        n_unique,
        sample_size=settings.sample_size,
        best_seller_pct=int(round(settings.best_seller_ratio * 100)),
        best_seller_count=settings.best_seller_count,
        long_tail_count=settings.long_tail_count,
    )

    known_brands = build_known_brands_index(
        [it.brand_raw for it in catalog_items]
        + extract_dynamic_brands(listing_filters, settings.brand_subline_suffixes),
        settings.brand_subline_suffixes,
    )
    dynamic_colours = extract_dynamic_colours(listing_filters)
    by_rank: dict[int, CatalogListItem] = {it.rank: it for it in catalog_items}

    skips: list[SamplingSkipRecord] = [
        SamplingSkipRecord(
            url=sp.url,
            product_id=sp.product_id,
            rule="5d_sponsored",
            reason="Sponsored or ad tile excluded from organic catalog",
        )
        for sp in sponsored_items
    ]
    picks: list[SamplingPickRecord] = []
    sampled: list[SampledProductMeta] = []

    picked_ids: set[str] = set()
    picked_swatch_ids: set[str] = set()
    picked_style_keys: set[str] = set()
    picked_model_codes: set[tuple[str, str]] = set()
    picked_brand_token_sets: dict[str, list[set[str]]] = {}
    brand_counts: Counter[str] = Counter()
    verify_cache: dict[str, tuple[bool, str, str, ParsedPage | None, FetchResult | None]] = {}

    def _is_duplicate_variant(
        brand_key: str | None,
        style_key: str,
        model_code: str | None,
    ) -> str | None:
        if style_key in picked_style_keys:
            return f"Repeated style key '{style_key}' in another colour/size"
        b_norm = (brand_key or "").lower()
        if model_code and (b_norm, model_code) in picked_model_codes:
            return f"Repeated model code '{model_code}' for brand '{b_norm or 'unknown'}'"
        if b_norm:
            cand_toks = set(style_key.split())
            for prev_toks in picked_brand_token_sets.get(b_norm, []):
                if _is_near_duplicate_model(cand_toks, prev_toks):
                    return f"Near-duplicate model title for brand '{b_norm}'"
        return None

    can_verify_live = pdp_verifier_client is not None and settings.enforce_page_load_check
    effective_require_price = bool(getattr(settings, "require_pdp_price", True))
    consecutive_no_price_only = 0
    consecutive_5e_failures = 0
    aborted_5e = False

    for slot in slots:
        if aborted_5e:
            break
        if slot.segment == "Best seller" and n_unique > settings.sample_size:
            seg_start, seg_end = 1, max(1, cutoff_c)
        elif slot.segment == "Long tail" and n_unique > settings.sample_size and cutoff_c < n_unique:
            seg_start, seg_end = cutoff_c + 1, n_unique
        else:
            seg_start, seg_end = 1, n_unique

        order = _segment_candidate_order(slot.rank, seg_start, seg_end)
        chosen: tuple[CatalogListItem, str | None, str, str | None, str | None, str | None, bool, ParsedPage | None, FetchResult | None] | None = None

        # Strict brand cap across the ENTIRE catalog BEFORE relaxing for mono-brand stores (#7)
        has_other_segment = seg_start > 1 or seg_end < n_unique
        search_passes: list[tuple[list[int], bool, bool]] = [(order, False, False)]
        if has_other_segment:
            full_order = list(range(seg_end + 1, n_unique + 1)) + list(range(1, seg_start))
            search_passes.append((full_order, False, False))
            search_passes.append((order, True, True))
            search_passes.append((full_order, True, False))
        else:
            search_passes.append((order, True, True))

        for pass_order, relax_brand_cap, log_relax in search_passes:
            if log_relax:
                _emit(
                    f"Slot #{slot.sample_index} ({slot.segment}): relaxing max {settings.max_per_brand}/brand cap after scanning full catalog"
                )
            for cand_rank in pass_order:
                cand = by_rank.get(cand_rank)
                if cand is None:
                    continue
                pid_low = cand.product_id.lower()
                if pid_low in picked_ids:
                    continue

                if cand.sponsored:
                    skips.append(
                        SamplingSkipRecord(
                            target_sample_index=slot.sample_index,
                            target_rank=slot.rank,
                            skipped_rank=cand.rank,
                            product_id=cand.product_id,
                            url=cand.url,
                            rule="5d_sponsored",
                            reason="Sponsored tile",
                        )
                    )
                    continue

                if pid_low in picked_swatch_ids:
                    skips.append(
                        SamplingSkipRecord(
                            target_sample_index=slot.sample_index,
                            target_rank=slot.rank,
                            skipped_rank=cand.rank,
                            product_id=cand.product_id,
                            url=cand.url,
                            rule="5b_duplicate_style",
                            reason="Sibling colourway linked from already-picked PDP swatch",
                        )
                    )
                    continue

                resolved_pre_brand = resolve_product_brand(
                    cand.brand_raw,
                    product_name=cand.title,
                    url=cand.url,
                    known_brands=known_brands,
                )
                brand_was_inferred = not (cand.brand_raw and cand.brand_raw.strip()) and bool(resolved_pre_brand)
                b_canon = canonicalize_brand(
                    resolved_pre_brand, known_brands, settings.brand_subline_suffixes
                )
                if not relax_brand_cap and b_canon and brand_counts[b_canon] >= settings.max_per_brand:
                    label_prefix = "Inferred brand" if brand_was_inferred else "Brand"
                    skips.append(
                        SamplingSkipRecord(
                            target_sample_index=slot.sample_index,
                            target_rank=slot.rank,
                            skipped_rank=cand.rank,
                            product_id=cand.product_id,
                            url=cand.url,
                            rule="5a_brand_cap",
                            reason=f"{label_prefix} '{b_canon}' already has {brand_counts[b_canon]}/{settings.max_per_brand} picks",
                        )
                    )
                    continue

                if not relax_brand_cap and not b_canon:
                    capped_brands = {
                        b
                        for b, cnt in brand_counts.items()
                        if cnt >= settings.max_per_brand and len(b) >= 3
                    }
                    if capped_brands:
                        inferred_capped = _infer_capped_brand_from_text(
                            cand.title, cand.url, capped_brands
                        )
                        if inferred_capped:
                            skips.append(
                                SamplingSkipRecord(
                                    target_sample_index=slot.sample_index,
                                    target_rank=slot.rank,
                                    skipped_rank=cand.rank,
                                    product_id=cand.product_id,
                                    url=cand.url,
                                    rule="5a_brand_cap",
                                    reason=f"Inferred brand '{inferred_capped}' already has {brand_counts[inferred_capped]}/{settings.max_per_brand} picks",
                                )
                            )
                            continue

                listing_s_key = normalize_style_key(cand.title, cand.url, b_canon, dynamic_colours)
                listing_m_code = _extract_model_code(cand.title, b_canon, url=cand.url)
                dup_reason = _is_duplicate_variant(b_canon, listing_s_key, listing_m_code)
                if dup_reason:
                    skips.append(
                        SamplingSkipRecord(
                            target_sample_index=slot.sample_index,
                            target_rank=slot.rank,
                            skipped_rank=cand.rank,
                            product_id=cand.product_id,
                            url=cand.url,
                            rule="5b_duplicate_style",
                            reason=dup_reason,
                        )
                    )
                    continue
                s_key = listing_s_key
                m_code = listing_m_code

                if non_core_by_rank and cand.rank in non_core_by_rank:
                    nc_type, nc_reason = non_core_by_rank[cand.rank]
                    skips.append(
                        SamplingSkipRecord(
                            target_sample_index=slot.sample_index,
                            target_rank=slot.rank,
                            skipped_rank=cand.rank,
                            product_id=cand.product_id,
                            url=cand.url,
                            rule="5c_non_core_product_type",
                            reason=f"Non-core product ({nc_type}): {nc_reason}",
                        )
                    )
                    continue

                if not matches_core_product_type([cand.title, cand.url], settings.core_product_types):
                    skips.append(
                        SamplingSkipRecord(
                            target_sample_index=slot.sample_index,
                            target_rank=slot.rank,
                            skipped_rank=cand.rank,
                            product_id=cand.product_id,
                            url=cand.url,
                            rule="5c_non_core_product_type",
                            reason=f"Title/URL does not match core product types {settings.core_product_types}",
                        )
                    )
                    continue

                parsed_page: ParsedPage | None = None
                fetch_res: FetchResult | None = None
                pdp_type: str | None = None
                raw_brand_final = cand.brand_raw

                if can_verify_live and pdp_verifier_client is not None:
                    was_cached = cand.url in verify_cache
                    if not was_cached:
                        _emit(
                            f"Verifying candidate PDP for slot #{slot.sample_index} (rank #{cand.rank})..."
                        )
                        verify_cache[cand.url] = verify_pdp_page_loads(
                            cand,
                            category_url,
                            classifier,
                            pdp_verifier_client,
                            run_ctx.run_id,
                            require_price=effective_require_price,
                        )
                    ok_5e, rule_5e, reason_5e, parsed_page, fetch_res = verify_cache[cand.url]
                    if ok_5e:
                        consecutive_5e_failures = 0
                        consecutive_no_price_only = 0
                    else:
                        skips.append(
                            SamplingSkipRecord(
                                target_sample_index=slot.sample_index,
                                target_rank=slot.rank,
                                skipped_rank=cand.rank,
                                product_id=cand.product_id,
                                url=cand.url,
                                rule=rule_5e,
                                reason=reason_5e,
                            )
                        )
                        if not was_cached:
                            if rule_5e == "5e_no_price" and "Out of stock" not in reason_5e and len(sampled) == 0:
                                consecutive_no_price_only += 1
                                if consecutive_no_price_only >= 8:
                                    _emit(
                                        "Relaxing PDP price requirement after 8 consecutive no-price pages with 0 picks."
                                    )
                                    effective_require_price = False
                                    for cached_u in [
                                        u for u, entry in verify_cache.items() if entry[1] == "5e_no_price" and "Out of stock" not in entry[2]
                                    ]:
                                        verify_cache.pop(cached_u, None)
                                    continue
                            elif rule_5e != "5e_no_price":
                                consecutive_5e_failures += 1
                                if consecutive_5e_failures >= 15 and len(sampled) == 0:
                                    _emit(
                                        "Stopping live PDP verification after 15 consecutive page-load failures with 0 eligible products."
                                    )
                                    aborted_5e = True
                                    break
                        continue

                    if parsed_page is not None:
                        h1_el = parsed_page.soup.find("h1")
                        pdp_title_raw = (h1_el.get_text(" ", strip=True) if h1_el else None) or cand.title
                        pdp_title = strip_site_suffix(pdp_title_raw, url=cand.url) or cand.title
                        pdp_brand = extract_pdp_brand(
                            parsed_page,
                            product_name=pdp_title,
                            url=cand.url,
                            known_brands=known_brands,
                        )
                        if pdp_brand:
                            raw_brand_final = pdp_brand
                            pdp_b_norm = _strip_subline_suffixes(
                                pdp_brand, settings.brand_subline_suffixes
                            ).lower()
                            if pdp_b_norm and pdp_b_norm not in known_brands:
                                known_brands = sorted([*known_brands, pdp_b_norm], key=len)
                            b_canon = canonicalize_brand(
                                pdp_brand, known_brands, settings.brand_subline_suffixes
                            )
                        if not relax_brand_cap and b_canon and brand_counts[b_canon] >= settings.max_per_brand:
                            skips.append(
                                SamplingSkipRecord(
                                    target_sample_index=slot.sample_index,
                                    target_rank=slot.rank,
                                    skipped_rank=cand.rank,
                                    product_id=cand.product_id,
                                    url=cand.url,
                                    rule="5a_brand_cap",
                                    reason=f"PDP brand '{b_canon}' already has {brand_counts[b_canon]}/{settings.max_per_brand} picks",
                                )
                            )
                            continue

                        s_key = normalize_style_key(pdp_title, cand.url, b_canon, dynamic_colours)
                        m_code = _extract_model_code(pdp_title, b_canon, url=cand.url) or listing_m_code
                        pdp_dup_reason = _is_duplicate_variant(b_canon, s_key, m_code)
                        if pdp_dup_reason:
                            skips.append(
                                SamplingSkipRecord(
                                    target_sample_index=slot.sample_index,
                                    target_rank=slot.rank,
                                    skipped_rank=cand.rank,
                                    product_id=cand.product_id,
                                    url=cand.url,
                                    rule="5b_duplicate_style",
                                    reason=f"PDP {pdp_dup_reason}",
                                )
                            )
                            continue

                        pdp_type = extract_pdp_product_type(parsed_page)
                        if not matches_core_product_type(
                            [pdp_title, cand.title, pdp_type, cand.url],
                            settings.core_product_types,
                        ):
                            skips.append(
                                SamplingSkipRecord(
                                    target_sample_index=slot.sample_index,
                                    target_rank=slot.rank,
                                    skipped_rank=cand.rank,
                                    product_id=cand.product_id,
                                    url=cand.url,
                                    rule="5c_non_core_product_type",
                                    reason=f"PDP type ({pdp_type or '-'}) does not match core types {settings.core_product_types}",
                                )
                            )
                            continue

                chosen = (cand, b_canon, s_key, listing_s_key, m_code, pdp_type, relax_brand_cap, parsed_page, fetch_res)
                break
            if chosen is not None or aborted_5e:
                break

        if chosen is None:
            _emit(f"Warning: no eligible product left in {slot.segment} for target rank #{slot.rank}")
            continue

        cand, b_canon, s_key, listing_s_key, m_code, pdp_type, relaxed_flag, parsed_page, fetch_res = chosen
        picked_ids.add(cand.product_id.lower())
        picked_style_keys.add(s_key)
        if listing_s_key:
            picked_style_keys.add(listing_s_key)
        if m_code:
            picked_model_codes.add(((b_canon or "").lower(), m_code))
        if b_canon:
            brand_counts[b_canon] += 1
            b_low = b_canon.lower()
            picked_brand_token_sets.setdefault(b_low, []).append(set(s_key.split()))
            if listing_s_key and listing_s_key != s_key:
                picked_brand_token_sets[b_low].append(set(listing_s_key.split()))
        if parsed_page is not None:
            picked_swatch_ids.update(
                extract_swatch_product_ids(
                    parsed_page.soup,
                    fetch_res.final_url or cand.url if fetch_res else cand.url,
                    cand.product_id,
                    classifier,
                )
            )
        if fetch_res is not None and fetch_res.ok and fetch_res.html_content:
            _record_verified_fetch(run_ctx, cand.url, fetch_res)

        if cand.rank != slot.rank:
            _emit(
                f"Sample #{slot.sample_index} ({slot.segment}): target #{slot.rank} -> picked #{cand.rank} ({cand.title or cand.product_id})"
            )

        picks.append(
            SamplingPickRecord(
                sample_index=slot.sample_index,
                target_rank=slot.rank,
                picked_rank=cand.rank,
                segment=slot.segment,
                product_id=cand.product_id,
                url=cand.url,
                brand_raw=cand.brand_raw,
                brand_canonical=b_canon,
                style_key=s_key,
                product_type=pdp_type,
                brand_cap_relaxed=relaxed_flag,
            )
        )
        sampled.append(
            SampledProductMeta(
                sample_index=slot.sample_index,
                rank=cand.rank,
                target_rank=slot.rank,
                segment=slot.segment,
                url=cand.url,
                product_id=cand.product_id,
                brand_canonical=b_canon,
                style_key=s_key,
                listing_page=cand.listing_page,
                position_on_page=cand.position_on_page,
                listing_title=cand.title,
                listing_price=cand.price,
                listing_review_count=cand.review_count,
                total_catalog_products=n_unique,
                discovery_strategy=settings.full_list_capture and "full_list" or "page_jump",
            )
        )

    report = SamplingAuditReport(
        captured_at=datetime.now(timezone.utc).isoformat(),
        category_url=category_url,
        resolved_sorted_url=resolved_sorted_url,
        sort_source=sort_source,
        core_product_types=list(settings.core_product_types),
        max_per_brand=settings.max_per_brand,
        raw_items_crawled=raw_items_count,
        duplicates_removed_by_product_id=duplicates_removed,
        n=n_unique,
        c=cutoff_c,
        targets=slots,
        picks=picks,
        skips=skips,
        category_pollution=category_pollution,
    )
    return sampled, report
