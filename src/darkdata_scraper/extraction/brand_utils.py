"""Shared zero-hardcoding site-suffix stripping, seller filtering, and brand resolution."""

from __future__ import annotations

import html
import json
import re
from typing import Any
from urllib.parse import urlparse

_PLACEHOLDER_BRANDS = frozenset(
    {
        "unbranded",
        "generic",
        "n/a",
        "na",
        "none",
        "unknown",
        "-",
        "other",
        "not specified",
        "no brand",
        "need brand approval",
        "not applicable",
    }
)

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

_SELLER_SPEC_KEYS = frozenset(
    {
        "seller",
        "sold by",
        "marketplace seller",
        "merchant",
        "merchant name",
        "dispatched by",
        "fulfilled by",
        "supplied by",
        "seller name",
        "partner",
        "vendor",
    }
)

_SUFFIX_BOILERPLATE_RE = re.compile(
    r"\b(?:reviews?|ratings?|buy\s+online|shop\s+online|free\s+(?:delivery|shipping)|"
    r"online\s+(?:store|shop)|official\s+(?:site|store)|price\s+check|best\s+price)\b",
    re.I,
)

_TRAILING_REVIEWS_RE = re.compile(
    r"\s*(?:&\s*reviews?|[-–—|:]\s*reviews?)\s*$",
    re.I,
)

_SOLD_BY_TEXT_RE = re.compile(
    r"\b(?:sold|dispatched|fulfilled)\s+by\s*:?\s*([A-Za-z0-9][A-Za-z0-9 &'’.-]{1,45})",
    re.I,
)

_GENERIC_TITLE_PREFIXES = frozenset(
    {
        "new",
        "refurbished",
        "used",
        "heavy",
        "duty",
        "cordless",
        "electric",
        "petrol",
        "battery",
        "powered",
        "manual",
        "push",
        "rotary",
        "robotic",
        "waterproof",
        "lightweight",
        "compact",
        "folding",
        "foldable",
        "portable",
        "premium",
        "luxury",
        "modern",
        "classic",
        "contemporary",
        "outdoor",
        "indoor",
        "garden",
        "mens",
        "men's",
        "womens",
        "women's",
        "ladies",
        "kids",
        "kids'",
        "junior",
        "adult",
        "unisex",
        "touring",
        "hardtail",
        "full",
        "suspension",
        "mountain",
        "road",
        "hybrid",
        "adjustable",
        "reversible",
        "convertible",
        "sectional",
        "armless",
        "tufted",
        "velvet",
        "leather",
        "cotton",
        "linen",
        "wooden",
        "wood",
        "metal",
        "steel",
        "aluminium",
        "aluminum",
        "plastic",
        "mini",
        "large",
        "small",
        "medium",
        "big",
        "extra",
        "wide",
        "tall",
        "slim",
        "pack",
        "set",
        "pair",
        "single",
        "double",
        "triple",
        "the",
        "a",
        "an",
        "for",
        "with",
        "pro",
    }
)

_GENERIC_PRODUCT_NOUNS = frozenset(
    {
        "bike",
        "bikes",
        "bicycle",
        "bicycles",
        "mtb",
        "emtb",
        "mower",
        "mowers",
        "lawnmower",
        "lawnmowers",
        "sofa",
        "sofas",
        "couch",
        "couches",
        "sectional",
        "chair",
        "chairs",
        "table",
        "tables",
        "pergola",
        "pergolas",
        "gazebo",
        "gazebos",
        "boot",
        "boots",
        "shoe",
        "shoes",
        "jacket",
        "jackets",
        "coat",
        "coats",
        "watch",
        "watches",
        "smartwatch",
        "machine",
        "machines",
        "iron",
        "irons",
        "serum",
        "serums",
        "fridge",
        "refrigerator",
        "freezer",
        "tent",
        "tents",
        "lamp",
        "lamps",
        "light",
        "lights",
        "headphones",
        "seater",
        "inch",
        "litre",
        "liter",
        "roller",
        "sweeper",
        "trimmer",
        "strimmer",
        "oil",
        "belt",
        "cord",
        "starter",
        "kit",
        "tool",
        "tools",
        "battery",
        "charger",
    }
)

