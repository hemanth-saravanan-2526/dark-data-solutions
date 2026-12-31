"""Single-pass HTML pre-extractors: JSON-LD, Meta, Spec Tables, Provenance & Dark Data."""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, NavigableString, Tag
from lxml import html as lxml_html

_KV_LINE_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9 /&(),'-]{1,45}):\s+(.{1,250})$")
_COMPOSITION_KEY_RE = re.compile(
    r"(?:material|fabric|composition|shell|outer|lining|filling|insulation|padding|sole|upper|body|main)",
    re.I,
)
_MEASUREMENT_RE = re.compile(
    r"(?:"
    r"\bH\s*\d+(?:\.\d+)?\s*x\s*W\s*\d+(?:\.\d+)?(?:\s*x\s*D\s*\d+(?:\.\d+)?)?\s*(?:cm|mm|in(?:ches)?|\")?\b"
    r"|\b\d[\d,]*(?:\.\d+)?\s*(?:cm|mm|inches|inch|gsm|g/m2|g_m2_24h|oz|ml)\b"
    r"|\b\d+(?:\.\d+)?\""
    r"|\b(?:strap drop|handle drop|heel height|sole height|shaft height|platform height|calf circumference|leg opening|inseam|rise|waist|chest|hip|water column|total length|back length|sleeve length|back width)\b"
    r"|\bapprox\.?\s*\d+(?:\.\d+)?"
    r")",
    re.I,
)
_FIT_SIZING_RE = re.compile(
    r"\b(?:fit|true to size|runs (?:small|large)|model (?:is|wears)|size worn|"
    r"size of the item pictured|item pictured is|pictured in size|"
    r"relaxed fit|regular fit|slim fit|oversized fit|classic fit|loose fit)\b",
    re.I,
)
_CARE_KEY_RE = re.compile(r"\b(?:care|wash|dry clean|bleach|iron)\b", re.I)
_BOILERPLATE_TAB_RE = re.compile(
    r"\b(?:shipping|returns?|delivery|payment|store pickup|stores?)\b",
    re.I,
)
_SECTION_TITLE_RE = re.compile(
    r"^(?:care(?:\s+instructions)?|composition|materials?|specifications?|dimensions?|measurements?|fabric(?:\s*&\s*care)?)$",
    re.I,
)
_IGNORED_COLOUR_LABELS = frozenset(
    {"colour", "color", "select colour", "select color", "choose colour", "choose color"}
)
_IGNORED_SIZE_LABELS = frozenset(
    {"select size", "choose size", "size", "size guide", "size chart", "cm", "in"}
)


def _in_chrome(tag: Tag) -> bool:
    """Return True if tag resides inside site navigation, header, or footer."""
    return tag.find_parent(["nav", "header", "footer"]) is not None


def _unescape_obj(obj: Any) -> Any:
    """Recursively decode HTML entities in parsed JSON-LD values."""
    if isinstance(obj, str):
        return html.unescape(obj)
    if isinstance(obj, list):
        return [_unescape_obj(item) for item in obj]
    if isinstance(obj, dict):
        return {k: _unescape_obj(v) for k, v in obj.items()}
    return obj


@dataclass
class ParsedPage:
    """Pre-parsed DOM & structured metadata context for one PDP HTML file."""

    url: str
    soup: BeautifulSoup
    lxml_tree: Any
    url_slug: str | None = None
    title: str | None = None
    canonical_url: str | None = None
    json_ld_objects: list[dict[str, Any]] = field(default_factory=list)
    meta_tags: dict[str, str] = field(default_factory=dict)
    breadcrumbs: list[str] = field(default_factory=list)
    specifications: dict[str, str] = field(default_factory=dict)
    duplicate_spec_keys: dict[str, list[str]] = field(default_factory=dict)
    composition: dict[str, str] = field(default_factory=dict)
    measurements: list[str] = field(default_factory=list)
    fit_and_sizing_notes: list[str] = field(default_factory=list)
    kv_pairs: list[str] = field(default_factory=list)
    sizes: list[str] = field(default_factory=list)
    selected_colour: str | None = None
    available_colours: list[str] = field(default_factory=list)
    gallery_images: list[str] = field(default_factory=list)
    rating: float | None = None
    review_count: int | None = None
    seller_names: list[str] = field(default_factory=list)
    dark_data: dict[str, Any] = field(default_factory=dict)

    def evidence_zones(self) -> list[tuple[str, str]]:
        """Return ordered provenance-labeled text snippets for evidence_regex matching."""
        zones: list[tuple[str, str]] = []
        if self.title:
            zones.append(("title", self.title))
        for pair in self.kv_pairs:
            k, _, v = pair.partition("=")
            zones.append(("spec", f"{k}: {v}"))
        for bullet in self.dark_data.get("product_bullets", []) or []:
            zones.append(("bullet", bullet))
        desc = self.dark_data.get("description_text")
        if desc:
            for sent in re.split(r"(?<=[.!?])\s+|\n+", desc):
                s = sent.strip()
                if s:
                    zones.append(("description", s))
        for acc in self.dark_data.get("accordions", []) or []:
            heading = acc.get("heading") or ""
            if heading and _BOILERPLATE_TAB_RE.search(heading):
                continue
            body = acc.get("body") or ""
            combined = f"{heading}: {body}".strip(": ")
            if combined:
                zones.append(("accordion", combined))
        return zones


