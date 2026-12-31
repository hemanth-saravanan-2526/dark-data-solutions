"""Formula-driven Excel workbooks (1..4) and Brand Approval CSV exporter."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from darkdata_scraper.config import RunContext
from darkdata_scraper.phase2.models import DashboardDataset

_HEADER_FILL = PatternFill("solid", fgColor="EA580C")
_SUBHEADER_FILL = PatternFill("solid", fgColor="9A3412")
_ZEBRA_FILL = PatternFill("solid", fgColor="FFF7ED")
_NBA_FILL = PatternFill("solid", fgColor="FEF3C7")
_HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
_TITLE_FONT = Font(name="Calibri", size=14, bold=True, color="9A3412")
_BOLD_FONT = Font(name="Calibri", size=11, bold=True, color="1C1917")


def _style_header_row(ws: Any, row_idx: int, col_count: int) -> None:
    for c in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=c)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)


def _auto_fit_columns(ws: Any, max_width: int = 48) -> None:
    for col in ws.columns:
        col_letter = get_column_letter(col[0].column)
        longest = 10
        for cell in col:
            val = str(cell.value or "")
            if val.startswith("="):
                continue
            longest = max(longest, min(max_width, len(val) + 3))
        ws.column_dimensions[col_letter].width = longest


def export_brand_approval_csv(dataset: DashboardDataset, target_path: Path) -> Path:
    """Write the brand approval queue CSV ready for brand/vendor review."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "product_n",
        "brand",
        "product_name",
        "sku",
        "attribute",
        "action_type",
        "current_page_evidence",
        "reason",
        "url",
    ]
    with target_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for item in dataset.brand_approval_queue:
            writer.writerow(item.model_dump())
    return target_path


def _export_before_product_audit(dataset: DashboardDataset, out_path: Path) -> None:
    wb = Workbook()
    ws_readme = wb.active
    ws_readme.title = "Read me"
    ws_readme["A1"] = f"1 of 4 — BEFORE: {dataset.meta.retailer_name} {dataset.meta.category_name} Product Data Audit"
    ws_readme["A1"].font = _TITLE_FONT
    ws_readme.append(["Run ID", dataset.meta.run_id])
    ws_readme.append(["Source URL", dataset.meta.input_url])
    ws_readme.append(["Sample Size", dataset.meta.sample_size])
    ws_readme.append(["Catalog Size", dataset.meta.total_catalog_products])
    ws_readme.append(["Captured Date", dataset.meta.captured_date])
    ws_readme.append(["Status Labels", "filter = Shopper filter | page = On page, not filterable | name = Name only | na = Not available | nap = Not applicable"])

    attrs = dataset.schema_info.all_attrs
    ws_audit = wb.create_sheet("Product audit")
    headers = ["#", "Segment", "Rank", "SKU", "Brand", "Product Name", "Subtype", "Price", "Currency"]
    for a in attrs:
        headers.extend([f"{a.name} (Where)", f"{a.name} (Evidence)"])
    headers.append("Product URL")
    ws_audit.append(headers)
    _style_header_row(ws_audit, 1, len(headers))

    for p in dataset.products:
        row: list[Any] = [p.n, p.seg, p.rank, p.sku or "", p.brand, p.name, p.subtype, p.price, p.currency]
        for a in attrs:
            t = p.today.get(a.name)
            row.append(t.st if t else "na")
            row.append(t.ev if t else "")
        row.append(p.url)
        ws_audit.append(row)

    last_row = 1 + len(dataset.products)
    ws_sum = wb.create_sheet("Summary", 1)
    ws_sum["A1"] = f"{dataset.meta.category_name} — BEFORE Attribute Coverage Summary"
    ws_sum["A1"].font = _TITLE_FONT
    ws_sum.append(["Attribute", "Group", "Shopper Filter", "On Page / Name (Dark Data)", "Not Available", "Not Applicable", "Applicable Total", "Filterable %"])
    _style_header_row(ws_sum, 2, 8)

    for i, a in enumerate(attrs, start=3):
        where_col = get_column_letter(10 + (attrs.index(a) * 2))
        rng = f"'Product audit'!${where_col}$2:${where_col}${last_row}"
        ws_sum.append(
            [
                a.name,
                a.group,
                f'=COUNTIF({rng},"filter")',
                f'=COUNTIF({rng},"page")+COUNTIF({rng},"name")',
                f'=COUNTIF({rng},"na")',
                f'=COUNTIF({rng},"nap")',
                f"=SUM(C{i}:E{i})",
                f"=IF(G{i}=0,0,C{i}/G{i})",
            ]
        )
        ws_sum.cell(row=i, column=8).number_format = "0%"

    ws_issues = wb.create_sheet("Data issues")
    ws_issues.append(["#", "Brand", "Product Name", "Subtype", "Contradiction / Issue", "URL"])
    _style_header_row(ws_issues, 1, 6)
    for p in dataset.products:
        for iss in p.issues:
            ws_issues.append([p.n, p.brand, p.name, p.subtype, iss, p.url])
    for li in dataset.listing_issues:
        ws_issues.append(["—", dataset.meta.retailer_name, "Category listing", "", li, dataset.meta.input_url])

    for ws in wb.worksheets:
        _auto_fit_columns(ws)
    wb.save(out_path)


