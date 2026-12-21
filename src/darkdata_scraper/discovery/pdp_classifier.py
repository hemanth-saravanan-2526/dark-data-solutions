"""URL normalization and strict PDP-only classification rules."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from bs4 import Tag

from darkdata_scraper.config import DiscoverySettings

_STATIC_EXTENSIONS = (
    ".js",
    ".json",
    ".css",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".svg",
    ".pdf",
    ".xml",
    ".ico",
    ".woff",
    ".woff2",
)
_TEMPLATE_TOKENS = ("${", "{{", "}}", "%7b%7b", "%24%7b")
_LOCALE_PREFIX_RE = re.compile(r"^/([a-z]{2}(?:-[a-z]{2})?)(?:/|$)", re.I)
_COLLECTION_PRODUCT_RE = re.compile(r"^(/collections/[^/]+)(/products/[^/?#]+)$", re.I)
_PAGINATION_QUERY_KEYS = frozenset(
    {"page", "p", "pg", "cp", "currentpage", "pagenumber", "page_number", "start", "offset", "cursor"}
)
_PAGINATION_CONTAINER_TOKENS = ("pagination", "pager", "loadmore", "load-more")
_ISO_LANGS = frozenset(
    {
        "ar", "bg", "cs", "da", "de", "el", "en", "es", "fi", "fr", "he", "hu",
        "id", "it", "ja", "ko", "ms", "nl", "no", "pl", "pt", "ro", "ru", "sv",
        "th", "tr", "uk", "vi", "zh",
    }
)
_ISO_REGIONS = frozenset(
    {
        "ae", "ap", "ar", "at", "au", "be", "br", "ca", "ch", "cl", "cn", "co",
        "cz", "de", "dk", "es", "eu", "fi", "fr", "gb", "gr", "hk", "hu", "id",
        "ie", "il", "in", "it", "jp", "kr", "mx", "my", "nl", "no", "nz", "ph",
        "pl", "pt", "ro", "row", "ru", "sa", "se", "sg", "th", "tr", "tw", "uk",
        "us", "vn", "za",
    }
)


def _registrable_host(netloc: str) -> str:
    host = netloc.split(":")[0].lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def _extract_locale_prefix(path: str) -> str | None:
    match = _LOCALE_PREFIX_RE.match(path)
    if not match:
        return None
    token = match.group(1).lower()
    if "-" in token:
        lang, region = token.split("-", 1)
        if lang in _ISO_LANGS and region in _ISO_REGIONS:
            return token
        return None
    if token in {"en", "de", "fr", "es", "it", "nl", "uk", "us"}:
        return token
    return None


def _normalized_path_key(path: str) -> str:
    cleaned = (path or "/").rstrip("/").lower()
    return cleaned or "/"


def _is_pagination_anchor(anchor_tag: Tag | None) -> str | None:
    if anchor_tag is None:
        return None
    rels = [str(r).lower() for r in (anchor_tag.get("rel") or [])]
    if "next" in rels or "prev" in rels:
        return "pagination_link"
    for parent in anchor_tag.find_parents(["nav", "div", "section", "ul", "ol"]):
        blob = " ".join(
            [
                " ".join(parent.get("class", [])),
                str(parent.get("id") or ""),
                str(parent.get("aria-label") or ""),
                str(parent.get("data-testid") or ""),
                str(parent.get("data-test-id") or ""),
                str(parent.get("data-auto-id") or ""),
            ]
        ).lower()
        if any(tok in blob for tok in _PAGINATION_CONTAINER_TOKENS):
            return "pagination_container"
    return None


_CARD_PRICE_RE = re.compile(
    r"(?:[$€£₹]\s*\d[\d.,]*|(?<![-\d.])\d[\d.,]*\s*[$€£₹](?!\s*\d)|\d+[.,]\d{2})"
)
_PATH_PAGINATION_SUFFIX_RE = re.compile(
    r"^/(?:\d+|(?:page|p|pg|pagina|seite)[/-]?\d+)$",
    re.I,
)


class PdpClassifier:
    """Normalizes candidate links and filters strictly to Product Detail Page URLs."""

    def __init__(self, base_url: str, settings: DiscoverySettings) -> None:
        self.base_url = base_url
        parsed_base = urlparse(base_url)
        self.base_host = _registrable_host(parsed_base.netloc)
        self.base_path = _normalized_path_key(parsed_base.path)
        self.base_locale = _extract_locale_prefix(parsed_base.path)
        self.settings = settings
        self.positive_res = [re.compile(p, re.I) for p in settings.positive_pdp_patterns]
        self.negative_res = [re.compile(p, re.I) for p in settings.negative_path_patterns]
        self.tracking_params = {p.lower() for p in settings.tracking_query_params}
        self.variant_params = {p.lower() for p in settings.variant_query_params}

    def normalize_url(self, raw_href: str) -> str | None:
        """Resolve relative href, strip tracking/variant params, and canonicalize collection paths."""
        if not raw_href:
            return None
        stripped = raw_href.strip()
        if not stripped or stripped.startswith(("#", "javascript:", "mailto:", "tel:")):
            return None

        lowered = stripped.lower()
        if any(tok in lowered for tok in _TEMPLATE_TOKENS):
            return None

        joined = urljoin(self.base_url, stripped)
        parsed = urlparse(joined)
        if parsed.scheme not in {"http", "https"}:
            return None

        path = parsed.path or "/"
        # Canonicalize Shopify collection-scoped product URLs to /products/<slug>
        coll_match = _COLLECTION_PRODUCT_RE.match(path)
        if coll_match:
            path = coll_match.group(2)

        # Normalize trailing slash for non-root paths
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/")

        query_dict = parse_qs(parsed.query, keep_blank_values=False)
        filtered_query: dict[str, list[str]] = {}
        for key, vals in query_dict.items():
            k_low = key.lower()
            if k_low in self.tracking_params or k_low.startswith("utm_"):
                continue
            if self.settings.collapse_variants and k_low in self.variant_params:
                continue
            filtered_query[key] = vals

        clean_query = urlencode(sorted(filtered_query.items()), doseq=True)
        return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), path, "", clean_query, ""))

    def classify(
        self,
        raw_href: str,
        anchor_tag: Tag | None = None,
        from_json_ld: bool = False,
    ) -> tuple[bool, str | None, str]:
        """
        Return (is_pdp, normalized_url, reason).
        """
        if not raw_href or not raw_href.strip():
            return False, None, "empty_href"
        if any(tok in raw_href.lower() for tok in _TEMPLATE_TOKENS):
            return False, None, "template_placeholder"

        normalized = self.normalize_url(raw_href)
        if normalized is None:
            return False, None, "invalid_or_non_http_url"

        parsed = urlparse(normalized)
        if _registrable_host(parsed.netloc) != self.base_host:
            return False, normalized, "off_domain"

        path_low = parsed.path.lower()
        if any(path_low.endswith(ext) for ext in _STATIC_EXTENSIONS):
            return False, normalized, "static_or_asset_extension"

        if not self.settings.allow_cross_locale:
            cand_locale = _extract_locale_prefix(parsed.path)
            if cand_locale and cand_locale != self.base_locale:
                return False, normalized, f"cross_locale:{cand_locale}"

        if _normalized_path_key(parsed.path) == self.base_path:
            return False, normalized, "same_listing_path"

        cand_path_key = _normalized_path_key(parsed.path)
        if self.base_path != "/" and cand_path_key.startswith(self.base_path + "/"):
            tail = cand_path_key[len(self.base_path) :]
            if _PATH_PAGINATION_SUFFIX_RE.match(tail):
                return False, normalized, "pagination_path_segment"

        query_keys = {k.lower() for k in parse_qs(parsed.query, keep_blank_values=True)}
        if query_keys & _PAGINATION_QUERY_KEYS:
            return False, normalized, "pagination_query_param"

        pag_reason = _is_pagination_anchor(anchor_tag)
        if pag_reason is not None:
            return False, normalized, pag_reason

        for neg_re in self.negative_res:
            if neg_re.search(parsed.path):
                return False, normalized, f"negative_pattern:{neg_re.pattern}"

        if any(pos_re.search(parsed.path) for pos_re in self.positive_res):
            return True, normalized, "positive_pdp_pattern"

        # Fallback DOM context scoring for custom flat-slug or unknown URL structures
        score = 0
        if from_json_ld:
            score += 5
        if anchor_tag is not None:
            if anchor_tag.find_parent(["nav", "header", "footer"]):
                score -= 4
            card = anchor_tag.find_parent(["article", "li"])
            if card is None:
                cur: Tag | None = anchor_tag
                for _ in range(3):
                    parent_div = cur.find_parent("div") if cur is not None else None
                    if parent_div is None:
                        break
                    txt = parent_div.get_text(" ", strip=True)
                    if (
                        len(txt) <= 500
                        and parent_div.find(["img", "picture"]) is not None
                        and _CARD_PRICE_RE.search(txt)
                    ):
                        card = parent_div
                        break
                    cur = parent_div
                if card is None:
                    card = anchor_tag.find_parent("div")
            if card is not None:
                distinct_hrefs = {
                    str(a.get("href") or "").split("#", 1)[0].strip()
                    for a in card.find_all("a", href=True)
                    if str(a.get("href") or "").strip()
                    and not str(a.get("href") or "").strip().startswith(("#", "javascript:"))
                }
                card_text = card.get_text(" ", strip=True)
                nested_articles = [el for el in card.find_all("article") if el is not card]
                is_single_tile = (
                    len(distinct_hrefs) <= 4
                    and len(card_text) <= 600
                    and not nested_articles
                )
                if is_single_tile:
                    has_img = card.find(["img", "picture"]) is not None
                    has_price = bool(_CARD_PRICE_RE.search(card_text))
                    has_heading = card.find(["h2", "h3", "h4"]) is not None
                    if (has_img and has_price) or (
                        card.name in {"article", "li"}
                        and has_price
                        and has_heading
                        and len(distinct_hrefs) <= 2
                    ):
                        score += 3
        if score >= 3:
            return True, normalized, f"dom_score:{score}"
        return False, normalized, f"low_pdp_confidence:{score}"


_PID_ATTR_NAMES = (
    "data-product-id",
    "data-pid",
    "data-sku",
    "data-item-id",
    "data-productid",
    "data-style-id",
)
_DUAL_ID_PATH_RE = re.compile(r"--(\d+-\d+)/?$")
_MARKER_ID_PATH_RE = re.compile(r"/(?:prd|products?|p|pd|dp|item|sku|style)/([^/?#]+)/?$", re.I)
_MARKER_NUMERIC_ID_RE = re.compile(r"/(?:products?|p)/(\d{4,})(?:/|$)", re.I)
_MARKER_SEGMENT_RE = re.compile(r"/(?:prd|dp|pd|item)/([^/?#]+)", re.I)
_HTML_SUFFIX_ID_RE = re.compile(r"-([a-z0-9]{5,}(?:-[a-z0-9]{2,})?)\.html?$", re.I)
_TRAILING_NUM_ID_RE = re.compile(r"/(\d{5,})/?$")


def extract_product_id(url: str, card_tag: Tag | None = None) -> str:
    """Extract a stable product ID from DOM attributes or generic URL path structure."""
    if card_tag is not None:
        for attr in _PID_ATTR_NAMES:
            val = card_tag.get(attr)
            if isinstance(val, str) and len(val.strip()) >= 3 and val.strip().lower() not in {"true", "false"}:
                return val.strip()
        for child in card_tag.select(",".join(f"[{a}]" for a in _PID_ATTR_NAMES))[:2]:
            for attr in _PID_ATTR_NAMES:
                val = child.get(attr)
                if isinstance(val, str) and len(val.strip()) >= 3 and val.strip().lower() not in {"true", "false"}:
                    return val.strip()

    path = urlparse(url).path or "/"
    for pat in (
        _DUAL_ID_PATH_RE,
        _MARKER_ID_PATH_RE,
        _MARKER_NUMERIC_ID_RE,
        _MARKER_SEGMENT_RE,
        _HTML_SUFFIX_ID_RE,
        _TRAILING_NUM_ID_RE,
    ):
        m = pat.search(path)
        if m:
            tok = re.sub(r"\.html?$", "", m.group(1), flags=re.I).strip()
            if tok:
                return tok

    return path.strip("/").lower() or url.lower()
