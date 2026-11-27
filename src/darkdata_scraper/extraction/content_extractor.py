"""Stage 3 coordinator: parses locally persisted raw HTML files offline."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any, Callable

from darkdata_scraper.config import (
    LLMConfig,
    RunContext,
    site_rules_path_for_url,
)
from darkdata_scraper.extraction.exporters import export_extraction_outputs
from darkdata_scraper.extraction.pre_extractors import parse_html_page
from darkdata_scraper.extraction.rule_engine import (
    apply_site_kv_rules,
    evaluate_rules,
    load_rules,
)
from darkdata_scraper.models import ExtractionQAReport, ProductRecord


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


def _run_extraction_pass(
    run_ctx: RunContext,
    latest_success: dict[str, dict[str, Any]],
    sampled_meta: dict[str, dict[str, Any]],
    rules_path: Path | None,
    site_override_path: Path | None,
) -> tuple[ExtractionQAReport, int]:
    rules = load_rules(rules_path, site_override_path=site_override_path)
    field_names = list((rules.get("fields") or {}).keys())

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
            ProductRecord(
                sample_index=meta.get("sample_index"),
                rank=meta.get("rank"),
                segment=meta.get("segment"),
                source_url=url,
                final_url=manifest_rec.get("final_url"),
                url_slug=extracted_fields.get("url_slug") or page.url_slug,
                html_path=manifest_rec["html_path"],
                title=page.title,
                product_name=extracted_fields.get("product_name"),
                brand=extracted_fields.get("brand"),
                sku=extracted_fields.get("sku"),
                retailer_product_type=extracted_fields.get("retailer_product_type"),
                price=extracted_fields.get("price"),
                original_price=extracted_fields.get("original_price"),
                currency=extracted_fields.get("currency"),
                colour=extracted_fields.get("colour"),
                available_colours=extracted_fields.get("available_colours") or page.available_colours,
                sizes=extracted_fields.get("sizes") or page.sizes,
                breadcrumbs=page.breadcrumbs,
                primary_image_url=extracted_fields.get("primary_image_url"),
                gallery_images=extracted_fields.get("gallery_images") or page.gallery_images,
                rating=extracted_fields.get("rating") if extracted_fields.get("rating") is not None else page.rating,
                review_count=(
                    extracted_fields.get("review_count")
                    if extracted_fields.get("review_count") is not None
                    else page.review_count
                ),
                description=extracted_fields.get("description")
                or page.dark_data.get("description_text"),
                specifications=extracted_fields.get("specifications") or page.specifications,
                composition=page.composition,
                measurements=page.measurements,
                fit_and_sizing_notes=page.fit_and_sizing_notes,
                duplicate_spec_keys=page.duplicate_spec_keys,
                kv_pairs=page.kv_pairs,
                extracted_fields=extracted_fields,
                dark_data=page.dark_data,
                missing_required_fields=missing_req,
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
    site_rules_dir: Path | None = None,
    llm_config: LLMConfig | None = None,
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
    candidate_override = (
        site_rules_path_for_url(first_url, site_rules_dir=site_rules_dir)
        if first_url
        else None
    )
    had_cached_override = bool(candidate_override and candidate_override.exists())

    base_label = rules_path.name if rules_path else "default_pdp_rules.yaml"
    if had_cached_override and candidate_override is not None:
        _emit(f"Loaded {base_label} + cached site rules ({candidate_override.name})")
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

    if had_cached_override and candidate_override is not None:
        qa_report.site_rules_used = candidate_override.name
        qa_report.llm_synthesis_status = "cached_override"
    elif auto_synthesize:
        from darkdata_scraper.extraction.rule_synthesizer import (
            should_synthesize,
            synthesize_site_rules_for_run,
        )

        if should_synthesize(qa_report):
            cfg = llm_config or LLMConfig()
            if not cfg.configured:
                _emit("Extraction gaps detected; skipping LLM rule synthesis (OPENAI_API_KEY not set in .env)")
                qa_report.llm_synthesis_status = "skipped_no_api_key"
            else:
                try:
                    syn = synthesize_site_rules_for_run(
                        run_ctx,
                        base_rules_path=rules_path,
                        site_rules_dir=site_rules_dir,
                        llm_config=cfg,
                        force=False,
                        on_event=on_event,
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
                        _emit(f"Re-extracted {qa_report.total_pages} products with cached {candidate_override.name}")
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