def _export_before_search_audit(dataset: DashboardDataset, out_path: Path) -> None:
    wb = Workbook()
    ws_readme = wb.active
    ws_readme.title = "Read me"
    ws_readme["A1"] = f"2 of 4 — BEFORE: {dataset.meta.retailer_name} Search Discovery Audit"
    ws_readme["A1"].font = _TITLE_FONT
    ws_readme.append(["Search Mode", dataset.meta.search_mode])
    ws_readme.append(["Queries Audited", len(dataset.queries)])
    ws_readme.append(["Verdict Codes", "M = Match | N = Not confirmed | W = Wrong"])

    ws_log = wb.create_sheet("Results log")
    ws_log.append(["Query ID", "Attribute", "Kind", "Query", "Rank", "Product", "Verdict", "Why"])
    _style_header_row(ws_log, 1, 8)
    for q in dataset.queries:
        for row in q.rows:
            ws_log.append([q.id, q.attr, q.kind, q.q, row.rank, row.product_name, row.verdict, row.why])
    last_log_row = max(2, ws_log.max_row)

    ws_sum = wb.create_sheet("Summary", 1)
    ws_sum["A1"] = "Search Discovery Query Summary"
    ws_sum["A1"].font = _TITLE_FONT
    ws_sum.append(["Query ID", "Attribute", "Kind", "Query", "Est. Results", "Match (M)", "Not Confirmed (N)", "Wrong (W)", "Not Matching %", "Main Reason", "Capture Status", "Warning"])
    _style_header_row(ws_sum, 2, 12)
    for i, q in enumerate(dataset.queries, start=3):
        id_rng = f"'Results log'!$A$2:$A${last_log_row}"
        v_rng = f"'Results log'!$G$2:$G${last_log_row}"
        ws_sum.append(
            [
                q.id,
                q.attr,
                q.kind,
                q.q,
                q.n_results,
                f'=COUNTIFS({id_rng},A{i},{v_rng},"M")',
                f'=COUNTIFS({id_rng},A{i},{v_rng},"N")',
                f'=COUNTIFS({id_rng},A{i},{v_rng},"W")',
                f"=IF(SUM(F{i}:H{i})=0,0,(G{i}+H{i})/SUM(F{i}:H{i}))",
                q.reason,
                getattr(q, "capture_status", "ok"),
                getattr(q, "capture_warning", None) or "",
            ]
        )
        ws_sum.cell(row=i, column=9).number_format = "0%"

    ws_find = wb.create_sheet("Findings")
    ws_find.append(["Key Finding"])
    _style_header_row(ws_find, 1, 1)
    for kf in dataset.key_findings:
        ws_find.append([kf])

    for ws in wb.worksheets:
        _auto_fit_columns(ws)
    wb.save(out_path)


def _export_after_enriched(dataset: DashboardDataset, out_path: Path) -> None:
    wb = Workbook()
    ws_readme = wb.active
    ws_readme.title = "Read me"
    ws_readme["A1"] = f"3 of 4 — AFTER: {dataset.meta.retailer_name} {dataset.meta.category_name} Enriched Catalogue"
    ws_readme["A1"].font = _TITLE_FONT
    ws_readme.append(["Policy", "Every value is evidence-grounded from PDP specs/copy; silent fields go to Brand approval (never guessed)."])

    attrs = dataset.schema_info.all_attrs
    ws_cat = wb.create_sheet("Enriched catalogue")
    headers = ["#", "Brand", "Product Name", "Subtype", "Segment", "Price"]
    for a in attrs:
        headers.extend([f"{a.name} (Value)", f"{a.name} (Status)", f"{a.name} (Source/Evidence)"])
    ws_cat.append(headers)
    _style_header_row(ws_cat, 1, len(headers))

    for p in dataset.products:
        row: list[Any] = [p.n, p.brand, p.name, p.subtype, p.seg, p.price]
        for a in attrs:
            aft = p.after.get(a.name)
            row.append(aft.v if aft else "Need brand approval")
            row.append(aft.status if aft else "Need brand approval")
            row.append(f"{aft.src}: {aft.ev}".strip(": ") if aft else "")
        ws_cat.append(row)

    last_row = 1 + len(dataset.products)
    ws_sum = wb.create_sheet("Summary", 1)
    ws_sum["A1"] = "AFTER Enrichment Coverage Summary"
    ws_sum["A1"].font = _TITLE_FONT
    ws_sum.append(["Attribute", "Group", "Enriched (Confirmed)", "Need Brand Approval", "Not Applicable", "Applicable Total", "Enriched %"])
    _style_header_row(ws_sum, 2, 7)
    for i, a in enumerate(attrs, start=3):
        val_col = get_column_letter(7 + (attrs.index(a) * 3))
        rng = f"'Enriched catalogue'!${val_col}$2:${val_col}${last_row}"
        ws_sum.append(
            [
                a.name,
                a.group,
                f'=COUNTA({rng})-COUNTIF({rng},"Need brand approval")-COUNTIF({rng},"Not applicable")',
                f'=COUNTIF({rng},"Need brand approval")',
                f'=COUNTIF({rng},"Not applicable")',
                f"=C{i}+D{i}",
                f"=IF(F{i}=0,0,C{i}/F{i})",
            ]
        )
        ws_sum.cell(row=i, column=7).number_format = "0%"

    ws_nba = wb.create_sheet("Brand approval")
    ws_nba.append(["Product #", "Brand", "Product Name", "SKU", "Attribute", "Action", "Page Evidence", "Reason", "URL"])
    _style_header_row(ws_nba, 1, 9)
    for item in dataset.brand_approval_queue:
        ws_nba.append(
            [
                item.product_n,
                item.brand,
                item.product_name,
                item.sku or "",
                item.attribute,
                item.action_type,
                item.current_page_evidence,
                item.reason,
                item.url,
            ]
        )

    for ws in wb.worksheets:
        _auto_fit_columns(ws)
    wb.save(out_path)


