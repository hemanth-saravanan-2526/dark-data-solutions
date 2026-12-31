"""Stage 3 coordinator: parses locally persisted raw HTML files offline."""

from __future__ import annotations

import gzip
import json
import re
from pathlib import Path
from typing import Any, Callable

from darkdata_scraper.config import (
    LLMConfig,
    RunContext,
    site_rules_path_for_url,
)
from darkdata_scraper.extraction.brand_utils import resolve_product_brand, strip_site_suffix
from darkdata_scraper.extraction.exporters import export_extraction_outputs
from darkdata_scraper.extraction.pre_extractors import parse_html_page
from darkdata_scraper.extraction.rule_engine import (
    apply_site_kv_rules,
    evaluate_rules,
    load_rules,
)
from darkdata_scraper.extraction.transforms import transform_absolute_url
from darkdata_scraper.models import ExtractionQAReport, ProductRecord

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


def _clean_brand_candidate(raw: Any) -> str | None:
    if isinstance(raw, dict):
        raw = raw.get("name") or raw.get("label") or raw.get("brand")
    if isinstance(raw, list):
        for item in raw:
            val = _clean_brand_candidate(item)
            if val:
                return val
        return None
    if raw is None:
        return None
    s = re.sub(r"\s+", " ", str(raw)).strip()
    if not s or len(s) > 60 or s.lower() in _PLACEHOLDER_BRANDS:
        return None
    return s


def _extract_brand_scalar(
    raw_brand: Any,
    page: Any,
    *,
    product_name: str | None = None,
    url: str = "",
    known_brands: list[str] | None = None,
) -> str | None:
    return resolve_product_brand(
        raw_brand,
        product_name=product_name,
        page=page,
        url=url,
        known_brands=known_brands,
        seller_names=getattr(page, "seller_names", None),
    )


