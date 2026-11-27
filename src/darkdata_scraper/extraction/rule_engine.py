"""Declarative YAML extraction rule engine with inheritance, provenance matching, and hooks."""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any, Callable

import yaml

from darkdata_scraper.config import DEFAULT_RULES_PATH
from darkdata_scraper.extraction.pre_extractors import (
    _COMPOSITION_KEY_RE,
    ParsedPage,
    _in_chrome,
)
from darkdata_scraper.extraction.transforms import apply_transforms

CustomExtractorFn = Callable[[ParsedPage], Any]
_CUSTOM_EXTRACTORS: dict[str, CustomExtractorFn] = {}


def register_extractor(name: str) -> Callable[[CustomExtractorFn], CustomExtractorFn]:
    """Decorator to register custom Python extraction hooks usable in rules YAML."""

    def _decorator(fn: CustomExtractorFn) -> CustomExtractorFn:
        _CUSTOM_EXTRACTORS[name] = fn
        return fn

    return _decorator


def _load_rules_recursive(target: Path, visited: set[Path]) -> dict[str, Any]:
    resolved = target.resolve()
    if resolved in visited or not resolved.exists():
        return {"fields": {}}
    visited.add(resolved)

    data = yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}
    extends_ref = data.get("extends")
    merged_fields: dict[str, Any] = {}
    if isinstance(extends_ref, str) and extends_ref.strip():
        parent_path = resolved.parent / extends_ref.strip()
        parent_rules = _load_rules_recursive(parent_path, visited)
        merged_fields.update(parent_rules.get("fields", {}) or {})

    child_fields = data.get("fields", {}) or {}
    merged_fields.update(child_fields)
    result = dict(data)
    result["fields"] = merged_fields
    return result


def load_rules(
    rules_path: Path | None = None,
    site_override_path: Path | None = None,
) -> dict[str, Any]:
    """Load extraction rules YAML and non-destructively merge an optional per-site override."""
    target = rules_path if rules_path is not None else DEFAULT_RULES_PATH
    base = _load_rules_recursive(target, set())
    if site_override_path is None or not site_override_path.exists():
        return base

    override = yaml.safe_load(site_override_path.read_text(encoding="utf-8")) or {}
    if not isinstance(override, dict):
        return base

    merged = dict(base)
    merged_fields: dict[str, Any] = {
        k: (dict(v) if isinstance(v, dict) else v)
        for k, v in (base.get("fields") or {}).items()
    }
    for fname, spec in (override.get("fields") or {}).items():
        if not isinstance(spec, dict):
            continue
        existing = merged_fields.get(fname)
        if isinstance(existing, dict):
            combined = dict(existing)
            override_sources = list(spec.get("sources") or [])
            base_sources = list(existing.get("sources") or [])
            combined["sources"] = override_sources + base_sources
            if "transforms" in spec:
                combined["transforms"] = list(spec["transforms"])
            if "required" in spec:
                combined["required"] = bool(spec["required"])
            merged_fields[fname] = combined
        else:
            merged_fields[fname] = dict(spec)

    merged["fields"] = merged_fields
    base_kv = list(base.get("spec_kv_rules") or [])
    extra_kv = list(override.get("spec_kv_rules") or [])
    if base_kv or extra_kv:
        merged["spec_kv_rules"] = base_kv + extra_kv
    return merged


def _walk_json_path(cursor: Any, parts: list[str]) -> Any:
    """Walk a dot-separated key/index path through nested dicts/lists."""
    for part in parts:
        if isinstance(cursor, list):
            if part.isdigit() and int(part) < len(cursor):
                cursor = cursor[int(part)]
            elif cursor:
                cursor = cursor[0].get(part) if isinstance(cursor[0], dict) else None
            else:
                cursor = None
        elif isinstance(cursor, dict):
            cursor = cursor.get(part)
        else:
            cursor = None
        if cursor is None:
            return None
    return cursor


def _lookup_json_ld(objects: list[dict[str, Any]], path: str) -> Any:
    """Resolve dot-path like 'Product.offers.0.price' across parsed JSON-LD objects."""
    parts = [p for p in path.split(".") if p]
    if not parts:
        return None
    target_type = parts[0]
    rest = parts[1:]

    for obj in objects:
        obj_type = obj.get("@type")
        type_list = obj_type if isinstance(obj_type, list) else [obj_type]
        type_matches = target_type in type_list or (
            target_type == "Product" and "ProductGroup" in type_list
        )
        if not type_matches:
            continue
        found = _walk_json_path(obj, rest)
        if found is not None:
            return found
    return None