def _export_after_search_simulated(dataset: DashboardDataset, out_path: Path) -> None:
    wb = Workbook()
    ws_readme = wb.active
    ws_readme.title = "Read me"
    ws_readme["A1"] = f"4 of 4 — AFTER: {dataset.meta.retailer_name} Simulated Search Discovery Lift"
    ws_readme["A1"].font = _TITLE_FONT
    ws_readme.append(["Search Mode", dataset.meta.search_mode])
    ws_readme.append(["Simulation Rule", "Only pilot products with confirmed (non-NBA) matching attributes are counted as relevant pairs."])

    prod_by_n = {p.n: p for p in dataset.products}
    ws_pairs = wb.create_sheet("Relevant pairs")
    ws_pairs.append(["Query ID", "Attribute", "Query", "Product #", "Brand", "Product Name", "Position Today (<=20)", "Found Today?", "Found After (Simulated)?"])
    _style_header_row(ws_pairs, 1, 9)
    for q in dataset.queries:
        for pn in q.rel:
            p = prod_by_n.get(pn)
            pos_val = q.pos.get(str(pn))
            found_today = "Yes" if (pos_val is not None and pos_val <= 20) else "No"
            found_after = "Yes" if pn in q.after_found else "No"
            ws_pairs.append([q.id, q.attr, q.q, pn, p.brand if p else "", p.name if p else "", pos_val or "", found_today, found_after])

    last_pair_row = max(2, ws_pairs.max_row)
    ws_sum = wb.create_sheet("Summary", 1)
    ws_sum["A1"] = "Pilot Search Discovery Lift (Today vs After Enrichment)"
    ws_sum["A1"].font = _TITLE_FONT
    ws_sum.append(["Query ID", "Attribute", "Query", "Relevant Pilot Products", "Found Today", "Found After (Simulated)", "Net Lift"])
    _style_header_row(ws_sum, 2, 7)
    for i, q in enumerate(dataset.queries, start=3):
        qid_rng = f"'Relevant pairs'!$A$2:$A${last_pair_row}"
        today_rng = f"'Relevant pairs'!$H$2:$H${last_pair_row}"
        after_rng = f"'Relevant pairs'!$I$2:$I${last_pair_row}"
        ws_sum.append(
            [
                q.id,
                q.attr,
                q.q,
                f"=COUNTIF({qid_rng},A{i})",
                f'=COUNTIFS({qid_rng},A{i},{today_rng},"Yes")',
                f'=COUNTIFS({qid_rng},A{i},{after_rng},"Yes")',
                f"=F{i}-E{i}",
            ]
        )

    ws_find = wb.create_sheet("Findings")
    ws_find.append(["Key Finding"])
    _style_header_row(ws_find, 1, 1)
    for kf in dataset.key_findings:
        ws_find.append([kf])

    for ws in wb.worksheets:
        _auto_fit_columns(ws)
    wb.save(out_path)


WORKBOOK_FILENAMES: tuple[str, ...] = (
    "1_BEFORE_Product_Audit.xlsx",
    "2_BEFORE_Search_Audit.xlsx",
    "3_AFTER_Enriched.xlsx",
    "4_AFTER_Search_Simulated.xlsx",
)


def export_phase2_workbooks(run_ctx: RunContext, dataset: DashboardDataset) -> list[Path]:
    """Export all 4 Excel workbooks and brand_approval_queue.csv for a Phase 2 run."""
    export_brand_approval_csv(dataset, run_ctx.brand_approval_csv_path)
    run_ctx.workbooks_dir.mkdir(parents=True, exist_ok=True)
    p1 = run_ctx.workbooks_dir / WORKBOOK_FILENAMES[0]
    p2 = run_ctx.workbooks_dir / WORKBOOK_FILENAMES[1]
    p3 = run_ctx.workbooks_dir / WORKBOOK_FILENAMES[2]
    p4 = run_ctx.workbooks_dir / WORKBOOK_FILENAMES[3]
    _export_before_product_audit(dataset, p1)
    _export_before_search_audit(dataset, p2)
    _export_after_enriched(dataset, p3)
    _export_after_search_simulated(dataset, p4)
    return [p1, p2, p3, p4]
