"""3-Tier Auto-Sort resolution for single-URL category inputs."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup, Tag

from darkdata_scraper.config import DiscoverySettings
from darkdata_scraper.discovery.pdp_classifier import _registrable_host
from darkdata_scraper.models import SortResolution

_SORT_PRIORITIES: list[tuple[int, re.Pattern[str]]] = [
    (
        1,
        re.compile(
            r"\bbest[\s_-]*sell(?:er|ing|ers)?\b|\btop[\s_-]*sell|"
            r"\bm[aá]s[\s_-]*vendidos?\b|\bmeilleures[\s_-]*ventes?\b|"
            r"\bbestseller\b|\bbeliebteste\b|\bpi[uù][\s_-]*venduti\b|\bmais[\s_-]*vendidos?\b",
            re.I,
        ),
    ),
    (2, re.compile(r"\bpopular(?:ity)?\b|\bmost[\s_-]*popular\b|\btrending\b", re.I)),
]
_SORT_SUBPATH_RE = re.compile(r"(?:sort|order|best[-_]?sell|popular|vendidos|bestseller)", re.I)


def _has_sort_param(url: str, sort_query_keys: list[str]) -> bool:
    query = parse_qs(urlparse(url).query, keep_blank_values=True)
    lowered_keys = {k.lower() for k in sort_query_keys}
    return any(k.lower() in lowered_keys for k in query)


def _set_query_param(url: str, key: str, value: str) -> str:
    parsed = urlparse(url)
    query = parse_qs(parsed.query, keep_blank_values=True)
    query[key] = [value]
    return urlunparse(parsed._replace(query=urlencode(query, doseq=True)))


def _score_sort_label(text: str) -> int | None:
    cleaned = re.sub(r"\s+", " ", text or "").strip()
    if not cleaned:
        return None
    for priority, pattern in _SORT_PRIORITIES:
        if pattern.search(cleaned):
            return priority
    return None


def _is_shopify_listing(url: str, html: str) -> bool:
    lowered = html.lower()
    return (
        "cdn.shopify.com" in lowered
        or "shopify.theme" in lowered
        or "/collections/" in urlparse(url).path.lower()
    )


def _is_same_category_sort_url(candidate_url: str, input_url: str, sort_query_keys: list[str]) -> bool:
    """Keep sort resolution locked to the user's category URL rather than header/navbar links."""
    cand = urlparse(candidate_url)
    base = urlparse(input_url)
    if cand.scheme.lower() not in {"http", "https"} or not cand.netloc:
        return False
    if _registrable_host(cand.netloc) != _registrable_host(base.netloc):
        return False
    in_path = (base.path or "/").rstrip("/") or "/"
    cand_path = (cand.path or "/").rstrip("/") or "/"
    if cand_path == in_path:
        return True
    if cand_path.startswith(in_path.rstrip("/") + "/"):
        extra = cand_path[len(in_path.rstrip("/")):]
        if _has_sort_param(candidate_url, sort_query_keys) or _SORT_SUBPATH_RE.search(extra):
            return True
    return False


def _in_global_chrome(tag: Tag) -> bool:
    return tag.find_parent(["header", "nav", "footer"]) is not None or (
        tag.find_parent(attrs={"role": "navigation"}) is not None
    )


def resolve_sorted_url(
    input_url: str,
    page1_html: str,
    settings: DiscoverySettings,
) -> SortResolution:
    """
    Resolve a single category URL into a Best-Seller/Popularity sorted URL when possible.

    Tier 1: User already supplied a sort parameter -> keep as-is.
    Tier 2: Inspect Page 1 sort <select> / <a> controls (or Shopify ?sort_by=best-selling).
    Tier 3: Keep default page order and report sort_source='default_order'.
    """
    if _has_sort_param(input_url, settings.sort_query_keys):
        return SortResolution(
            input_url=input_url,
            resolved_url=input_url,
            sort_source="user_provided",
            detected_label="existing_query_param",
        )

    soup = BeautifulSoup(page1_html, "lxml")
    candidates: list[tuple[int, str, str]] = []

    # Check <select> sort dropdowns.
    for select in soup.find_all("select"):
        select_hint = " ".join(
            [
                select.get("name", ""),
                select.get("id", ""),
                select.get("aria-label", ""),
                " ".join(select.get("class", [])),
            ]
        ).lower()
        param_name = select.get("name") or "sort_by"
        for opt in select.find_all("option"):
            label = opt.get_text(" ", strip=True)
            val = (opt.get("value") or "").strip()
            score = _score_sort_label(f"{label} {val}")
            if score is None:
                continue
            if not val:
                continue
            if val.startswith(("http://", "https://", "/")):
                target = urljoin(input_url, val)
            elif val.startswith("?"):
                target = urljoin(input_url, val)
            elif "sort" in select_hint or "order" in select_hint or score <= 2:
                target = _set_query_param(input_url, param_name, val)
            else:
                continue
            if _is_same_category_sort_url(target, input_url, settings.sort_query_keys):
                candidates.append((score, target, label or val))

    # Check sort menu links (ignoring global navbar/header/footer links and off-category paths).
    for anchor in soup.find_all("a", href=True):
        if _in_global_chrome(anchor):
            continue
        href = anchor["href"].strip()
        if not href or href.startswith(("#", "javascript:")):
            continue
        label = anchor.get_text(" ", strip=True)
        parent_hint = ""
        if anchor.parent:
            parent_hint = " ".join(
                [
                    anchor.parent.get("id", ""),
                    " ".join(anchor.parent.get("class", [])),
                ]
            ).lower()
        score = _score_sort_label(label)
        if score is None:
            continue
        resolved = urljoin(input_url, href)
        if not _is_same_category_sort_url(resolved, input_url, settings.sort_query_keys):
            continue
        if _has_sort_param(resolved, settings.sort_query_keys) or "sort" in parent_hint:
            candidates.append((score, resolved, label))

    if candidates:
        candidates.sort(key=lambda item: item[0])
        _, best_url, best_label = candidates[0]
        return SortResolution(
            input_url=input_url,
            resolved_url=best_url,
            sort_source="auto_detected",
            detected_label=best_label,
        )

    # Shopify collection shortcut when no explicit HTML sort select was rendered.
    if _is_shopify_listing(input_url, page1_html) and "/collections/" in urlparse(input_url).path:
        return SortResolution(
            input_url=input_url,
            resolved_url=_set_query_param(input_url, "sort_by", "best-selling"),
            sort_source="auto_detected",
            detected_label="shopify:best-selling",
        )

    return SortResolution(
        input_url=input_url,
        resolved_url=input_url,
        sort_source="default_order",
        detected_label=None,
    )