def _load_known_brands_from_filters(run_ctx: RunContext) -> list[str]:
    if not run_ctx.listing_filters_path.exists():
        return []
    try:
        raw_filters = json.loads(run_ctx.listing_filters_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(raw_filters, list):
        return []
    brand_tokens = ("brand", "marke", "marca", "marque", "merk")
    out: list[str] = []
    seen: set[str] = set()
    for facet in raw_filters:
        if not isinstance(facet, dict):
            continue
        f_name = str(facet.get("name") or "").lower()
        if any(tok in f_name for tok in brand_tokens):
            for opt in facet.get("options") or []:
                s = str(opt).strip()
                if len(s) >= 2 and s.lower() not in seen:
                    seen.add(s.lower())
                    out.append(s)
    return out


def _resolve_primary_image_url(
    raw_img: Any,
    base_url: str,
    gallery_images: list[str],
) -> str | None:
    cand = transform_absolute_url(raw_img, base_url=base_url)
    if cand:
        return cand
    for g in gallery_images:
        cand_g = transform_absolute_url(g, base_url=base_url)
        if cand_g:
            return cand_g
    return None


def _load_sampled_meta(meta_path: Path) -> dict[str, dict[str, Any]]:
    if not meta_path.exists():
        return {}
    mapping: dict[str, dict[str, Any]] = {}
    for line in meta_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if obj.get("url"):
                mapping[obj["url"]] = obj
        except json.JSONDecodeError:
            continue
    return mapping


def _read_html_file(path: Path) -> str:
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as gz:
            return gz.read()
    return path.read_text(encoding="utf-8", errors="replace")


def _coerce_str_scalar(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, list):
        parts = [str(x).strip() for x in val if x is not None and str(x).strip()]
        return ", ".join(parts) if parts else None
    if isinstance(val, dict):
        parts = [f"{k}: {v}" for k, v in val.items() if k and v is not None and str(v).strip()]
        return "; ".join(parts) if parts else None
    s = str(val).strip()
    return s or None


def _coerce_str_list(val: Any, fallback: list[str]) -> list[str]:
    if not val:
        return list(fallback)
    items = val if isinstance(val, list) else [val]
    cleaned: list[str] = []
    seen: set[str] = set()
    for it in items:
        s = str(it).strip()
        if s and s not in seen:
            seen.add(s)
            cleaned.append(s)
    return cleaned or list(fallback)


def _coerce_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    m = re.search(r"-?\d+(?:[.,]\d+)?", str(val).replace(",", ""))
    return float(m.group(0)) if m else None


def _coerce_int(val: Any) -> int | None:
    f = _coerce_float(val)
    return int(round(f)) if f is not None else None


def _coerce_specifications(
    raw_specs: Any,
    page: Any,
    dark_data: dict[str, Any],
    kv_pairs: list[str],
) -> dict[str, str]:
    """Ensure specifications is always dict[str, str]; route plain bullets into dark_data."""
    specs: dict[str, str] = {}
    for k, v in (getattr(page, "specifications", None) or {}).items():
        ks, vs = str(k).strip(), str(v).strip()
        if ks and vs:
            specs[ks] = vs

    if isinstance(raw_specs, dict):
        for k, v in raw_specs.items():
            ks, vs = str(k).strip(), str(v).strip()
            if ks and vs:
                specs[ks] = vs
        return specs

    lines: list[str] = []
    if isinstance(raw_specs, list):
        lines = [str(x).strip() for x in raw_specs if x is not None and str(x).strip()]
    elif isinstance(raw_specs, str) and raw_specs.strip():
        lines = [ln.strip() for ln in re.split(r"[\r\n;•]+", raw_specs) if ln.strip()]

    if lines:
        bullets = list(dark_data.get("product_bullets") or [])
        for line in lines:
            if ":" in line:
                k_part, v_part = line.split(":", 1)
                k_clean, v_clean = k_part.strip(), v_part.strip()
                if k_clean and v_clean and len(k_clean) <= 45:
                    specs[k_clean] = v_clean
                    pair_str = f"{k_clean}={v_clean}"
                    if pair_str not in kv_pairs:
                        kv_pairs.append(pair_str)
                    continue
            if line not in bullets:
                bullets.append(line)
        if bullets:
            dark_data["product_bullets"] = bullets
    return specs


def build_product_record(
    url: str,
    manifest_rec: dict[str, Any],
    page: Any,
    extracted_fields: dict[str, Any],
    missing_req: list[str],
    meta: dict[str, Any],
    *,
    known_brands: list[str] | None = None,
) -> ProductRecord:
    """Safely build a schema-validated ProductRecord with generic type coercion."""
    dark_data = dict(page.dark_data or {})
    page_sellers = list(getattr(page, "seller_names", None) or [])
    if page_sellers and "seller_names" not in dark_data:
        dark_data["seller_names"] = page_sellers
    kv_pairs = list(page.kv_pairs or [])
    specs = _coerce_specifications(
        extracted_fields.get("specifications"),
        page,
        dark_data,
        kv_pairs,
    )

    final_url = manifest_rec.get("final_url") or url
    clean_name = strip_site_suffix(
        _coerce_str_scalar(extracted_fields.get("product_name")),
        url=final_url,
    )
    clean_title = strip_site_suffix(page.title, url=final_url)
    resolved_brand = _extract_brand_scalar(
        extracted_fields.get("brand"),
        page,
        product_name=clean_name or clean_title,
        url=final_url,
        known_brands=known_brands,
    )

    gallery_imgs = _coerce_str_list(
        extracted_fields.get("gallery_images"), page.gallery_images
    )
    return ProductRecord(
        sample_index=meta.get("sample_index"),
        rank=meta.get("rank"),
        segment=meta.get("segment"),
        source_url=url,
        final_url=manifest_rec.get("final_url"),
        url_slug=_coerce_str_scalar(extracted_fields.get("url_slug")) or page.url_slug,
        html_path=manifest_rec["html_path"],
        title=clean_title,
        product_name=clean_name,
        brand=resolved_brand,
        sku=_coerce_str_scalar(extracted_fields.get("sku")),
        retailer_product_type=_coerce_str_scalar(extracted_fields.get("retailer_product_type")),
        price=_coerce_float(extracted_fields.get("price")),
        original_price=_coerce_float(extracted_fields.get("original_price")),
        currency=_coerce_str_scalar(extracted_fields.get("currency")),
        colour=_coerce_str_scalar(extracted_fields.get("colour")),
        available_colours=_coerce_str_list(
            extracted_fields.get("available_colours"), page.available_colours
        ),
        sizes=_coerce_str_list(extracted_fields.get("sizes"), page.sizes),
        breadcrumbs=page.breadcrumbs,
        primary_image_url=_resolve_primary_image_url(
            extracted_fields.get("primary_image_url"),
            manifest_rec.get("final_url") or url,
            gallery_imgs,
        ),
        gallery_images=gallery_imgs,
        rating=(
            _coerce_float(extracted_fields.get("rating"))
            if extracted_fields.get("rating") is not None
            else page.rating
        ),
        review_count=(
            _coerce_int(extracted_fields.get("review_count"))
            if extracted_fields.get("review_count") is not None
            else page.review_count
        ),
        description=(
            _coerce_str_scalar(extracted_fields.get("description"))
            or dark_data.get("description_text")
        ),
        specifications=specs,
        composition=page.composition,
        measurements=page.measurements,
        fit_and_sizing_notes=page.fit_and_sizing_notes,
        duplicate_spec_keys=page.duplicate_spec_keys,
        kv_pairs=kv_pairs,
        extracted_fields=extracted_fields,
        dark_data=dark_data,
        missing_required_fields=missing_req,
    )


def _run_extraction_pass(
    run_ctx: RunContext,
    latest_success: dict[str, dict[str, Any]],
    sampled_meta: dict[str, dict[str, Any]],
    rules_path: Path | None,
    site_override_path: Path | None,
) -> tuple[ExtractionQAReport, int]:
    rules = load_rules(rules_path, site_override_path=site_override_path)
    field_names = list((rules.get("fields") or {}).keys())
    known_brands = _load_known_brands_from_filters(run_ctx)

    records: list[ProductRecord] = []
    for url, manifest_rec in latest_success.items():
        html_file = run_ctx.run_dir / manifest_rec["html_path"]
        if not html_file.exists():
            continue

        html_content = _read_html_file(html_file)
        page = parse_html_page(url, html_content)
        apply_site_kv_rules(page, rules)
        extracted_fields, missing_req = evaluate_rules(page, rules)
        meta = sampled_meta.get(url, {})

        records.append(
            build_product_record(
                url,
                manifest_rec,
                page,
                extracted_fields,
                missing_req,
                meta,
                known_brands=known_brands,
            )
        )

    records.sort(key=lambda r: (r.sample_index is None, r.sample_index or 0))
    qa_report = export_extraction_outputs(run_ctx, records, field_names)
    return qa_report, len(records)


def extract_run_contents(
    run_ctx: RunContext,
    rules_path: Path | None = None,
    on_event: Callable[[str], None] | None = None,
    *,
    auto_synthesize: bool = False,
    always_synthesize: bool = False,
    per_run_rules: bool = False,
    site_rules_dir: Path | None = None,
    llm_config: LLMConfig | None = None,
    cost_tracker: Any = None,
) -> ExtractionQAReport:
    """
    Parse every successful HTML snapshot listed in fetch_manifest.jsonl offline
    and emit extracted_products.jsonl, extracted_products.csv, and extraction_qa_report.json.
    """
    def _emit(msg: str) -> None:
        if on_event is not None:
            on_event(msg)

    if not run_ctx.fetch_manifest_path.exists():
        raise FileNotFoundError(f"Fetch manifest not found: {run_ctx.fetch_manifest_path}")

    sampled_meta = _load_sampled_meta(run_ctx.sampled_meta_path)

    latest_success: dict[str, dict[str, Any]] = {}
    for line in run_ctx.fetch_manifest_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("ok") and rec.get("html_path") and rec.get("url"):
            latest_success[rec["url"]] = rec

    first_url = next(iter(latest_success), None)
    if per_run_rules:
        candidate_override: Path | None = run_ctx.synthesized_rules_path
    else:
        candidate_override = (
            site_rules_path_for_url(first_url, site_rules_dir=site_rules_dir)
            if first_url
            else None
        )
    had_cached_override = bool(candidate_override and candidate_override.exists())

    base_label = rules_path.name if rules_path else "default_pdp_rules.yaml"
    if had_cached_override and candidate_override is not None:
        _emit(f"Loaded {base_label} + site rules ({candidate_override.name})")
    else:
        _emit(f"Loaded extraction rules from {base_label}")

    qa_report, n_records = _run_extraction_pass(
        run_ctx,
        latest_success,
        sampled_meta,
        rules_path,
        candidate_override if had_cached_override else None,
    )
    _emit(f"Parsed {n_records} HTML snapshots; exporting JSONL, CSV, and QA report")

    should_run_llm = (auto_synthesize or always_synthesize) and (
        not had_cached_override or (always_synthesize and per_run_rules and not run_ctx.synthesized_rules_path.exists())
    )

    if had_cached_override and candidate_override is not None and not should_run_llm:
        qa_report.site_rules_used = candidate_override.name
        qa_report.llm_synthesis_status = "cached_override"
    elif should_run_llm:
        from darkdata_scraper.extraction.rule_synthesizer import (
            should_synthesize,
            synthesize_site_rules_for_run,
        )

        if always_synthesize or should_synthesize(qa_report):
            cfg = llm_config or LLMConfig()
            if not cfg.configured:
                _emit("Skipping LLM rule synthesis (OPENAI_API_KEY not set in .env)")
                qa_report.llm_synthesis_status = "skipped_no_api_key"
            else:
                try:
                    syn = synthesize_site_rules_for_run(
                        run_ctx,
                        base_rules_path=rules_path,
                        site_rules_dir=site_rules_dir,
                        output_path=candidate_override if per_run_rules else None,
                        llm_config=cfg,
                        force=per_run_rules,
                        always_run=always_synthesize,
                        on_event=on_event,
                        cost_tracker=cost_tracker,
                    )
                    qa_report.llm_synthesis_status = syn.status
                    if syn.status == "synthesized" and candidate_override is not None and candidate_override.exists():
                        qa_report, _ = _run_extraction_pass(
                            run_ctx,
                            latest_success,
                            sampled_meta,
                            rules_path,
                            candidate_override,
                        )
                        qa_report.site_rules_used = candidate_override.name
                        qa_report.llm_synthesis_status = "synthesized"
                        _emit(f"Re-extracted {qa_report.total_pages} products with {candidate_override.name}")
                except Exception as exc:
                    _emit(f"LLM rule synthesis failed safely (keeping deterministic output): {exc}")
                    qa_report.llm_synthesis_status = "error"
        else:
            qa_report.llm_synthesis_status = "not_needed"
    else:
        qa_report.llm_synthesis_status = "not_needed"

    run_ctx.extraction_qa_path.write_text(
        qa_report.model_dump_json(indent=2),
        encoding="utf-8",
    )
    return qa_report
