"""Integration tests for the local Web UI router, JobManager, and server factory."""

from __future__ import annotations

import json
import time
from pathlib import Path

from darkdata_scraper.web.server import WebApp, create_server

FIXTURES = Path(__file__).parent / "fixtures"


def test_web_app_end_to_end_mock_job_and_downloads(tmp_path: Path):
    app = WebApp(runs_root=tmp_path / "runs", fixtures_dir=FIXTURES)

    # 1. Frontend HTML & rule listing
    st, ctype, body, _ = app.handle_get("/")
    assert st == 200
    assert "text/html" in ctype
    assert b"Dark Data Solutions" in body

    st, _, body, _ = app.handle_get("/api/rules")
    assert st == 200
    rules = json.loads(body)["rules"]
    assert "default_pdp_rules.yaml" in rules
    assert "apparel_outerwear.yaml" in rules
    assert "bags_accessories.yaml" in rules

    # 2. Start a mock scrape job via POST /api/runs
    payload = json.dumps(
        {
            "url": "https://shop.example.com/collections/jackets",
            "mode": "mock",
            "rules": "apparel_outerwear.yaml",
            "run_id": "web-e2e-01",
            "concurrency": 2,
        }
    ).encode("utf-8")
    st, _, body, _ = app.handle_post("/api/runs", payload)
    assert st == 202
    job_id = json.loads(body)["job_id"]

    # 3. Poll job until completed
    job_data = None
    for _ in range(60):
        st, _, jbody, _ = app.handle_get(f"/api/jobs/{job_id}")
        assert st == 200
        job_data = json.loads(jbody)
        if job_data["status"] in {"completed", "failed"}:
            break
        time.sleep(0.1)

    assert job_data is not None
    assert job_data["status"] == "completed", job_data
    assert job_data["stages"]["discover"]["status"] == "done"
    assert job_data["stages"]["fetch"]["status"] == "done"
    assert job_data["stages"]["extract"]["status"] == "done"
    assert len(job_data["logs"]) >= 5

    # 4. Verify run list, run detail, offline re-extract, and safe downloads
    st, _, rbody, _ = app.handle_get("/api/runs")
    assert st == 200
    assert any(r["run_id"] == "web-e2e-01" for r in json.loads(rbody)["runs"])

    st, _, dbody, _ = app.handle_get("/api/runs/web-e2e-01")
    assert st == 200
    detail = json.loads(dbody)
    assert len(detail["products"]) == 25
    assert detail["qa_report"]["total_pages"] == 25

    st, _, csv_body, headers = app.handle_get("/api/runs/web-e2e-01/download/extracted_products.csv")
    assert st == 200
    assert "attachment" in headers.get("Content-Disposition", "")
    assert b"product_name" in csv_body

    st, _, re_body, _ = app.handle_post(
        "/api/runs/web-e2e-01/extract",
        json.dumps({"rules": "default_pdp_rules.yaml"}).encode("utf-8"),
    )
    assert st == 200
    assert json.loads(re_body)["qa_report"]["total_pages"] == 25

    # Disallowed download must fail cleanly
    st, _, _, _ = app.handle_get("/api/runs/web-e2e-01/download/secret.env")
    assert st == 400

    # Health endpoint reports LLM config without exposing secrets
    st, _, hbody, _ = app.handle_get("/api/health")
    assert st == 200
    health = json.loads(hbody)
    assert "llm" in health
    assert "model" in health["llm"]
    assert "api_key" not in health["llm"]


def test_create_server_binds_cleanly(tmp_path: Path):
    server = create_server(host="127.0.0.1", port=0, runs_root=tmp_path, fixtures_dir=FIXTURES)
    try:
        assert server.server_address[1] > 0
    finally:
        server.server_close()


def test_zero_pdp_discovery_fails_cleanly_at_stage_1(tmp_path: Path):
    empty_fixtures = tmp_path / "empty_fixtures"
    empty_fixtures.mkdir()
    (empty_fixtures / "listing_empty.html").write_text(
        "<html><body><main><a href='/about'>About Us</a></main></body></html>",
        encoding="utf-8",
    )
    (empty_fixtures / "url_map.json").write_text(
        json.dumps({"https://empty.example.com/category": "listing_empty.html"}),
        encoding="utf-8",
    )

    app = WebApp(runs_root=tmp_path / "runs", fixtures_dir=empty_fixtures)
    payload = json.dumps(
        {
            "url": "https://empty.example.com/category",
            "mode": "mock",
            "rules": "apparel_outerwear.yaml",
            "run_id": "web-empty-01",
        }
    ).encode("utf-8")
    st, _, body, _ = app.handle_post("/api/runs", payload)
    assert st == 202
    job_id = json.loads(body)["job_id"]

    job_data = None
    for _ in range(40):
        st, _, jbody, _ = app.handle_get(f"/api/jobs/{job_id}")
        assert st == 200
        job_data = json.loads(jbody)
        if job_data["status"] in {"completed", "failed"}:
            break
        time.sleep(0.05)

    assert job_data is not None
    assert job_data["status"] == "failed"
    assert job_data["stages"]["discover"]["status"] == "failed"
    assert job_data["stages"]["fetch"]["status"] == "pending"
    assert job_data["stages"]["extract"]["status"] == "pending"
    assert "Fetch manifest not found" not in (job_data.get("error") or "")
    assert "No organic PDP links were discovered" in (job_data.get("error") or "")
