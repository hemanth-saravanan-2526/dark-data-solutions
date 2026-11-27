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
    # Treat 2-letter/region codes as locale prefixes (exclude common non-locale folders like /en? /pd /dp)
    if "-" in token or token in {"en", "de", "fr", "es", "it", "nl", "uk", "us"}:
        return token
    return None


class PdpClassifier:
    """Normalizes candidate links and filters strictly to Product Detail Page URLs."""

    def __init__(self, base_url: str, settings: DiscoverySettings) -> None:
        self.base_url = base_url
        parsed_base = urlparse(base_url)
        self.base_host = _registrable_host(parsed_base.netloc)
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

        for neg_re in self.negative_res:
            if neg_re.search(parsed.path):
                return False, normalized, f"negative_pattern:{neg_re.pattern}"

        if any(pos_re.search(parsed.path) for pos_re in self.positive_res):
            return True, normalized, "positive_pdp_pattern"

        # Fallback DOM context scoring for custom flat-slug sites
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
                    if len(txt) <= 500 and parent_div.find("img") is not None and re.search(r"[$€£₹]\s*\d+|\d+[.,]\d{2}", txt):
                        card = parent_div
                        break
                    cur = parent_div
                if card is None:
                    card = anchor_tag.find_parent("div")
            if card is not None:
                has_img = card.find("img") is not None
                card_text = card.get_text(" ", strip=True)
                has_price = bool(re.search(r"[$€£₹]\s*\d+|\d+[.,]\d{2}", card_text))
                if has_img and has_price:
                    score += 3
        if score >= 3:
            return True, normalized, f"dom_score:{score}"
        return False, normalized, f"low_pdp_confidence:{score}"