def _extract_css_kv_pairs(soup: Any, spec: dict[str, Any]) -> dict[str, str]:
    """Extract key/value pairs from repeated custom DOM containers."""
    container_sel = str(spec.get("container") or "").strip()
    key_sel = str(spec.get("key_selector") or "").strip()
    val_sel = str(spec.get("value_selector") or "").strip()
    if not (container_sel and key_sel and val_sel):
        return {}

    result: dict[str, str] = {}
    for row in soup.select(container_sel):
        if _in_chrome(row):
            continue
        k_el = row.select_one(key_sel)
        v_el = row.select_one(val_sel)
        if k_el is None or v_el is None:
            continue
        key = re.sub(r"\s+", " ", html.unescape(k_el.get_text(" ", strip=True))).strip().rstrip(":").strip()
        val = re.sub(r"\s+", " ", html.unescape(v_el.get_text(" ", strip=True))).strip()
        if not key or not val or len(key) > 60:
            continue
        if key in result and val not in result[key]:
            result[key] = f"{result[key]}; {val}"
        elif key not in result:
            result[key] = val
    return result


def apply_site_kv_rules(page: ParsedPage, rules: dict[str, Any]) -> None:
    """Apply site-specific `spec_kv_rules` into ParsedPage specs, kv_pairs, and composition."""
    kv_rules = rules.get("spec_kv_rules") or []
    if not isinstance(kv_rules, list) or not kv_rules:
        return

    seen_pairs = set(page.kv_pairs)
    for rule in kv_rules:
        if not isinstance(rule, dict):
            continue
        pairs = _extract_css_kv_pairs(page.soup, rule)
        for key, val in pairs.items():
            pair = f"{key}={val}"
            if pair not in seen_pairs:
                seen_pairs.add(pair)
                page.kv_pairs.append(pair)
            if key in page.specifications and val not in page.specifications[key]:
                page.specifications[key] = f"{page.specifications[key]}; {val}"
            elif key not in page.specifications:
                page.specifications[key] = val
            if _COMPOSITION_KEY_RE.search(key):
                if key in page.composition and val not in page.composition[key]:
                    page.composition[key] = f"{page.composition[key]}; {val}"
                elif key not in page.composition:
                    page.composition[key] = val


def _eval_script_json(page: ParsedPage, src: dict[str, Any]) -> Any:
    """Extract JSON from an inline <script> tag and walk an optional dot-path."""
    script_id = src.get("script_id")
    selector = src.get("selector")
    regex_pat = src.get("regex")
    path_str = str(src.get("path") or "").strip()

    candidates = []
    if script_id:
        el = page.soup.find("script", id=str(script_id))
        if el is not None:
            candidates.append(el)
    elif selector:
        el = page.soup.select_one(str(selector))
        if el is not None:
            candidates.append(el)
    else:
        candidates = list(page.soup.find_all("script"))

    compiled_re = re.compile(str(regex_pat), re.S) if regex_pat else None
    parts = [p for p in path_str.split(".") if p] if path_str else []

    for script in candidates:
        raw = (script.string or script.get_text() or "").strip()
        if not raw:
            continue
        payload_str = raw
        if compiled_re is not None:
            m = compiled_re.search(raw)
            if not m:
                continue
            payload_str = m.group(1) if m.groups() else m.group(0)
        try:
            data = json.loads(payload_str)
        except json.JSONDecodeError:
            continue
        val = _walk_json_path(data, parts) if parts else data
        if val is not None:
            return val
    return None


def _eval_spec_table(page: ParsedPage, src: dict[str, Any]) -> Any:
    keys = src.get("keys")
    key_contains = src.get("key_contains")
    join_all = bool(src.get("join_all", False))

    if not keys and not key_contains:
        return page.specifications or None

    if keys:
        lowered = {k.lower(): v for k, v in page.specifications.items()}
        matches = []
        for k in keys:
            val = lowered.get(str(k).lower())
            if val:
                if not join_all:
                    return val
                matches.append(f"{k}: {val}")
        if matches:
            return "; ".join(matches)

    if key_contains:
        needles = [str(n).lower() for n in key_contains]
        matched_pairs: list[str] = []
        for spec_k, spec_v in page.specifications.items():
            k_low = spec_k.lower()
            if any(needle in k_low for needle in needles):
                if not join_all:
                    return f"{spec_k}: {spec_v}"
                matched_pairs.append(f"{spec_k}: {spec_v}")
        if matched_pairs:
            return "; ".join(matched_pairs)

    return None


