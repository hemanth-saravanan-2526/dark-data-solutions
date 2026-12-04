"""End-to-end mocked Phase 2 pipeline, workbooks, standalone HTML, and Web API tests."""

from __future__ import annotations

import json
import time
from pathlib import Path

import responses
from openpyxl import load_workbook

from darkdata_scraper.config import LLMConfig, RunContext
from darkdata_scraper.phase2.pipeline import run_phase2_analysis
from darkdata_scraper.web.server import WebApp

FIXTURES = Path(__file__).parent / "fixtures"


def _seed_phase1_run(runs_root: Path, run_id: str = "p2-test-01") -> RunContext:
    ctx = RunContext(run_id=run_id, runs_root=runs_root)
    ctx.ensure_dirs()
    ctx.run_summary_path.write_text(
        json.dumps(
            {
                "run_id": run_id,
                "input_url": "https://www.nordic.example.com/men/jackets",
                "mode": "mock",
                "discovery": {"total_products_detected": 120},
            }
        ),
        encoding="utf-8",
    )
    ctx.listing_filters_path.write_text(
        json.dumps(
            [
                {"name": "Brand", "options": ["NordicPeak", "AlpineCo"]},
                {"name": "Colour", "options": ["Black", "Navy"]},
                {"name": "Size", "options": ["S", "M", "L"]},
            ]
        ),
        encoding="utf-8",
    )
    products = [
        {
            "sample_index": 1,
            "rank": 1,
            "segment": "Best seller",
            "source_url": "https://www.nordic.example.com/products/parka-1",
            "html_path": "raw_html/p1.html",
            "product_name": "NordicPeak Down Parka",
            "brand": "NordicPeak",
            "sku": "NP-001",
            "retailer_product_type": "Winter jacket",
            "price": 189.95,
            "currency": "EUR",
            "colour": "Black",
            "sizes": ["S", "M", "L"],
            "description": "Warm down insulated winter jacket with removable hood.</script>",
            "kv_pairs": ["Filling=80% down, 20% feather", "Weather=Waterproof", "Length=78 cm (Size M)"],
            "duplicate_spec_keys": {"Length": ["Normal length", "28 cm (Size XL)"]},
            "dark_data": {"product_bullets": ["Water column: 10,000 mm"]},
        },
        {
            "sample_index": 2,
            "rank": 60,
            "segment": "Long tail",
            "source_url": "https://www.nordic.example.com/products/shell-2",
            "html_path": "raw_html/p2.html",
            "product_name": "AlpineCo Light Shell",
            "brand": "AlpineCo",
            "sku": "AL-002",
            "retailer_product_type": "Light jacket",
            "price": 110.0,
            "currency": "EUR",
            "colour": "Navy",
            "sizes": ["M", "L"],
            "description": "Lightweight packable windbreaker.",
            "kv_pairs": ["Collar=Stand-up collar"],
            "duplicate_spec_keys": {},
            "dark_data": {"product_bullets": ["Packable collar"]},
        },
    ]
    ctx.extracted_jsonl_path.write_text(
        "\n".join(json.dumps(p) for p in products) + "\n",
        encoding="utf-8",
    )
    return ctx


