"""Real-time Brand & Merchant Approval updater for interactive dashboard enrichment."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

from darkdata_scraper.config import RunContext
from darkdata_scraper.phase2.dashboard_renderer import render_dashboard_html
from darkdata_scraper.phase2.metrics import compute_summary_metrics
from darkdata_scraper.phase2.models import (
    AfterAttributeState,
    ApprovalRecord,
    AuditedProduct,
    DashboardDataset,
)
from darkdata_scraper.phase2.search_simulator import grade_product_against_query
from darkdata_scraper.phase2.workbook_exporter import export_brand_approval_csv, export_phase2_workbooks


def _refresh_backend_artifacts(run_ctx: RunContext, dataset: DashboardDataset) -> None:
    """Regenerate standalone HTML, CSV, and Excel workbooks safely in the background."""
    try:
        render_dashboard_html(dataset, run_ctx.dashboard_html_path)
    except Exception:
        pass
    try:
        export_brand_approval_csv(dataset, run_ctx.brand_approval_csv_path)
    except Exception:
        pass
    try:
        export_phase2_workbooks(run_ctx, dataset)
    except Exception:
        pass


def apply_brand_approvals(
    run_ctx: RunContext,
    updates: list[dict[str, Any]],
    *,
    refresh_workbooks_async: bool = True,
) -> DashboardDataset:
    """
    Apply brand/merchant approvals to `dashboard_data.json`, recompute coverage & search lift,
    and update backend workbooks/exports.

    Each item in `updates` should include:
      - `product_n`: int
      - `attribute`: str
      - `status`: "approved" | "not_applicable" (defaults to "approved")
      - `value`: str (required when status == "approved")
    """
    if not run_ctx.dashboard_data_path.exists():
        raise FileNotFoundError(f"dashboard_data.json not found for run {run_ctx.run_id}")

    raw_text = run_ctx.dashboard_data_path.read_text(encoding="utf-8")
    dataset = DashboardDataset.model_validate_json(raw_text)

    products_by_n: dict[int, AuditedProduct] = {p.n: p for p in dataset.products}
    now_iso = datetime.now(timezone.utc).isoformat()
    resolved_pairs: set[tuple[int, str]] = set()
    applied_any = False

    for item in updates:
        if not isinstance(item, dict):
            continue
        try:
            product_n = int(item.get("product_n"))
        except (TypeError, ValueError):
            continue
        attr = str(item.get("attribute") or "").strip()
        if not attr:
            continue

        product = products_by_n.get(product_n)
        if product is None:
            continue

        status_raw = str(item.get("status") or "approved").strip().lower()
        status = "not_applicable" if status_raw in {"not_applicable", "nap", "n/a"} else "approved"
        val = str(item.get("value") or "").strip()
        if status == "approved" and not val:
            continue

        prev_after = product.after.get(attr)
        prev_today = product.today.get(attr)
        had_page_value = bool(prev_today and prev_today.st in {"filter", "page", "name"})

        if status == "not_applicable":
            product.after[attr] = AfterAttributeState(
                v="",
                status="Not applicable",
                src="Brand confirmed N/A",
                ev=(prev_after.ev if prev_after else "") or (prev_today.ev if prev_today else ""),
                conf=1.0,
                nba=False,
                nap=True,
            )
            fix_note = f"Brand confirmed {attr} = Not applicable"
            record_val: str | None = None
        else:
            status_label = "Confirmed" if had_page_value else "Fixed"
            product.after[attr] = AfterAttributeState(
                v=val,
                status=status_label,
                src="Brand approved",
                ev=(prev_after.ev if prev_after else "") or (prev_today.ev if prev_today else ""),
                conf=1.0,
                nba=False,
                nap=False,
            )
            fix_note = f"Brand approved {attr} = '{val}'"
            record_val = val

        # Remove prior brand-approval note for this attribute if re-edited
        product.fixes = [
            f for f in product.fixes
            if not (isinstance(f, list) and len(f) >= 2 and f[0] == attr and "Brand" in str(f[1]))
        ]
        product.fixes.append([attr, fix_note])

        resolved_pairs.add((product_n, attr))
        dataset.approvals_history = [
            r
            for r in dataset.approvals_history
            if not (r.product_n == product_n and r.attribute == attr)
        ]
        dataset.approvals_history.append(
            ApprovalRecord(
                product_n=product_n,
                attribute=attr,
                approved_value=record_val,
                status=status,  # type: ignore[arg-type]
                updated_at=now_iso,
            )
        )
        applied_any = True

    if applied_any:
        dataset.brand_approval_queue = [
            q_item
            for q_item in dataset.brand_approval_queue
            if (q_item.product_n, q_item.attribute) not in resolved_pairs
        ]

        # Re-grade search queries & update per-product search references
        for q in dataset.queries:
            for row in q.rows:
                if row.pilot_n is not None and row.pilot_n in products_by_n:
                    verdict, why = grade_product_against_query(products_by_n[row.pilot_n], q)
                    row.verdict = verdict
                    row.why = why

            new_after_found: list[int] = []
            for pn in q.rel:
                prod = products_by_n.get(pn)
                if prod is None:
                    continue
                verdict, _ = grade_product_against_query(prod, q)
                if verdict == "M":
                    new_after_found.append(pn)
            q.after_found = new_after_found

        after_found_by_qid = {q.id: set(q.after_found) for q in dataset.queries}
        for prod in dataset.products:
            for sref in prod.sr:
                if sref.id in after_found_by_qid:
                    sref.after_found = prod.n in after_found_by_qid[sref.id]

        dataset.summary_metrics = compute_summary_metrics(
            dataset.schema_info,
            dataset.products,
            dataset.queries,
        )
        dataset.meta.generated_at = now_iso
        dataset.meta.has_english_translation = False
        if run_ctx.dashboard_data_en_path.exists():
            try:
                run_ctx.dashboard_data_en_path.unlink()
            except OSError:
                pass

        tmp_path = run_ctx.dashboard_data_path.with_suffix(".json.tmp")
        tmp_path.write_text(
            dataset.model_dump_json(indent=2, by_alias=True),
            encoding="utf-8",
        )
        tmp_path.replace(run_ctx.dashboard_data_path)

        if refresh_workbooks_async:
            snapshot = dataset.model_copy(deep=True)
            threading.Thread(
                target=_refresh_backend_artifacts,
                args=(run_ctx, snapshot),
                daemon=True,
                name=f"refresh-exports-{run_ctx.run_id}",
            ).start()
        else:
            _refresh_backend_artifacts(run_ctx, dataset)

    return dataset
