"""Normalization transforms applied after Stage 3 rule extraction."""

from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import urljoin, urlparse

_CURRENCY_SYMBOLS = {
    "$": "USD",
    "€": "EUR",
    "£": "GBP",
    "₹": "INR",
    "CA$": "CAD",
    "C$": "CAD",
}
_CURRENCY_CODE_RE = re.compile(r"\b(USD|EUR|GBP|INR|CAD|AUD)\b", re.I)
_FLOAT_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)")


def _to_str(val: Any) -> str:
    return str(val) if val is not None else ""


def transform_strip(val: Any, **_: Any) -> Any:
    if isinstance(val, str):
        return html.unescape(val).strip()
    return val


def transform_normalize_whitespace(val: Any, **_: Any) -> Any:
    if isinstance(val, str):
        cleaned = re.sub(r"\s+", " ", html.unescape(val)).strip()
        return cleaned or None
    return val


def transform_parse_float(val: Any, **_: Any) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val)
    text = str(val).strip()
    match = _FLOAT_RE.search(text)
    if not match:
        return None
    try:
        return float(match.group(1).replace(",", ""))
    except ValueError:
        return None


def transform_parse_currency(val: Any, **_: Any) -> str | None:
    if val is None:
        return None
    text = str(val).strip()
    if not text:
        return None
    code_m = _CURRENCY_CODE_RE.search(text)
    if code_m:
        return code_m.group(1).upper()
    for sym, code in _CURRENCY_SYMBOLS.items():
        if sym in text:
            return code
    return text if len(text) <= 5 else None


_EMBEDDED_URL_RE = re.compile(r"https?://[^\s'\",}\]]+", re.I)
_BROKEN_SINGLE_SLASH_URL_RE = re.compile(r"https?:/([^/\s'\",}\]]+[^\s'\",}\]]*)", re.I)
_SINGLE_SLASH_PREFIX_RE = re.compile(r"^(https?):/([^/])", re.I)
_DICT_URL_FIELD_RE = re.compile(
    r"""['"](?:url|contentUrl|src)['"]\s*:\s*['"](https?:/{1,2}[^\s'\",}\]]+)['"]""",
    re.I,
)


def _unwrap_url_candidate(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, dict):
        for key in ("url", "contentUrl", "src", "@id"):
            inner = val.get(key)
            if inner is not None:
                unwrapped = _unwrap_url_candidate(inner)
                if unwrapped:
                    return unwrapped
        return None
    if isinstance(val, list):
        for item in val:
            unwrapped = _unwrap_url_candidate(item)
            if unwrapped:
                return unwrapped
        return None
    if isinstance(val, str):
        s = html.unescape(val).strip()
        if not s:
            return None
        is_serialized_obj = (
            s.startswith(("{", "["))
            or "'@type'" in s
            or '"@type"' in s
            or ("ImageObject" in s and "url" in s)
        )
        if is_serialized_obj:
            m_field = _DICT_URL_FIELD_RE.search(s)
            if m_field:
                return _SINGLE_SLASH_PREFIX_RE.sub(r"\1://\2", m_field.group(1).strip())
            tail_start = min(
                (idx for idx in (s.find("{"), s.find("[")) if idx >= 0),
                default=0,
            )
            tail = s[tail_start:]
            m_ok = _EMBEDDED_URL_RE.search(tail)
            if m_ok:
                return m_ok.group(0).strip()
            m_fix = _BROKEN_SINGLE_SLASH_URL_RE.search(tail)
            if m_fix:
                return _SINGLE_SLASH_PREFIX_RE.sub(r"\1://\2", m_fix.group(0).strip())
            return None
        return s
    return None


def transform_absolute_url(val: Any, base_url: str | None = None, **_: Any) -> str | None:
    s = _unwrap_url_candidate(val)
    if not s:
        return None
    s = _SINGLE_SLASH_PREFIX_RE.sub(r"\1://\2", s)
    if s.startswith("//"):
        s = f"https:{s}"
    elif base_url and not re.match(r"^https?://", s, re.I):
        s = urljoin(base_url, s)
    if "{" in s or "}" in s:
        return None
    parsed = urlparse(s)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return None
    return s


def transform_clean_dict(val: Any, **_: Any) -> dict[str, str]:
    if not isinstance(val, dict):
        return {}
    cleaned: dict[str, str] = {}
    for k, v in val.items():
        ks = re.sub(r"\s+", " ", html.unescape(str(k))).strip()
        vs = re.sub(r"\s+", " ", html.unescape(str(v))).strip()
        if ks and vs:
            cleaned[ks] = vs
    return cleaned


def transform_strip_site_suffix(val: Any, base_url: str | None = None, **_: Any) -> Any:
    if isinstance(val, str):
        from darkdata_scraper.extraction.brand_utils import strip_site_suffix

        return strip_site_suffix(val, url=base_url or "")
    return val


def transform_dedupe_list(val: Any, **_: Any) -> list[Any]:
    if not isinstance(val, list):
        return [val] if val is not None else []
    seen: list[Any] = []
    for item in val:
        if item not in seen:
            seen.append(item)
    return seen


_TRANSFORMS = {
    "strip": transform_strip,
    "normalize_whitespace": transform_normalize_whitespace,
    "parse_float": transform_parse_float,
    "parse_currency": transform_parse_currency,
    "absolute_url": transform_absolute_url,
    "clean_dict": transform_clean_dict,
    "dedupe_list": transform_dedupe_list,
    "strip_site_suffix": transform_strip_site_suffix,
}


def apply_transforms(
    value: Any,
    transforms: list[str],
    *,
    base_url: str | None = None,
) -> Any:
    """Apply a sequence of named transforms to an extracted value."""
    current = value
    for name in transforms:
        if current is None:
            return None
        if name.startswith("regex:"):
            pattern = name[len("regex:") :]
            m = re.search(pattern, _to_str(current))
            current = m.group(1) if (m and m.groups()) else (m.group(0) if m else None)
            continue
        fn = _TRANSFORMS.get(name)
        if fn is not None:
            current = fn(current, base_url=base_url)
    return current
