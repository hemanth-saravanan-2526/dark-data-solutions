"""Normalization transforms applied after Stage 3 rule extraction."""

from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import urljoin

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


def transform_absolute_url(val: Any, base_url: str | None = None, **_: Any) -> str | None:
    if not val:
        return None
    s = _to_str(val).strip()
    if not s:
        return None
    if s.startswith("//"):
        return f"https:{s}"
    return urljoin(base_url, s) if base_url else s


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