def _register_mock_openai_sequence() -> None:
    schema_resp = {
        "retailer_name": "NordicExample",
        "category_name": "Men's Jackets",
        "search_url_template": "https://www.nordic.example.com/search?q={q}",
        "filter_attrs": [
            {"name": "Brand", "label": "Brand", "multi_value": True},
            {"name": "Colour", "label": "Colour", "multi_value": True},
            {"name": "Size", "label": "Size", "multi_value": True},
        ],
        "decision_attrs": [
            {"name": "Warmth", "label": "Warmth", "allowed_values": ["Light", "Mid", "High"]},
            {"name": "Weather protection", "label": "Weather protection", "allowed_values": ["Not protected", "Water-resistant", "Waterproof"]},
            {"name": "Hood", "label": "Hood", "allowed_values": ["No hood", "Fixed", "Removable"]},
        ],
    }
    audit_resp = {
        "products": [
            {
                "n": 1,
                "subtype": "Winter jacket",
                "today": {
                    "Brand": {"st": "filter", "ev": "NordicPeak"},
                    "Colour": {"st": "filter", "ev": "Black"},
                    "Size": {"st": "filter", "ev": "S, M, L"},
                    "Warmth": {"st": "page", "ev": "Filling=80% down, 20% feather"},
                    "Weather protection": {"st": "page", "ev": "Water column: 10,000 mm"},
                    "Hood": {"st": "page", "ev": "removable hood"},
                },
                "after": {
                    "Brand": {"v": "NordicPeak", "status": "Unchanged", "src": "Shopper filter", "ev": "NordicPeak", "conf": 1.0, "nba": False},
                    "Colour": {"v": "Black", "status": "Unchanged", "src": "Shopper filter", "ev": "Black", "conf": 1.0, "nba": False},
                    "Size": {"v": "S, M, L", "status": "Unchanged", "src": "Shopper filter", "ev": "S, M, L", "conf": 1.0, "nba": False},
                    "Warmth": {"v": "High", "status": "Added", "src": "Composition", "ev": "80% down, 20% feather", "conf": 0.95, "nba": False},
                    "Weather protection": {"v": "Waterproof", "status": "Added", "src": "Spec", "ev": "Water column: 10,000 mm", "conf": 0.95, "nba": False},
                    "Hood": {"v": "Removable", "status": "Added", "src": "Description", "ev": "removable hood", "conf": 0.95, "nba": False},
                },
                "issues": [],
                "fixes": [],
            },
            {
                "n": 2,
                "subtype": "Light jacket",
                "today": {
                    "Brand": {"st": "filter", "ev": "AlpineCo"},
                    "Colour": {"st": "filter", "ev": "Navy"},
                    "Size": {"st": "filter", "ev": "M, L"},
                    "Warmth": {"st": "page", "ev": "Lightweight windbreaker"},
                    "Weather protection": {"st": "na", "ev": ""},
                    "Hood": {"st": "page", "ev": "Stand-up collar"},
                },
                "after": {
                    "Brand": {"v": "AlpineCo", "status": "Unchanged", "src": "Shopper filter", "ev": "AlpineCo", "conf": 1.0, "nba": False},
                    "Colour": {"v": "Navy", "status": "Unchanged", "src": "Shopper filter", "ev": "Navy", "conf": 1.0, "nba": False},
                    "Size": {"v": "M, L", "status": "Unchanged", "src": "Shopper filter", "ev": "M, L", "conf": 1.0, "nba": False},
                    "Warmth": {"v": "Light", "status": "Derived", "src": "Description", "ev": "Lightweight packable windbreaker", "conf": 0.9, "nba": False},
                    "Weather protection": {"v": "Need brand approval", "status": "Need brand approval", "src": "Not stated on page", "ev": "", "conf": None, "nba": True},
                    "Hood": {"v": "No hood", "status": "Added", "src": "Spec", "ev": "Stand-up collar", "conf": 0.9, "nba": False},
                },
                "issues": [],
                "fixes": [],
            },
        ],
        "listing_issues": ["No Warmth, Weather protection, or Hood filters on listing page."],
    }
    queries_resp = {
        "queries": [
            {
                "id": "Q1",
                "attr": "Warmth",
                "q": "warm down winter jacket",
                "kind": "Short",
                "required_criteria": {"Warmth": ["High"]},
                "excluded_criteria": {},
            },
            {
                "id": "Q2",
                "attr": "Hood",
                "q": "jacket without hood",
                "kind": "Detailed",
                "required_criteria": {"Hood": ["No hood"]},
                "excluded_criteria": {"Hood": ["Fixed", "Removable"]},
            },
        ]
    }
    findings_resp = {
        "key_findings": [
            "Decision attributes rise from 0% filterable today to 83% after enrichment.",
            "AlpineCo Light Shell lacks weather protection details on the page and routes to Brand Approval.",
        ],
        "listing_issues": [],
    }
    for payload in (schema_resp, audit_resp, queries_resp, findings_resp):
        responses.add(
            responses.POST,
            "https://api.openai.com/v1/chat/completions",
            json={"choices": [{"message": {"content": json.dumps(payload)}}]},
            status=200,
        )


