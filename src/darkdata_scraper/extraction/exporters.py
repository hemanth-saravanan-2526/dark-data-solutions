"""Exporters for extracted product records (JSONL, CSV) and QA fill-rate reporting."""

from __future__ import annotations

import csv
import json
from typing import Any

from darkdata_scraper.config import RunContext
from darkdata_scraper.models import ExtractionQAReport, ProductRecord


def _flatten_value(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, (list, dict)):
        return json.dumps(val, ensure_ascii=False)
    return str(val)


_NUMERIC_QA_FIELDS = frozenset({"price", "original_price", "rating", "review_count"})


def build_qa_report(records: list[ProductRecord], field_names: list[str]) -> ExtractionQAReport:
    """Compute per-field fill counts, fill rates (%), and missing required diagnostics."""
    total = len(records)
    fill_counts: dict[str, int] = {f: 0 for f in field_names}
    missing_by_url: dict[str, list[str]] = {}

    for rec in records:
        rec_missing = list(rec.missing_required_fields or [])
        for fname in field_names:
            if fname in _NUMERIC_QA_FIELDS:
                if getattr(rec, fname, None) is not None:
                    fill_counts[fname] += 1
                elif fname == "price" and "price" not in rec_missing:
                    rec_missing.append("price")
            else:
                val = rec.extracted_fields.get(fname)
                if val is not None and val != "" and val != {} and val != []:
                    fill_counts[fname] += 1
        if rec_missing:
            missing_by_url[rec.source_url] = rec_missing

    fill_rates = {
        fname: round((count / total) * 100.0, 2) if total else 0.0
        for fname, count in fill_counts.items()
    }

    return ExtractionQAReport(
        total_pages=total,
        pages_with_missing_required=len(missing_by_url),
        field_fill_counts=fill_counts,
        field_fill_rates_pct=fill_rates,
        missing_required_by_url=missing_by_url,
    )


def export_extraction_outputs(
    run_ctx: RunContext,
    records: list[ProductRecord],
    field_names: list[str],
) -> ExtractionQAReport:
    """Write extracted_products.jsonl, extracted_products.csv, and extraction_qa_report.json."""
    run_ctx.ensure_dirs()

    with run_ctx.extracted_jsonl_path.open("w", encoding="utf-8") as jf:
        for rec in records:
            jf.write(rec.model_dump_json() + "\n")

    base_cols = [
        "sample_index",
        "rank",
        "segment",
        "source_url",
        "final_url",
        "url_slug",
        "sku",
        "title",
        "product_name",
        "brand",
        "retailer_product_type",
        "price",
        "original_price",
        "currency",
        "colour",
        "available_colours",
        "sizes",
        "breadcrumbs",
        "rating",
        "review_count",
        "primary_image_url",
        "description",
        "composition",
        "measurements",
        "fit_and_sizing_notes",
        "duplicate_spec_keys",
        "kv_pairs",
        "missing_required_fields",
    ]
    extra_cols = [
        f
        for f in field_names
        if f not in base_cols and f not in {"specifications", "gallery_images"}
    ]
    all_cols = base_cols + extra_cols + ["specifications", "gallery_images", "dark_data"]

    with run_ctx.extracted_csv_path.open("w", encoding="utf-8", newline="") as cf:
        writer = csv.DictWriter(cf, fieldnames=all_cols)
        writer.writeheader()
        for rec in records:
            row: dict[str, str] = {
                "sample_index": _flatten_value(rec.sample_index),
                "rank": _flatten_value(rec.rank),
                "segment": _flatten_value(rec.segment),
                "source_url": rec.source_url,
                "final_url": _flatten_value(rec.final_url),
                "url_slug": _flatten_value(rec.url_slug),
                "sku": _flatten_value(rec.sku),
                "title": _flatten_value(rec.title),
                "product_name": _flatten_value(rec.product_name),
                "brand": _flatten_value(rec.brand),
                "retailer_product_type": _flatten_value(rec.retailer_product_type),
                "price": _flatten_value(rec.price),
                "original_price": _flatten_value(rec.original_price),
                "currency": _flatten_value(rec.currency),
                "colour": _flatten_value(rec.colour),
                "available_colours": _flatten_value(rec.available_colours),
                "sizes": _flatten_value(rec.sizes),
                "breadcrumbs": _flatten_value(rec.breadcrumbs),
                "rating": _flatten_value(rec.rating),
                "review_count": _flatten_value(rec.review_count),
                "primary_image_url": _flatten_value(rec.primary_image_url),
                "description": _flatten_value(rec.description),
                "composition": _flatten_value(rec.composition),
                "measurements": _flatten_value(rec.measurements),
                "fit_and_sizing_notes": _flatten_value(rec.fit_and_sizing_notes),
                "duplicate_spec_keys": _flatten_value(rec.duplicate_spec_keys),
                "kv_pairs": _flatten_value(rec.kv_pairs),
                "missing_required_fields": _flatten_value(rec.missing_required_fields),
                "specifications": _flatten_value(rec.specifications),
                "gallery_images": _flatten_value(rec.gallery_images),
                "dark_data": _flatten_value(rec.dark_data),
            }
            for col in extra_cols:
                row[col] = _flatten_value(rec.extracted_fields.get(col))
            writer.writerow(row)

    qa_report = build_qa_report(records, field_names)
    run_ctx.extraction_qa_path.write_text(
        qa_report.model_dump_json(indent=2),
        encoding="utf-8",
    )
    return qa_report