def _extract_url_slug(url: str) -> str | None:
    path = urlparse(url).path.strip("/")
    if not path:
        return None
    slug = path.split("/")[-1]
    return slug or None


def _flatten_json_ld(raw_obj: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(raw_obj, list):
        for item in raw_obj:
            _flatten_json_ld(item, out)
    elif isinstance(raw_obj, dict):
        if "@graph" in raw_obj and isinstance(raw_obj["@graph"], list):
            for node in raw_obj["@graph"]:
                _flatten_json_ld(node, out)
        out.append(raw_obj)
        if "hasVariant" in raw_obj and isinstance(raw_obj["hasVariant"], list):
            for variant in raw_obj["hasVariant"]:
                _flatten_json_ld(variant, out)


def _extract_json_ld(soup: BeautifulSoup) -> list[dict[str, Any]]:
    objects: list[dict[str, Any]] = []
    for script in soup.find_all("script", type=re.compile(r"ld\+json", re.I)):
        raw = (script.string or script.get_text() or "").strip()
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            continue
        _flatten_json_ld(_unescape_obj(parsed), objects)
    return objects


def _extract_meta(soup: BeautifulSoup, base_url: str) -> tuple[dict[str, str], str | None]:
    meta: dict[str, str] = {}
    for tag in soup.find_all("meta"):
        key = tag.get("property") or tag.get("name") or tag.get("itemprop")
        val = tag.get("content")
        if key and val:
            meta[key.strip().lower()] = html.unescape(val).strip()

    canonical: str | None = None
    link_canon = soup.find("link", rel=lambda r: r and "canonical" in r)
    if link_canon and link_canon.get("href"):
        canonical = urljoin(base_url, link_canon["href"].strip())
    return meta, canonical


def _extract_breadcrumbs(soup: BeautifulSoup, json_ld_objects: list[dict[str, Any]]) -> list[str]:
    for obj in json_ld_objects:
        obj_type = obj.get("@type")
        if obj_type == "BreadcrumbList" or (
            isinstance(obj_type, list) and "BreadcrumbList" in obj_type
        ):
            items = []
            for el in obj.get("itemListElement", []):
                if isinstance(el, dict):
                    name = el.get("name") or (
                        el.get("item", {}).get("name") if isinstance(el.get("item"), dict) else None
                    )
                    if name:
                        items.append(str(name).strip())
            if items:
                return items

    bc_el = soup.select_one("nav[aria-label*='breadcrumb' i], .breadcrumb, .breadcrumbs")
    if bc_el:
        parts = [
            re.sub(r"\s+", " ", a.get_text(" ", strip=True)).strip()
            for a in bc_el.select("a, li, span")
        ]
        deduped: list[str] = []
        for p in parts:
            if p and p not in {">", "/", "›", "»"} and p not in deduped:
                deduped.append(p)
        return deduped
    return []


def _extract_specs(
    soup: BeautifulSoup,
) -> tuple[dict[str, str], list[str], dict[str, list[str]], dict[str, str]]:
    specs: dict[str, str] = {}
    kv_pairs: list[str] = []
    seen_pairs: set[str] = set()
    all_values_by_key: dict[str, list[str]] = {}
    composition: dict[str, str] = {}

    def _add(k: str, v: str) -> None:
        key = re.sub(r"\s+", " ", html.unescape(k)).strip().rstrip(":").strip()
        val = re.sub(r"\s+", " ", html.unescape(v)).strip()
        if not key or not val or len(key) > 60:
            return
        pair = f"{key}={val}"
        if pair not in seen_pairs:
            seen_pairs.add(pair)
            kv_pairs.append(pair)

        vals_list = all_values_by_key.setdefault(key, [])
        if val not in vals_list:
            vals_list.append(val)

        if key in specs and val not in specs[key]:
            specs[key] = f"{specs[key]}; {val}"
        elif key not in specs:
            specs[key] = val

        if _COMPOSITION_KEY_RE.search(key):
            if key in composition and val not in composition[key]:
                composition[key] = f"{composition[key]}; {val}"
            elif key not in composition:
                composition[key] = val

    for table in soup.find_all("table"):
        if _in_chrome(table):
            continue
        for row in table.find_all("tr"):
            cells = row.find_all(["th", "td"])
            if len(cells) >= 2:
                _add(cells[0].get_text(" ", strip=True), cells[1].get_text(" ", strip=True))

    for dl in soup.find_all("dl"):
        if _in_chrome(dl):
            continue
        for dt, dd in zip(dl.find_all("dt"), dl.find_all("dd")):
            _add(dt.get_text(" ", strip=True), dd.get_text(" ", strip=True))

    for li in soup.select(
        ".product-details li, .specifications li, .product-specs li, "
        "[data-testid*='detail' i] li, [class*='spec' i] li, [class*='detail' i] li, "
        "[role='tabpanel'] li, .tab_content li, [class*='tab-content' i] li, details li"
    ):
        if _in_chrome(li):
            continue
        txt = re.sub(r"\s+", " ", li.get_text(" ", strip=True)).strip()
        m = _KV_LINE_RE.match(txt)
        if m:
            _add(m.group(1), m.group(2))

    # Generic heading + sibling list/paragraph specs (e.g. <b>Shell</b><ul><li>90% nylon</li></ul>)
    seen_heading_ids: set[int] = set()
    section_containers = soup.select(
        "[class*='composition' i], [class*='care' i], [class*='spec' i], "
        "[role='tabpanel'], .tab_content, [class*='tab-content' i], .accordion-item, details"
    )
    for container in section_containers:
        if _in_chrome(container):
            continue
        for heading_el in container.find_all(["b", "strong", "h3", "h4", "h5"]):
            if _in_chrome(heading_el) or id(heading_el) in seen_heading_ids:
                continue
            heading = re.sub(r"\s+", " ", heading_el.get_text(" ", strip=True)).strip().rstrip(":").strip()
            if not (1 < len(heading) <= 45) or any(ch in heading for ch in (". ", "?", "!")):
                continue
            sib = heading_el.find_next_sibling()
            if sib is None:
                continue
            if sib.name in {"ul", "ol"}:
                items = []
                for li in sib.find_all("li"):
                    t = re.sub(r"\s+", " ", li.get_text(" ", strip=True)).strip()
                    if t and t not in items:
                        items.append(t)
                if items:
                    seen_heading_ids.add(id(heading_el))
                    _add(heading, ", ".join(items))
            elif sib.name == "p":
                p_txt = re.sub(r"\s+", " ", sib.get_text(" ", strip=True)).strip()
                if 1 <= len(p_txt) <= 250:
                    seen_heading_ids.add(id(heading_el))
                    _add(heading, p_txt)

    # Titled spec/care sections without <b>+<ul> sub-keys (e.g. Care Instructions icon/text blocks)
    for title_el in soup.select(
        "[class*='care' i] [class*='title' i], [class*='care' i] h2, [class*='care' i] h3, [class*='care' i] h4, "
        "[class*='composition' i] [class*='title' i], [class*='composition' i] h2, [class*='composition' i] h3, [class*='composition' i] h4, "
        "[class*='spec' i] [class*='title' i], [class*='spec' i] h2, [class*='spec' i] h3, [class*='spec' i] h4"
    ):
        if _in_chrome(title_el) or id(title_el) in seen_heading_ids:
            continue
        sec_title = re.sub(r"\s+", " ", title_el.get_text(" ", strip=True)).strip().rstrip(":").strip()
        if not sec_title or not _SECTION_TITLE_RE.match(sec_title):
            continue
        sec_box = title_el.find_parent(
            lambda t: t.name in {"div", "section", "details"}
            and any(
                tok in " ".join(t.get("class", [])).lower()
                for tok in ("care", "composition", "spec")
            )
        )
        if sec_box is None or _in_chrome(sec_box):
            continue
        # Skip if this section already broke down sub-keys via heading + <ul>/<ol>.
        has_sub_list = any(
            h.find_next_sibling() is not None and h.find_next_sibling().name in {"ul", "ol"}
            for h in sec_box.find_all(["b", "strong", "h3", "h4", "h5"])
        )
        if has_sub_list:
            continue
        leaf_texts: list[str] = []
        for node in sec_box.find_all(["p", "li"]):
            if _in_chrome(node) or node is title_el:
                continue
            t = re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()
            if t and t.lower() != sec_title.lower() and t not in leaf_texts:
                leaf_texts.append(t)
        if leaf_texts:
            seen_heading_ids.add(id(title_el))
            _add(sec_title, "; ".join(leaf_texts)[:500])

    duplicate_keys = {k: vals for k, vals in all_values_by_key.items() if len(vals) > 1}
    return specs, kv_pairs, duplicate_keys, composition


def _extract_sizes(soup: BeautifulSoup) -> list[str]:
    sizes: list[str] = []
    for el in soup.select(
        "[data-testid*='size' i] button, [data-testid*='size' i] option, "
        ".size-selector button, .size-options li, select[name*='size' i] option, "
        "[class*='size-name' i], [class*='sizeName' i]"
    ):
        if _in_chrome(el):
            continue
        txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
        if not txt or len(txt) > 25 or txt.lower() in _IGNORED_SIZE_LABELS:
            continue
        if txt not in sizes:
            sizes.append(txt)
    return sizes


def _extract_swatch_label(el: Tag) -> str:
    img = el.find("img")
    raw = (
        el.get("title")
        or el.get("aria-label")
        or el.get("data-color")
        or el.get("data-colour")
        or (img.get("alt") if img else None)
        or el.get_text(" ", strip=True)
    )
    return re.sub(r"\s+", " ", html.unescape(raw or "")).strip()


def _extract_colours(soup: BeautifulSoup) -> list[str]:
    colours: list[str] = []
    for el in soup.select(
        "label[class*='swatch' i], button[class*='swatch' i], a[class*='swatch' i], li[class*='swatch' i], "
        "[data-testid*='color' i] button, [data-testid*='colour' i] button, "
        "select[name*='color' i] option, select[name*='colour' i] option"
    ):
        if _in_chrome(el):
            continue
        cleaned = _extract_swatch_label(el)
        if (
            not cleaned
            or len(cleaned) > 40
            or cleaned.endswith(":")
            or cleaned.lower() in _IGNORED_COLOUR_LABELS
        ):
            continue
        if cleaned not in colours:
            colours.append(cleaned)
    return colours


def _extract_selected_colour(soup: BeautifulSoup) -> str | None:
    for el in soup.select(
        "[class*='swatch' i][class*='active' i], [class*='swatch' i][class*='selected' i], "
        "[class*='swatch' i][aria-checked='true'], [class*='swatch' i][aria-pressed='true'], "
        "[data-testid='color-name'], .selected-color, .swatch-selected"
    ):
        if _in_chrome(el):
            continue
        cleaned = _extract_swatch_label(el)
        if (
            cleaned
            and len(cleaned) <= 40
            and not cleaned.endswith(":")
            and cleaned.lower() not in _IGNORED_COLOUR_LABELS
        ):
            return cleaned
    return None


def _extract_gallery_images(
    soup: BeautifulSoup,
    json_ld_objects: list[dict[str, Any]],
    meta_tags: dict[str, str],
    base_url: str,
) -> list[str]:
    images: list[str] = []

    def _add(raw_u: Any) -> None:
        if not isinstance(raw_u, str) or not raw_u.strip():
            return
        u = html.unescape(raw_u).strip()
        if "{" in u or "}" in u:
            return
        u = re.sub(r"^(https?):/([^/])", r"\1://\2", u, flags=re.I)
        if u.startswith("//"):
            u = f"https:{u}"
        abs_u = urljoin(base_url, u) if not re.match(r"^https?://", u, re.I) else u
        parsed = urlparse(abs_u)
        if parsed.scheme.lower() in {"http", "https"} and parsed.netloc and abs_u not in images:
            images.append(abs_u)

    for obj in json_ld_objects:
        if obj.get("@type") in {"Product", "ProductGroup"}:
            img = obj.get("image")
            if isinstance(img, list):
                for item in img:
                    _add(
                        (item.get("url") or item.get("contentUrl"))
                        if isinstance(item, dict)
                        else item
                    )
            elif isinstance(img, dict):
                _add(img.get("url") or img.get("contentUrl"))
            else:
                _add(img)

    _add(meta_tags.get("og:image"))
    for img_tag in soup.select(
        "img.product-image, .product__media img, [data-testid*='product-image' i] img, .gallery img"
    ):
        _add(img_tag.get("src") or img_tag.get("data-src"))
    return images


def _extract_rating_and_reviews(
    soup: BeautifulSoup,
    json_ld_objects: list[dict[str, Any]],
) -> tuple[float | None, int | None]:
    rating: float | None = None
    review_count: int | None = None

    for obj in json_ld_objects:
        if obj.get("@type") in {"Product", "ProductGroup"} and isinstance(
            obj.get("aggregateRating"), dict
        ):
            agg = obj["aggregateRating"]
            try:
                if agg.get("ratingValue") is not None:
                    rating = float(agg["ratingValue"])
            except (TypeError, ValueError):
                pass
            try:
                cnt = agg.get("reviewCount") or agg.get("ratingCount")
                if cnt is not None:
                    review_count = int(float(cnt))
            except (TypeError, ValueError):
                pass
            if rating is not None or review_count is not None:
                return rating, review_count

    r_el = soup.select_one("[itemprop='ratingValue']")
    if r_el:
        try:
            rating = float((r_el.get("content") or r_el.get_text(strip=True)).strip())
        except (TypeError, ValueError):
            pass

    c_el = soup.select_one("[itemprop='reviewCount']")
    if c_el:
        try:
            digits = re.sub(r"[^\d]", "", c_el.get("content") or c_el.get_text(strip=True))
            if digits:
                review_count = int(digits)
        except ValueError:
            pass

    return rating, review_count


def _extract_prose_without_lists(container: Tag) -> str:
    """Extract prose text from container while excluding nested <ul>/<ol> lists."""
    parts: list[str] = []
    for child in container.descendants:
        if isinstance(child, NavigableString):
            if child.find_parent(["ul", "ol", "script", "style"]):
                continue
            txt = re.sub(r"\s+", " ", str(child)).strip()
            if txt:
                parts.append(txt)
    return re.sub(r"\s+", " ", " ".join(parts)).strip()


def _extract_dark_data(
    soup: BeautifulSoup,
    base_url: str,
    kv_pairs: list[str],
    json_ld_objects: list[dict[str, Any]],
    composition: dict[str, str],
) -> dict[str, Any]:
    desc_parts: list[str] = []
    for el in soup.select(
        "[itemprop='description'], .product-description, #product-description, "
        "[data-testid*='description' i], [class*='productDescription' i], .rte"
    ):
        if _in_chrome(el):
            continue
        prose = _extract_prose_without_lists(el)
        if prose and prose not in desc_parts:
            desc_parts.append(prose)

    json_ld_desc: str | None = None
    for obj in json_ld_objects:
        if obj.get("@type") in {"Product", "ProductGroup"} and isinstance(obj.get("description"), str):
            candidate = re.sub(r"\s+", " ", obj["description"]).strip()
            if candidate:
                json_ld_desc = candidate
                break

    if not desc_parts and json_ld_desc:
        desc_parts.append(json_ld_desc)

    bullets: list[str] = []
    for li in soup.select(
        ".product-description li, .product-features li, .highlights li, "
        "[data-testid*='bullet' i] li, [class*='feature' i] li, .product-details li, "
        "[class*='productDescription' i] li, [class*='product-description' i] li"
    ):
        if _in_chrome(li):
            continue
        txt = re.sub(r"\s+", " ", li.get_text(" ", strip=True)).strip()
        if 3 <= len(txt) <= 300 and txt not in bullets:
            bullets.append(txt)

    if not bullets and json_ld_desc:
        segments = [s.strip() for s in re.split(r"(?:\s+-\s+|\s*•\s*|\n-\s+)", json_ld_desc) if len(s.strip()) >= 3]
        if len(segments) >= 2:
            for seg in segments:
                if seg not in bullets:
                    bullets.append(seg)

    comp_parts: list[str] = [f"{k}: {v}" for k, v in composition.items()]
    if not comp_parts:
        for el in soup.select(".composition, [data-testid*='composition' i], [class*='material' i]"):
            if _in_chrome(el):
                continue
            txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
            if txt and len(txt) <= 400 and txt not in comp_parts:
                comp_parts.append(txt)

    care_parts: list[str] = []
    for pair in kv_pairs:
        k, _, v = pair.partition("=")
        if _CARE_KEY_RE.search(k):
            care_parts.append(f"{k}: {v}")

    accordions: list[dict[str, str]] = []
    seen_acc: set[tuple[str, str]] = set()

    def _add_acc(heading: str, body: str) -> None:
        h = re.sub(r"\s+", " ", heading).strip()
        b = re.sub(r"\s+", " ", body).strip()[:1500]
        if not (h or b):
            return
        sig = (h.lower(), b[:80])
        if sig not in seen_acc:
            seen_acc.add(sig)
            accordions.append({"heading": h, "body": b})

    for det in soup.select("details, .accordion-item"):
        if _in_chrome(det):
            continue
        summary = det.find(["summary", "button", "h3", "h4"])
        heading = summary.get_text(" ", strip=True) if summary else ""
        body = det.get_text(" ", strip=True)
        h_clean = re.sub(r"\s+", " ", heading).strip()
        b_clean = re.sub(r"\s+", " ", body).strip()
        if h_clean and b_clean.startswith(h_clean):
            b_clean = b_clean[len(h_clean) :].strip()
        _add_acc(h_clean, b_clean)

    # Map ARIA tab triggers to tab panels (e.g., button[id="button-panel-1"] -> div[id="panel-1"])
    tab_label_map: dict[str, str] = {}
    for tab_btn in soup.select("button[role='tab'], [role='tab'], button[aria-controls]"):
        if _in_chrome(tab_btn):
            continue
        label = re.sub(r"\s+", " ", tab_btn.get_text(" ", strip=True)).strip()
        if not label:
            continue
        ctrl = tab_btn.get("aria-controls")
        if ctrl:
            tab_label_map[str(ctrl)] = label
        btn_id = tab_btn.get("id")
        if btn_id:
            tab_label_map[str(btn_id)] = label
            if str(btn_id).startswith("button-"):
                tab_label_map[str(btn_id)[len("button-") :]] = label

    for panel in soup.select("[role='tabpanel'], .tab_content, [class*='tab-content' i]"):
        if _in_chrome(panel):
            continue
        panel_id = str(panel.get("id") or "")
        labelled_by = str(panel.get("aria-labelledby") or "")
        heading = tab_label_map.get(panel_id) or tab_label_map.get(labelled_by) or ""
        if not heading:
            h_el = panel.find(["h2", "h3", "h4"])
            heading = h_el.get_text(" ", strip=True) if h_el else ""
        body = re.sub(r"\s+", " ", panel.get_text(" ", strip=True)).strip()
        if body:
            _add_acc(heading, body)

    pdf_links: list[str] = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if ".pdf" in href.lower():
            abs_u = urljoin(base_url, href)
            if abs_u not in pdf_links:
                pdf_links.append(abs_u)

    return {
        "description_text": "\n".join(desc_parts) if desc_parts else None,
        "product_bullets": bullets,
        "composition_text": "; ".join(comp_parts) if comp_parts else None,
        "care_text": "; ".join(care_parts) if care_parts else None,
        "accordions": accordions,
        "spec_pdf_links": pdf_links,
    }


def _extract_measurements_and_fit(
    soup: BeautifulSoup,
    kv_pairs: list[str],
    dark_data: dict[str, Any],
) -> tuple[list[str], list[str]]:
    measurements: list[str] = []
    fit_notes: list[str] = []

    candidates: list[str] = []
    for pair in kv_pairs:
        k, _, v = pair.partition("=")
        candidates.append(f"{k}: {v}")
    for b in dark_data.get("product_bullets", []) or []:
        candidates.append(b)
    desc = dark_data.get("description_text") or ""
    if desc:
        candidates.extend(re.split(r"(?<=[.!?])\s+|\n+", desc))
    for acc in dark_data.get("accordions", []) or []:
        heading = acc.get("heading") or ""
        if heading and _BOILERPLATE_TAB_RE.search(heading):
            continue
        if acc.get("body"):
            candidates.extend(re.split(r"(?<=[.!?])\s+", acc["body"]))
    for el in soup.select("[class*='sizeInPhoto' i], [class*='model-info' i], [class*='fit-info' i]"):
        if _in_chrome(el):
            continue
        txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
        if txt:
            candidates.append(txt)

    for snippet in candidates:
        s = re.sub(r"\s+", " ", snippet).strip()
        if not s or len(s) > 220:
            continue
        if _MEASUREMENT_RE.search(s) and s not in measurements:
            measurements.append(s)
        if _FIT_SIZING_RE.search(s) and s not in fit_notes:
            fit_notes.append(s)

    return measurements, fit_notes


_EMBEDDED_STATE_TRIGGER_RE = re.compile(
    r'"(?:sizeAndFit|size_and_fit|sizeFit|careInfo|care_info|careInstructions|care_instructions|'
    r'aboutMe|about_me|materialComposition|material_composition|materials|composition|'
    r'measurements|dimensions|productType|product_type|fitInfo|fit_info|variants|colourways|colorways)"\s*:',
    re.I,
)
_SIZE_FIT_KEYS = frozenset({"sizeandfit", "sizefit", "measurements", "dimensions", "fitinfo", "modelinfo", "sizenotes"})
_CARE_INFO_KEYS = frozenset({"careinfo", "careinstructions", "washcare", "garmentcare"})
_MATERIAL_INFO_KEYS = frozenset(
    {"aboutme", "materialcomposition", "materials", "fabriccomposition", "fabricdetails", "composition"}
)
_PRODUCT_TYPE_KEYS = frozenset({"producttype", "itemtype", "garmenttype", "subcategory", "categoryname"})
_DESC_HTML_KEYS = frozenset({"description", "productdescription", "longdescription", "details"})


def _clean_embedded_html_text(raw: str) -> str:
    txt = html.unescape(raw or "")
    txt = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", txt)
    txt = re.sub(r"<[^>]+>", " ", txt)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _extract_embedded_product_state(soup: BeautifulSoup) -> dict[str, Any]:
    """
    Generically extract embedded JSON product state from storefront <script> blocks
    (zero retailer hardcoding).
    """
    state: dict[str, Any] = {
        "size_and_fit": [],
        "care_info": [],
        "materials_info": [],
        "product_type": None,
        "description_bullets": [],
        "variant_colours": [],
        "variant_sizes": [],
    }
    decoder = json.JSONDecoder()
    decoded_roots: list[Any] = []

    for sc in soup.find_all("script"):
        stype = str(sc.get("type") or "").lower()
        if "ld+json" in stype:
            continue
        raw = (sc.string or sc.get_text() or "").strip()
        if not raw or len(raw) > 600_000 or not _EMBEDDED_STATE_TRIGGER_RE.search(raw):
            continue

        stripped = raw.lstrip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                decoded_roots.append(json.loads(stripped))
                continue
            except json.JSONDecodeError:
                pass

        # Decode top-level JS variable/state assignments like `window.config.product = {...};` or `Hydrate({...})`
        pos = 0
        assign_re = re.compile(r"(?:=|\()\s*\{")
        while pos < len(raw) and len(decoded_roots) < 20:
            m = assign_re.search(raw, pos)
            if not m:
                break
            brace_idx = raw.find("{", m.start())
            if brace_idx < 0:
                break
            try:
                obj, end_idx = decoder.raw_decode(raw, brace_idx)
                decoded_roots.append(obj)
                pos = max(end_idx, brace_idx + 1)
            except json.JSONDecodeError:
                pos = brace_idx + 1

    if not decoded_roots:
        return state

    def _add_unique(bucket: list[str], val: str) -> None:
        cleaned = _clean_embedded_html_text(val)
        if cleaned and cleaned not in bucket:
            bucket.append(cleaned)

    visited = 0
    stack: list[tuple[Any, int]] = [(root, 0) for root in decoded_roots]
    while stack and visited < 8000:
        node, depth = stack.pop(0)
        visited += 1
        if depth > 10:
            continue
        if isinstance(node, list):
            for el in node[:60]:
                if isinstance(el, (dict, list)):
                    stack.append((el, depth + 1))
            continue
        if not isinstance(node, dict):
            continue

        for k, v in node.items():
            kn = re.sub(r"[^a-z]", "", str(k).lower())
            if kn in _SIZE_FIT_KEYS and isinstance(v, (str, list)):
                items = v if isinstance(v, list) else [v]
                for it in items:
                    if isinstance(it, str) and len(it.strip()) >= 2:
                        _add_unique(state["size_and_fit"], it)
            elif kn in _CARE_INFO_KEYS and isinstance(v, (str, list)):
                items = v if isinstance(v, list) else [v]
                for it in items:
                    if isinstance(it, str) and len(it.strip()) >= 2:
                        _add_unique(state["care_info"], it)
            elif kn in _MATERIAL_INFO_KEYS:
                if isinstance(v, str) and len(v.strip()) >= 2:
                    _add_unique(state["materials_info"], v)
                elif isinstance(v, list):
                    for it in v:
                        if isinstance(it, str) and len(it.strip()) >= 2:
                            _add_unique(state["materials_info"], it)
                elif isinstance(v, dict):
                    parts = [
                        f"{sk}: {sv}"
                        for sk, sv in v.items()
                        if isinstance(sv, str) and sv.strip()
                    ]
                    if parts:
                        _add_unique(state["materials_info"], "\n".join(parts))
            elif kn in _PRODUCT_TYPE_KEYS and not state["product_type"]:
                if isinstance(v, dict):
                    cand_pt = v.get("name") or v.get("label") or v.get("title")
                    if isinstance(cand_pt, str) and 1 < len(cand_pt.strip()) <= 60:
                        state["product_type"] = html.unescape(cand_pt).strip()
                elif isinstance(v, str) and 1 < len(v.strip()) <= 60:
                    state["product_type"] = html.unescape(v).strip()
            elif kn in _DESC_HTML_KEYS and isinstance(v, str) and "<li" in v.lower():
                frag_soup = BeautifulSoup(html.unescape(v), "lxml")
                for li in frag_soup.find_all("li"):
                    btxt = re.sub(r"\s+", " ", li.get_text(" ", strip=True)).strip()
                    if 3 <= len(btxt) <= 250 and btxt not in state["description_bullets"]:
                        state["description_bullets"].append(btxt)
            elif kn in {"variants", "colourways", "colorways"} and isinstance(v, list):
                for item in v[:50]:
                    if not isinstance(item, dict):
                        continue
                    col = item.get("colour") or item.get("color") or item.get("colourName") or item.get("colorName")
                    if isinstance(col, str):
                        col_c = html.unescape(col).strip()
                        if col_c and col_c.lower() not in _IGNORED_COLOUR_LABELS and col_c not in state["variant_colours"]:
                            state["variant_colours"].append(col_c)
                    sz = item.get("brandSize") or item.get("size") or item.get("sizeName")
                    if isinstance(sz, str):
                        sz_c = html.unescape(sz).strip()
                        if sz_c and len(sz_c) <= 25 and sz_c.lower() not in _IGNORED_SIZE_LABELS and sz_c not in state["variant_sizes"]:
                            state["variant_sizes"].append(sz_c)

            if isinstance(v, (dict, list)):
                stack.append((v, depth + 1))

    return state


def _merge_embedded_state(
    state: dict[str, Any],
    specifications: dict[str, str],
    kv_pairs: list[str],
    composition: dict[str, str],
    sizes: list[str],
    available_colours: list[str],
    selected_colour: str | None,
) -> tuple[list[str], list[dict[str, str]], str | None, str | None]:
    """Merge embedded JSON state into specs/kv/composition/sizes/colours & extra dark_data."""
    seen_pairs = set(kv_pairs)
    extra_accordions: list[dict[str, str]] = []
    extra_care: list[str] = []
    extra_comp: list[str] = []

    def _add_kv(k: str, v: str, *, is_comp: bool = False) -> None:
        key = re.sub(r"\s+", " ", k).strip().rstrip(":").strip()
        val = re.sub(r"\s+", " ", v).strip()
        if not key or not val or len(key) > 60:
            return
        pair = f"{key}={val}"
        if pair not in seen_pairs:
            seen_pairs.add(pair)
            kv_pairs.append(pair)
        if key not in specifications:
            specifications[key] = val
        elif val not in specifications[key]:
            specifications[key] = f"{specifications[key]}; {val}"
        if is_comp or _COMPOSITION_KEY_RE.search(key):
            if key not in composition:
                composition[key] = val
            elif val not in composition[key]:
                composition[key] = f"{composition[key]}; {val}"

    if state.get("product_type") and "Product type" not in specifications:
        _add_kv("Product type", state["product_type"])

    for care_block in state.get("care_info") or []:
        flat = re.sub(r"\s+", " ", care_block).strip()
        if flat:
            _add_kv("Care", flat)
            extra_care.append(flat)
            extra_accordions.append({"heading": "Care", "body": flat})

    for mat_block in state.get("materials_info") or []:
        parsed_any_kv = False
        # Split multiline OR comma-delimited `Part: Value` clauses without breaking inner % lists
        segments = re.split(r"[\r\n]+|,\s*(?=[A-Za-z][A-Za-z /&'-]{1,25}:\s)", mat_block)
        for seg in segments:
            seg_c = seg.strip().rstrip(".")
            if not seg_c:
                continue
            m = _KV_LINE_RE.match(seg_c)
            if m:
                _add_kv(m.group(1), m.group(2), is_comp=True)
                parsed_any_kv = True
        flat = re.sub(r"\s+", " ", mat_block).strip()
        if not parsed_any_kv and flat:
            _add_kv("Materials", flat, is_comp=True)
        if flat:
            extra_comp.append(flat)
            extra_accordions.append({"heading": "Materials & Composition", "body": flat})

    for sf_block in state.get("size_and_fit") or []:
        for line in sf_block.splitlines():
            line_c = line.strip()
            if not line_c:
                continue
            m = _KV_LINE_RE.match(line_c)
            if m:
                _add_kv(m.group(1), m.group(2))
        flat = re.sub(r"\s+", " ", sf_block).strip()
        if flat:
            extra_accordions.append({"heading": "Size & Fit", "body": flat})

    for c in state.get("variant_colours") or []:
        if c not in available_colours:
            available_colours.append(c)
    if selected_colour is None and len(available_colours) == 1:
        selected_colour = available_colours[0]

    if not sizes:
        for s in state.get("variant_sizes") or []:
            if s not in sizes:
                sizes.append(s)

    return (
        list(state.get("description_bullets") or []),
        extra_accordions,
        "; ".join(extra_care) if extra_care else None,
        "; ".join(extra_comp) if extra_comp else None,
    )


def parse_html_page(url: str, html_content: str) -> ParsedPage:
    """Build a ParsedPage context once per local PDP HTML snapshot."""
    soup = BeautifulSoup(html_content, "lxml")
    try:
        lxml_tree = lxml_html.fromstring(html_content)
    except Exception:
        lxml_tree = None

    title_el = soup.find("title")
    title = (
        re.sub(r"\s+", " ", html.unescape(title_el.get_text(" ", strip=True))).strip()
        if title_el
        else None
    )

    json_ld_objects = _extract_json_ld(soup)
    meta_tags, canonical_url = _extract_meta(soup, url)
    breadcrumbs = _extract_breadcrumbs(soup, json_ld_objects)
    specifications, kv_pairs, duplicate_spec_keys, composition = _extract_specs(soup)
    sizes = _extract_sizes(soup)
    selected_colour = _extract_selected_colour(soup)
    available_colours = _extract_colours(soup)

    embedded_state = _extract_embedded_product_state(soup)
    emb_bullets, emb_acc, emb_care, emb_comp = _merge_embedded_state(
        embedded_state,
        specifications,
        kv_pairs,
        composition,
        sizes,
        available_colours,
        selected_colour,
    )
    if selected_colour is None and len(available_colours) == 1:
        selected_colour = available_colours[0]

    gallery_images = _extract_gallery_images(soup, json_ld_objects, meta_tags, url)
    rating, review_count = _extract_rating_and_reviews(soup, json_ld_objects)
    dark_data = _extract_dark_data(soup, url, kv_pairs, json_ld_objects, composition)

    if emb_bullets:
        existing_bullets = list(dark_data.get("product_bullets") or [])
        for b in emb_bullets:
            if b not in existing_bullets:
                existing_bullets.append(b)
        dark_data["product_bullets"] = existing_bullets
    if emb_acc:
        existing_acc = list(dark_data.get("accordions") or [])
        seen_sigs = {(a.get("heading", "").lower(), a.get("body", "")[:80]) for a in existing_acc}
        for acc in emb_acc:
            sig = (acc["heading"].lower(), acc["body"][:80])
            if sig not in seen_sigs:
                seen_sigs.add(sig)
                existing_acc.append(acc)
        dark_data["accordions"] = existing_acc
    if emb_care and not dark_data.get("care_text"):
        dark_data["care_text"] = emb_care
    if emb_comp and not dark_data.get("composition_text"):
        dark_data["composition_text"] = emb_comp

    measurements, fit_notes = _extract_measurements_and_fit(soup, kv_pairs, dark_data)

    page = ParsedPage(
        url=url,
        soup=soup,
        lxml_tree=lxml_tree,
        url_slug=_extract_url_slug(url),
        title=title,
        canonical_url=canonical_url,
        json_ld_objects=json_ld_objects,
        meta_tags=meta_tags,
        breadcrumbs=breadcrumbs,
        specifications=specifications,
        duplicate_spec_keys=duplicate_spec_keys,
        composition=composition,
        measurements=measurements,
        fit_and_sizing_notes=fit_notes,
        kv_pairs=kv_pairs,
        sizes=sizes,
        selected_colour=selected_colour,
        available_colours=available_colours,
        gallery_images=gallery_images,
        rating=rating,
        review_count=review_count,
        dark_data=dark_data,
    )
    try:
        from darkdata_scraper.extraction.brand_utils import extract_seller_names

        page.seller_names = extract_seller_names(page)
    except Exception:
        page.seller_names = []
    return page