@responses.activate
def test_phase2_pipeline_workbooks_html_and_web_api(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-phase2-mock")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-5.6-luna")

    runs_root = tmp_path / "runs"
    ctx = _seed_phase1_run(runs_root, run_id="p2-test-01")
    _register_mock_openai_sequence()

    dataset = run_phase2_analysis(
        ctx,
        search_mode="simulated",
        generate_workbooks=True,
        llm_config=LLMConfig(api_key="sk-phase2-mock", model="gpt-5.6-luna"),
    )

    assert len(responses.calls) == 4
    assert dataset.meta.retailer_name == "NordicExample"
    assert dataset.summary_metrics["kpi1"]["today_pct"] == 0
    assert dataset.summary_metrics["kpi1"]["after_pct"] == 83  # 5 of 6 cells
    assert ctx.dashboard_data_path.exists()
    assert ctx.dashboard_html_path.exists()
    assert ctx.brand_approval_csv_path.exists()

    html_out = ctx.dashboard_html_path.read_text(encoding="utf-8")
    assert "DASHBOARD_DATA" in html_out
    assert "window.DASHBOARD_DATA" in html_out
    assert "data:image/png;base64," in html_out
    # </script> in product description must be escaped cleanly
    assert "<\\/script>" in html_out
    assert "#ff7a00" in html_out.lower()

    # Verify all 4 formula-driven Excel workbooks
    wb1_path = ctx.workbooks_dir / "1_BEFORE_Product_Audit.xlsx"
    wb2_path = ctx.workbooks_dir / "2_BEFORE_Search_Audit.xlsx"
    wb3_path = ctx.workbooks_dir / "3_AFTER_Enriched.xlsx"
    wb4_path = ctx.workbooks_dir / "4_AFTER_Search_Simulated.xlsx"
    for p in (wb1_path, wb2_path, wb3_path, wb4_path):
        assert p.exists(), f"Missing workbook {p}"

    wb1 = load_workbook(wb1_path, data_only=False)
    assert set(wb1.sheetnames) == {"Read me", "Summary", "Product audit", "Data issues"}
    assert str(wb1["Summary"]["C3"].value).startswith("=COUNTIF(")

    wb3 = load_workbook(wb3_path, data_only=False)
    assert str(wb3["Summary"]["C3"].value).startswith("=COUNTA(")

    # Verify Web API serving and download routes
    app = WebApp(runs_root=runs_root, fixtures_dir=FIXTURES)
    st, _, runs_body, _ = app.handle_get("/api/runs")
    assert st == 200
    assert json.loads(runs_body)["runs"][0]["has_dashboard"] is True

    st, ctype, dhtml, _ = app.handle_get("/api/runs/p2-test-01/dashboard.html")
    assert st == 200
    assert "text/html" in ctype
    assert b"Dark Data Solution" in dhtml

    st, _, djson, _ = app.handle_get("/api/runs/p2-test-01/dashboard-data")
    assert st == 200
    assert json.loads(djson)["meta"]["run_id"] == "p2-test-01"

    st, _, xbytes, xhdrs = app.handle_get("/api/runs/p2-test-01/download/workbooks/1_BEFORE_Product_Audit.xlsx")
    assert st == 200
    assert len(xbytes) > 1000
    assert "1_BEFORE_Product_Audit.xlsx" in xhdrs.get("Content-Disposition", "")

    # Disallowed workbook path must be rejected
    st, _, _, _ = app.handle_get("/api/runs/p2-test-01/download/workbooks/evil.xlsx")
    assert st == 400


@responses.activate
def test_web_app_analyze_job_async(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-phase2-mock")
    runs_root = tmp_path / "runs"
    _seed_phase1_run(runs_root, run_id="p2-web-job")
    _register_mock_openai_sequence()

    app = WebApp(runs_root=runs_root, fixtures_dir=FIXTURES)
    st, _, body, _ = app.handle_post(
        "/api/runs/p2-web-job/analyze",
        json.dumps({"search_mode": "simulated", "generate_workbooks": True}).encode("utf-8"),
    )
    assert st == 202
    job_id = json.loads(body)["job_id"]

    job_data = None
    for _ in range(60):
        st, _, jbody, _ = app.handle_get(f"/api/jobs/{job_id}")
        assert st == 200
        job_data = json.loads(jbody)
        if job_data["status"] in {"completed", "failed"}:
            break
        time.sleep(0.05)

    assert job_data is not None
    assert job_data["status"] == "completed", job_data
    assert job_data["kind"] == "analyze"
    assert job_data["stages"]["analyze"]["status"] == "done"