def _eval_evidence_regex(page: ParsedPage, src: dict[str, Any]) -> str | None:
    raw_patterns = src.get("patterns") or (
        [src["pattern"]] if src.get("pattern") else []
    )
    if not raw_patterns:
        return None
    compiled = [re.compile(str(p), re.I) for p in raw_patterns]

    hits: list[str] = []
    for zone, text in page.evidence_zones():
        if any(pat.search(text) for pat in compiled):
            tagged = f"[{zone}] {text}"
            if tagged not in hits:
                hits.append(tagged)
    return "; ".join(hits) if hits else None


def _eval_source(page: ParsedPage, src: dict[str, Any]) -> Any:
    src_type = src.get("type")

    if src_type == "json_ld":
        return _lookup_json_ld(page.json_ld_objects, str(src.get("path", "")))

    if src_type == "meta":
        key = str(src.get("name", "")).strip().lower()
        return page.meta_tags.get(key)

    if src_type == "css":
        selector = str(src.get("selector", ""))
        if not selector:
            return None
        el = page.soup.select_one(selector)
        if el is None:
            return None
        attr = src.get("attr")
        if attr:
            val = el.get(attr)
            return val if not isinstance(val, list) else " ".join(val)
        return el.get_text(" ", strip=True) or None

    if src_type == "css_all":
        selector = str(src.get("selector", ""))
        if not selector:
            return None
        attr = src.get("attr")
        items: list[str] = []
        for el in page.soup.select(selector):
            if _in_chrome(el):
                continue
            raw = el.get(attr) if attr else el.get_text(" ", strip=True)
            if isinstance(raw, list):
                raw = " ".join(raw)
            txt = re.sub(r"\s+", " ", html.unescape(str(raw or ""))).strip()
            if txt and txt not in items:
                items.append(txt)
        return items or None

    if src_type == "css_kv":
        kv = _extract_css_kv_pairs(page.soup, src)
        return kv or None

    if src_type == "script_json":
        return _eval_script_json(page, src)

    if src_type == "xpath":
        expr = str(src.get("expr", ""))
        if not expr or page.lxml_tree is None:
            return None
        matches = page.lxml_tree.xpath(expr)
        if not matches:
            return None
        first = matches[0]
        if isinstance(first, str):
            return first.strip() or None
        if hasattr(first, "text_content"):
            return first.text_content().strip() or None
        return str(first)

    if src_type == "spec_table":
        return _eval_spec_table(page, src)

    if src_type == "evidence_regex":
        return _eval_evidence_regex(page, src)

    if src_type == "pre_extracted":
        attr_name = str(src.get("attr", "")).strip()
        if not attr_name:
            return None
        val = getattr(page, attr_name, None)
        return val if val not in (None, "", [], {}) else None

    if src_type == "regex":
        pattern = str(src.get("pattern", ""))
        if not pattern:
            return None
        text = page.soup.get_text(" ", strip=True)
        m = re.search(pattern, text)
        if not m:
            return None
        return m.group(1) if m.groups() else m.group(0)

    if src_type == "custom":
        hook_name = str(src.get("name", ""))
        fn = _CUSTOM_EXTRACTORS.get(hook_name)
        return fn(page) if fn is not None else None

    return None


def evaluate_rules(
    page: ParsedPage,
    rules: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Evaluate all configured fields against a ParsedPage with ordered fallback chains."""
    fields_cfg: dict[str, Any] = rules.get("fields", {}) or {}
    extracted: dict[str, Any] = {}
    missing_required: list[str] = []

    for field_name, spec in fields_cfg.items():
        if not isinstance(spec, dict):
            continue
        sources = spec.get("sources", []) or []
        transforms = spec.get("transforms", []) or []
        required = bool(spec.get("required", False))

        value: Any = None
        for src in sources:
            if not isinstance(src, dict):
                continue
            raw_val = _eval_source(page, src)
            if raw_val is None or raw_val == "" or raw_val == {} or raw_val == []:
                continue
            transformed = apply_transforms(raw_val, transforms, base_url=page.url)
            if transformed is not None and transformed != "" and transformed != {} and transformed != []:
                value = transformed
                break

        extracted[field_name] = value
        if required and (value is None or value == "" or value == {} or value == []):
            missing_required.append(field_name)

    return extracted, missing_required