_LEADING_MEASURE_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?(?:\"|''|”|cm|mm|m|in|inch|inches|l|ml|w|kw|v|ah|kg|g|oz|ft|yd)?|x\d+|\d+[-–]\d+)[.,;:/-]*$",
    re.I,
)


def _alnum_key(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def _domain_stem(url: str) -> str:
    host = (urlparse(url).netloc or "").split(":")[0].lower()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return ""
    parts = host.split(".")
    return parts[0] if parts else ""


def _site_identity_keys(url: str = "", retailer_name: str | None = None) -> set[str]:
    keys: set[str] = set()
    stem = _domain_stem(url)
    if stem and len(stem) >= 2:
        keys.add(_alnum_key(stem))
    if retailer_name:
        r_key = _alnum_key(retailer_name)
        if r_key and len(r_key) >= 2:
            keys.add(r_key)
    return {k for k in keys if k}


def _starts_with_brand_tokens(product_name: str | None, candidate: str) -> bool:
    if not product_name or not candidate:
        return False
    p_toks = re.findall(r"[a-z0-9]+", product_name.lower())
    c_toks = re.findall(r"[a-z0-9]+", candidate.lower())
    if not p_toks or not c_toks:
        return False
    if len(p_toks) >= len(c_toks) and p_toks[: len(c_toks)] == c_toks:
        return True
    # Also tolerate leading measurement/size prefix like `27.5" Rockrider ...`
    idx = 0
    while idx < len(p_toks) and idx < 3 and re.fullmatch(r"\d+(?:cm|mm|in|v|w|l|ml)?", p_toks[idx]):
        idx += 1
    return (
        idx > 0
        and len(p_toks) - idx >= len(c_toks)
        and p_toks[idx : idx + len(c_toks)] == c_toks
    )


def strip_site_suffix(
    name: str | None,
    *,
    url: str = "",
    retailer_name: str | None = None,
) -> str | None:
    """Strip retailer/review suffixes such as ' & Reviews | Wayfair' from product titles."""
    if name is None:
        return None
    cleaned = re.sub(r"\s+", " ", html.unescape(str(name))).strip()
    if not cleaned:
        return None

    site_keys = _site_identity_keys(url, retailer_name)

    for _ in range(4):
        updated = cleaned
        # Check pipe delimiter first (almost always site/category suffix on e-commerce titles)
        if "|" in updated:
            head, tail = updated.rsplit("|", 1)
            head_c = head.strip(" -–—:|")
            tail_c = tail.strip()
            tail_key = _alnum_key(tail_c)
            is_site_tail = bool(
                tail_c
                and (
                    _SUFFIX_BOILERPLATE_RE.search(tail_c)
                    or any(sk and sk in tail_key for sk in site_keys)
                    or len(tail_c.split()) <= 4
                )
            )
            if is_site_tail and len(head_c) >= 2:
                updated = head_c

        if updated == cleaned:
            # Check spaced separators: ' :: ', ' — ', ' – ', ' - ', ' : '
            m_sep = re.search(r"^(?P<head>.{2,}?)\s+(?:::|—|–|-|:)\s+(?P<tail>[^—–|:]{2,60})$", updated)
            if m_sep:
                head_c = m_sep.group("head").strip(" -–—:|")
                tail_c = m_sep.group("tail").strip()
                tail_key = _alnum_key(tail_c)
                if len(head_c) >= 2 and (
                    _SUFFIX_BOILERPLATE_RE.search(tail_c)
                    or (site_keys and any(sk in tail_key for sk in site_keys))
                ):
                    updated = head_c

        # Clean leftover '& Reviews' / '- Reviews' tail exposed after removing '| Wayfair'
        rev_stripped = _TRAILING_REVIEWS_RE.sub("", updated).strip(" -–—:|")
        if rev_stripped and len(rev_stripped) >= 2 and rev_stripped != updated:
            updated = rev_stripped

        if updated == cleaned:
            break
        cleaned = updated

    return cleaned or re.sub(r"\s+", " ", html.unescape(str(name))).strip()


def _clean_seller_token(raw: Any) -> str | None:
    if isinstance(raw, dict):
        raw = raw.get("name") or raw.get("label") or raw.get("legalName")
    if raw is None:
        return None
    txt = re.sub(r"\s+", " ", html.unescape(str(raw))).strip(" .,:;-|")
    if not txt or len(txt) < 2 or len(txt) > 60:
        return None
    # Cut trailing common marketplace phrases ("XYZ Ltd - View seller profile")
    txt = re.split(r"\s+(?:[-–—|]|learn more|view seller|see seller|more info)\b", txt, maxsplit=1, flags=re.I)[0].strip()
    if not txt or txt.lower() in _PLACEHOLDER_BRANDS:
        return None
    return txt


def extract_seller_names(page: Any) -> list[str]:
    """Extract third-party marketplace seller names from JSON-LD, specs, and visible DOM."""
    sellers: list[str] = []
    seen_keys: set[str] = set()

    def _add(cand: Any) -> None:
        cleaned = _clean_seller_token(cand)
        if not cleaned:
            return
        k = _alnum_key(cleaned)
        if k and k not in seen_keys:
            seen_keys.add(k)
            sellers.append(cleaned)

    # 1. JSON-LD offers.seller
    for obj in getattr(page, "json_ld_objects", None) or []:
        if not isinstance(obj, dict):
            continue
        t_val = obj.get("@type")
        types = [str(x).lower() for x in (t_val if isinstance(t_val, list) else [t_val])]
        if "product" not in types and "productgroup" not in types:
            continue
        offers = obj.get("offers")
        offer_list = offers if isinstance(offers, list) else ([offers] if isinstance(offers, dict) else [])
        for off in offer_list:
            if not isinstance(off, dict):
                continue
            if off.get("seller"):
                _add(off["seller"])
            if off.get("offeredBy"):
                _add(off["offeredBy"])

    # 2. Spec table / kv_pairs
    for sk, sv in (getattr(page, "specifications", None) or {}).items():
        if str(sk).strip().lower() in _SELLER_SPEC_KEYS:
            _add(sv)
    for pair in getattr(page, "kv_pairs", None) or []:
        if "=" not in str(pair):
            continue
        kp, vp = str(pair).split("=", 1)
        if kp.strip().lower() in _SELLER_SPEC_KEYS:
            _add(vp)

    # 3. DOM seller badges/lines outside global chrome
    soup = getattr(page, "soup", None)
    if soup is not None:
        for el in soup.select(
            "[data-testid*='seller' i], [class*='seller-name' i], [class*='sellerName' i], "
            "[class*='sold-by' i], [class*='soldBy' i]"
        ):
            if el.find_parent(["nav", "header", "footer"]):
                continue
            txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
            if not txt or len(txt) > 90:
                continue
            m = _SOLD_BY_TEXT_RE.search(txt)
            if m:
                _add(m.group(1))
            elif len(txt) <= 45 and not re.search(r"\b(?:returns?|delivery|contact|rating)\b", txt, re.I):
                _add(txt)

        main_el = soup.select_one("main, #main, #MainContent, [role='main']") or soup.body
        if main_el is not None:
            for el in main_el.find_all(["span", "p", "div", "a"]):
                if el.find(["div", "section", "article", "table"]):
                    continue
                if el.find_parent(["nav", "header", "footer"]):
                    continue
                txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
                if 8 <= len(txt) <= 80 and "sold by" in txt.lower():
                    m = _SOLD_BY_TEXT_RE.search(txt)
                    if m:
                        _add(m.group(1))
                elif 12 <= len(txt) <= 80 and ("dispatched by" in txt.lower() or "fulfilled by" in txt.lower()):
                    m = _SOLD_BY_TEXT_RE.search(txt)
                    if m:
                        _add(m.group(1))

    return sellers


def _unwrap_brand_value(raw: Any) -> str | None:
    if isinstance(raw, dict):
        raw = raw.get("name") or raw.get("label") or raw.get("brand")
    if isinstance(raw, list):
        for item in raw:
            val = _unwrap_brand_value(item)
            if val:
                return val
        return None
    if raw is None:
        return None
    s = re.sub(r"\s+", " ", html.unescape(str(raw))).strip()
    if not s or len(s) > 60:
        return None
    return s


def is_seller_or_placeholder(
    candidate: str | None,
    *,
    seller_names: list[str] | set[str] | None = None,
    product_name: str | None = None,
    url: str = "",
    retailer_name: str | None = None,
) -> bool:
    """Return True if candidate is blank, placeholder, marketplace seller, or host name not in title."""
    s = re.sub(r"\s+", " ", str(candidate or "")).strip()
    if not s or len(s) > 60 or s.lower() in _PLACEHOLDER_BRANDS:
        return True

    cand_key = _alnum_key(s)
    if not cand_key:
        return True

    in_title_prefix = _starts_with_brand_tokens(product_name, s)
    in_title_anywhere = bool(
        product_name
        and re.search(rf"\b{re.escape(s)}\b", product_name, re.I)
    )

    if seller_names:
        seller_keys = {_alnum_key(sn) for sn in seller_names if sn}
        if cand_key in seller_keys and not in_title_prefix:
            return True

    site_keys = _site_identity_keys(url, retailer_name)
    if cand_key in site_keys and not in_title_anywhere:
        return True

    return False


def infer_brand_from_title(
    product_name: str | None,
    known_brands: list[str] | None = None,
    *,
    seller_names: list[str] | set[str] | None = None,
    url: str = "",
    retailer_name: str | None = None,
) -> str | None:
    """Infer brand from Page-1 known brand prefix match or leading proper-noun token(s) of title."""
    cleaned_name = strip_site_suffix(product_name, url=url, retailer_name=retailer_name)
    if not cleaned_name:
        return None

    # Step A: Longest matching known brand prefix from catalog/filter facets
    if known_brands:
        ordered = sorted(
            {re.sub(r"\s+", " ", b).strip() for b in known_brands if b and len(b.strip()) >= 2},
            key=lambda x: (-len(x.split()), -len(x)),
        )
        t_toks = re.findall(r"[a-z0-9]+", cleaned_name.lower())
        for kb in ordered:
            kb_toks = re.findall(r"[a-z0-9]+", kb.lower())
            if not kb_toks or len(kb_toks) > len(t_toks):
                continue
            if t_toks[: len(kb_toks)] == kb_toks:
                if not is_seller_or_placeholder(
                    kb,
                    seller_names=seller_names,
                    product_name=cleaned_name,
                    url=url,
                    retailer_name=retailer_name,
                ):
                    return kb

    # Step B: Conservative leading proper-noun extraction (1–2 words)
    raw_words = cleaned_name.split()
    idx = 0
    while idx < len(raw_words):
        w_clean = raw_words[idx].strip(",.;:()[]{}")
        if not w_clean:
            idx += 1
            continue
        if _LEADING_MEASURE_RE.match(w_clean):
            idx += 1
            continue
        if w_clean.lower() in _GENERIC_TITLE_PREFIXES:
            idx += 1
            continue
        break

    if idx >= len(raw_words):
        return None

    first = raw_words[idx].strip(",.;:()[]{}")
    if (
        not first
        or len(first) < 2
        or first.lower() in _GENERIC_PRODUCT_NOUNS
        or first.lower() in _GENERIC_TITLE_PREFIXES
        or _LEADING_MEASURE_RE.match(first)
        or not first[0].isupper()
    ):
        return None

    picked_words = [first]
    if idx + 1 < len(raw_words):
        second = raw_words[idx + 1].strip(",.;:()[]{}")
        second_low = second.lower()
        third = raw_words[idx + 2].strip(",.;:()[]{}") if idx + 2 < len(raw_words) else ""
        is_camelcase_model = any(ch.isupper() for ch in second[1:]) and not second.isupper()
        followed_by_number = bool(third and re.fullmatch(r"\d{2,5}[a-zA-Z]?", third))
        if (
            second
            and len(second) >= 2
            and second[0].isupper()
            and not is_camelcase_model
            and not followed_by_number
            and second_low not in _GENERIC_PRODUCT_NOUNS
            and second_low not in _GENERIC_TITLE_PREFIXES
            and not _LEADING_MEASURE_RE.match(second)
            and not re.search(r"\d", second)
            and second_low not in {"in", "of", "the", "and", "with", "for", "by"}
        ):
            # Keep 2-word brand prefixes only when second word is a plain proper noun (not a model name/number)
            if idx + 2 < len(raw_words):
                picked_words.append(second)

    candidate = " ".join(picked_words).strip()
    if is_seller_or_placeholder(
        candidate,
        seller_names=seller_names,
        product_name=cleaned_name,
        url=url,
        retailer_name=retailer_name,
    ):
        return None
    return candidate


def resolve_product_brand(
    raw_brand: Any,
    *,
    product_name: str | None = None,
    page: Any = None,
    url: str = "",
    known_brands: list[str] | None = None,
    retailer_name: str | None = None,
    seller_names: list[str] | set[str] | None = None,
) -> str | None:
    """
    Resolve product brand safely with strict seller/placeholder rejection:
      1. Spec table brand / manufacturer keys
      2. Explicit raw_brand candidate (JSON-LD / rule extracted)
      3. Page JSON-LD / meta / DOM brand fields
      4. Known catalog brand prefix or conservative leading proper-noun from cleaned product title
    """
    cleaned_name = strip_site_suffix(product_name, url=url, retailer_name=retailer_name)
    combined_sellers: list[str] = []
    if seller_names:
        combined_sellers.extend(str(s) for s in seller_names if s)
    if page is not None:
        page_sellers = getattr(page, "seller_names", None)
        if page_sellers:
            combined_sellers.extend(str(s) for s in page_sellers if s)
        elif not seller_names:
            combined_sellers.extend(extract_seller_names(page))

    def _ok(cand: Any) -> str | None:
        val = _unwrap_brand_value(cand)
        if not val:
            return None
        if is_seller_or_placeholder(
            val,
            seller_names=combined_sellers,
            product_name=cleaned_name,
            url=url,
            retailer_name=retailer_name,
        ):
            return None
        return val

    # 1. Spec table / kv_pairs brand keys
    if page is not None:
        for spec_k, spec_v in (getattr(page, "specifications", None) or {}).items():
            if str(spec_k).strip().lower() in _BRAND_SPEC_KEYS:
                ok_v = _ok(spec_v)
                if ok_v:
                    return ok_v
        for pair in getattr(page, "kv_pairs", None) or []:
            if "=" not in str(pair):
                continue
            kp, vp = str(pair).split("=", 1)
            if kp.strip().lower() in _BRAND_SPEC_KEYS:
                ok_v = _ok(vp)
                if ok_v:
                    return ok_v

    # 2. Raw extracted brand candidate
    ok_raw = _ok(raw_brand)
    if ok_raw:
        return ok_raw

    # 3. Structured JSON-LD / meta / DOM brand on ParsedPage
    if page is not None:
        for obj in getattr(page, "json_ld_objects", None) or []:
            if isinstance(obj, dict) and str(obj.get("@type") or "").lower() in {"product", "productgroup"}:
                ok_ld = _ok(obj.get("brand"))
                if ok_ld:
                    return ok_ld
        meta_tags = getattr(page, "meta_tags", None) or {}
        for m_key in ("product:brand", "og:brand", "brand"):
            ok_m = _ok(meta_tags.get(m_key))
            if ok_m:
                return ok_m
        soup = getattr(page, "soup", None)
        if soup is not None:
            for sel in ("[itemprop='brand']", "[data-testid*='brand' i]", "[class*='product-brand' i]"):
                el = soup.select_one(sel)
                if el and not el.find_parent(["nav", "header", "footer"]):
                    ok_dom = _ok(el.get_text(" ", strip=True))
                    if ok_dom:
                        return ok_dom

    # 4. Title-based brand inference (never falls back to unconfirmed marketplace seller name)
    return infer_brand_from_title(
        cleaned_name,
        known_brands,
        seller_names=combined_sellers,
        url=url,
        retailer_name=retailer_name,
    )
