"""Tests for centralized app_config.yaml, .env orchestrator auth, logo extraction, brand approvals, and React SPA routes."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from darkdata_scraper.config import (
    OrchestratorConfig,
    RunContext,
    load_app_config,
    load_local_env,
)
from darkdata_scraper.phase2.approval_updater import apply_brand_approvals
from darkdata_scraper.phase2.logo_extractor import extract_and_cache_retailer_logo
from darkdata_scraper.phase2.models import (
    AfterAttributeState,
    AttributeSpec,
    AuditedProduct,
    BrandApprovalItem,
    CategorySchema,
    DashboardDataset,
    DashboardMeta,
    SearchQueryResult,
    SearchResultRow,
    TodayAttributeState,
)
from darkdata_scraper.phase2.metrics import compute_summary_metrics
from darkdata_scraper.web.server import STATIC_DIST_DIR, WebApp


def test_app_config_yaml_loads_backend_defaults(monkeypatch):
    monkeypatch.delenv("ENABLE_COMPETITOR_CHECK", raising=False)
    monkeypatch.delenv("COMPETITOR_FALLBACK_MODE", raising=False)
    cfg = load_app_config()
    assert cfg.fetch_mode == "live"
    assert cfg.search_audit_mode == "live"
    assert cfg.pdp_count == 25
    assert cfg.base_rules_pack == "default_pdp_rules.yaml"
    assert cfg.always_synthesize_rules is True
    assert cfg.generate_backend_workbooks is True
    assert cfg.enable_competitor_check is False
    assert cfg.competitor_fallback_mode == "llm_only"

    monkeypatch.setenv("ENABLE_COMPETITOR_CHECK", "true")
    monkeypatch.setenv("COMPETITOR_FALLBACK_MODE", "off")
    cfg_enabled = load_app_config()
    assert cfg_enabled.enable_competitor_check is True
    assert cfg_enabled.competitor_fallback_mode == "off"

    monkeypatch.setenv("ENABLE_COMPETITOR_CHECK", "false")
    monkeypatch.setenv("COMPETITOR_FALLBACK_MODE", "llm_only")
    cfg_disabled = load_app_config()
    assert cfg_disabled.enable_competitor_check is False
    assert cfg_disabled.competitor_fallback_mode == "llm_only"


def test_orchestrator_config_reads_env_vars(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("ORCHESTRATOR_API_KEY", raising=False)
    monkeypatch.delenv("ORCH_API_KEY", raising=False)
    monkeypatch.delenv("ORCHESTRATOR_API_URL", raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "ORCHESTRATOR_API_KEY=unit-test-orch-key\n"
        "ORCHESTRATOR_API_URL=http://10.0.0.5:8050/\n",
        encoding="utf-8",
    )
    load_local_env(env_file)
    cfg = OrchestratorConfig()
    assert cfg.api_key == "unit-test-orch-key"
    assert cfg.base_url == "http://10.0.0.5:8050"

    # Cleanup test env injections cleanly
    os.environ.pop("ORCHESTRATOR_API_KEY", None)
    os.environ.pop("ORCHESTRATOR_API_URL", None)


def test_logo_extractor_saves_inline_header_svg_and_png(tmp_path: Path):
    run_ctx = RunContext(run_id="logo-svg-01", runs_root=tmp_path / "runs")
    run_ctx.ensure_dirs()
    html_file = run_ctx.raw_html_dir / "pdp_1.html"
    html_file.write_text(
        """
        <html>
          <body>
            <header>
              <a class="site-logo" href="/">
                <svg class="brand-logo" viewBox="0 0 120 30"><rect width="120" height="30" /></svg>
              </a>
            </header>
            <main><h1>Leather Hiking Boot</h1></main>
          </body>
        </html>
        """,
        encoding="utf-8",
    )
    run_ctx.fetch_manifest_path.write_text(
        json.dumps({"ok": True, "url": "https://shop.example.com/p/1", "html_path": "raw_html/pdp_1.html"}) + "\n",
        encoding="utf-8",
    )

    logo_path = extract_and_cache_retailer_logo(
        run_ctx,
        input_url="https://shop.example.com/boots",
        allow_network=False,
    )
    assert logo_path is not None
    assert logo_path.name == "retailer_logo.svg"
    assert "<svg" in logo_path.read_text(encoding="utf-8")


def _build_sample_dataset(run_ctx: RunContext) -> DashboardDataset:
    schema = CategorySchema(
        retailer_name="Nordic Gear",
        domain="nordicgear.example",
        category_name="Winter Outerwear",
        filter_attrs=[
            AttributeSpec(
                name="Colour",
                label="Colour",
                group="filter",
                allowed_values=["Black", "Navy"],
            )
        ],
        decision_attrs=[
            AttributeSpec(
                name="Waterproof Rating",
                label="Waterproof Rating",
                group="decision",
                allowed_values=["Waterproof", "Water-Resistant", "Not Waterproof"],
            )
        ],
    )
    product = AuditedProduct(
        n=1,
        rank=1,
        seg="Best seller",
        sku="NG-101",
        brand="Nordic Gear",
        name="Alpine Shell Parka",
        url="https://nordicgear.example/p/alpine-shell-parka",
        subtype="Parkas",
        today={
            "Colour": TodayAttributeState(st="filter", ev="Black"),
            "Waterproof Rating": TodayAttributeState(st="na", ev="Seam sealed outer"),
        },
        after={
            "Colour": AfterAttributeState(v="Black", status="In Filter", src="Filter"),
            "Waterproof Rating": AfterAttributeState(
                v="",
                status="Needs Brand Approval",
                src="Pending",
                ev="Seam sealed outer",
                nba=True,
                nap=False,
            ),
        },
    )
    query = SearchQueryResult(
        id="Q1",
        attr="Waterproof Rating",
        q="waterproof parka",
        kind="Short",
        required_criteria={"Waterproof Rating": ["Waterproof"]},
        rows=[
            SearchResultRow(
                rank=1,
                product_name="Alpine Shell Parka",
                verdict="N",
                why="Waterproof Rating not confirmed on page",
                pilot_n=1,
            )
        ],
        rel=[1],
        pos={"1": 1},
        after_found=[],
        reason="Missing waterproof spec confirmation",
        simulated=True,
    )
    summary = compute_summary_metrics(schema, [product], [query])
    dataset = DashboardDataset(
        meta=DashboardMeta(
            run_id=run_ctx.run_id,
            retailer_name="Nordic Gear",
            domain="nordicgear.example",
            category_name="Winter Outerwear",
            input_url="https://nordicgear.example/outerwear",
            captured_date="01 Dec 2026",
            sample_size=1,
            total_catalog_products=120,
            search_mode="simulated",
            model_used="gpt-6-luna",
            generated_at="2026-12-01T00:00:00+00:00",
        ),
        schema=schema,
        products=[product],
        queries=[query],
        key_findings=["Test finding"],
        listing_issues=[],
        brand_approval_queue=[
            BrandApprovalItem(
                product_n=1,
                brand="Nordic Gear",
                product_name="Alpine Shell Parka",
                sku="NG-101",
                attribute="Waterproof Rating",
                action_type="missing_value",
                current_page_evidence="Seam sealed outer",
                reason="Confirm waterproof spec",
                url="https://nordicgear.example/p/alpine-shell-parka",
            )
        ],
        summary_metrics=summary,
    )
    run_ctx.dashboard_data_path.write_text(
        dataset.model_dump_json(indent=2, by_alias=True),
        encoding="utf-8",
    )
    return dataset


def test_apply_brand_approvals_updates_metrics_and_search_visibility(tmp_path: Path):
    run_ctx = RunContext(run_id="approval-test-01", runs_root=tmp_path / "runs")
    run_ctx.ensure_dirs()
    initial = _build_sample_dataset(run_ctx)
    assert initial.summary_metrics["kpi1"]["after_pct"] == 0
    assert initial.summary_metrics["pilot_lift"]["found_after"] == 0
    assert len(initial.brand_approval_queue) == 1

    updated = apply_brand_approvals(
        run_ctx,
        [
            {
                "product_n": 1,
                "attribute": "Waterproof Rating",
                "value": "Waterproof",
                "status": "approved",
            }
        ],
        refresh_workbooks_async=False,
    )

    assert updated.summary_metrics["kpi1"]["after_pct"] == 100
    assert updated.summary_metrics["pilot_lift"]["found_after"] == 1
    assert updated.queries[0].rows[0].verdict == "M"
    assert updated.brand_approval_queue == []
    assert len(updated.approvals_history) == 1
    assert updated.approvals_history[0].approved_value == "Waterproof"


def test_web_app_serves_react_bundle_dashboards_and_approvals(tmp_path: Path, monkeypatch):
    runs_root = tmp_path / "runs"
    ctx = RunContext(run_id="demo-store-01", runs_root=runs_root)
    ctx.ensure_dirs()
    _build_sample_dataset(ctx)

    fixtures = Path(__file__).parent / "fixtures"
    app = WebApp(runs_root=runs_root, fixtures_dir=fixtures)

    # 1. React dist bundle & Mobius logo asset
    assert (STATIC_DIST_DIR / "index.html").exists()
    assert (STATIC_DIST_DIR / "mobius-logo.png").exists()

    st, ctype, html_body, _ = app.handle_get("/")
    assert st == 200
    assert "text/html" in ctype
    assert b"Dark Data Solution" in html_body

    st, logo_ctype, logo_bytes, _ = app.handle_get("/mobius-logo.png")
    assert st == 200
    assert logo_ctype == "image/png"
    assert len(logo_bytes) > 100

    # 2. Saved Dashboards list
    st, _, db_body, _ = app.handle_get("/api/dashboards")
    assert st == 200
    dashboards = json.loads(db_body)["dashboards"]
    assert len(dashboards) == 1
    assert dashboards[0]["retailer_name"] == "Nordic Gear"
    assert dashboards[0]["approval_queue_count"] == 1

    # 3. Interactive Brand Approval POST endpoint
    st, _, ap_body, _ = app.handle_post(
        "/api/runs/demo-store-01/approvals",
        json.dumps(
            {
                "updates": [
                    {
                        "product_n": 1,
                        "attribute": "Waterproof Rating",
                        "value": "Waterproof",
                        "status": "approved",
                    }
                ],
                "refresh_workbooks_async": False,
            }
        ).encode("utf-8"),
    )
    assert st == 200
    updated = json.loads(ap_body)
    assert updated["summary_metrics"]["kpi1"]["after_pct"] == 100
    assert updated["brand_approval_queue"] == []

    # 4. Health reports api_key_configured boolean cleanly without leaking secret
    st, _, h_body, _ = app.handle_get("/api/health")
    assert st == 200
    health = json.loads(h_body)
    assert "api_key_configured" in health["orchestrator"]
    assert "api_key" not in health["orchestrator"]

    # 5. Unified /api/analyze-url validation + background job startup
    monkeypatch.setenv("OPENAI_API_KEY", "")
    st_bad, _, _, _ = app.handle_post("/api/analyze-url", json.dumps({"url": "not-a-url"}).encode("utf-8"))
    assert st_bad == 400

    st_ok, _, job_body, _ = app.handle_post(
        "/api/analyze-url",
        json.dumps({"url": "https://shop.example.com/collections/jackets", "mode": "mock"}).encode("utf-8"),
    )
    assert st_ok == 202
    job = json.loads(job_body)
    assert job["kind"] == "full"
    assert len(job["agents"]) == 6
    # Wait for the mock worker to settle so its thread does not leak into later @responses.activate tests
    for _ in range(60):
        st_j, _, j_body, _ = app.handle_get(f"/api/jobs/{job['job_id']}")
        assert st_j == 200
        if json.loads(j_body)["status"] in {"completed", "failed"}:
            break
        time.sleep(0.05)


def test_job_manager_streams_live_logs_to_stdout_and_file(tmp_path: Path, capsys):
    from darkdata_scraper.web.job_manager import JobManager

    runs_root = tmp_path / "runs"
    jm = JobManager(runs_root=runs_root)
    job = jm.start_phase2_job.__self__ if False else None  # keep typing happy
    _ = job

    # Register a lightweight job entry to exercise _append_log directly
    from darkdata_scraper.web.job_manager import ScrapeJobState

    state = ScrapeJobState(job_id="logjob01", run_id="live-log-run-01", url="https://example.com")
    with jm._lock:
        jm._jobs[state.job_id] = state

    jm._append_log("logjob01", "discover", "Scanning page 1 -> 24 products")
    jm._append_log("logjob01", "phase2", "Warning sample check", level="warn")

    captured = capsys.readouterr().out
    assert "[live-log-run-01] [discover] [INFO] Scanning page 1 -> 24 products" in captured
    assert "[live-log-run-01] [phase2] [WARN] Warning sample check" in captured

    log_file = runs_root / "live-log-run-01" / "backend.log"
    assert log_file.exists()
    content = log_file.read_text(encoding="utf-8")
    assert "Scanning page 1 -> 24 products" in content
    assert "Warning sample check" in content


def test_full_pipeline_failure_sanitizes_job_and_records_backend_followup(tmp_path: Path, monkeypatch):
    runs_root = tmp_path / "runs"
    fixtures = Path(__file__).parent / "fixtures"
    app = WebApp(runs_root=runs_root, fixtures_dir=fixtures)

    target_url = "https://www.bloomingdales.com/shop/womens-apparel/sweaters?id=12374"

    def _boom(*args, **kwargs):
        raise RuntimeError(
            f"Failed to fetch initial listing page {target_url}: proxy gateway answered HTTP 502 (machines tried: MOB-PERLZ-LP718)"
        )

    monkeypatch.setattr("darkdata_scraper.web.job_manager.discover_pdp_links", _boom)

    st, _, body, _ = app.handle_post(
        "/api/analyze-url",
        json.dumps({"url": target_url, "mode": "mock", "run_id": "followup-test-01"}).encode("utf-8"),
    )
    assert st == 202
    job_id = json.loads(body)["job_id"]

    job_data = None
    for _ in range(40):
        st_get, _, jbody, _ = app.handle_get(f"/api/jobs/{job_id}")
        assert st_get == 200
        job_data = json.loads(jbody)
        if job_data["status"] in {"completed", "failed"}:
            break
        time.sleep(0.05)

    assert job_data is not None
    assert job_data["status"] == "failed"
    assert job_data["team_followup"] is True
    assert job_data["error"] is None
    serialized = json.dumps(job_data)
    for leaked in ("502", "proxy", "MOB-PERLZ-LP718", "Failed to fetch"):
        assert leaked not in serialized

    followup_path = runs_root / "followup-test-01" / "followup_request.json"
    queue_path = runs_root / "manual_followup_requests.jsonl"
    assert followup_path.exists()
    assert queue_path.exists()

    followup = json.loads(followup_path.read_text(encoding="utf-8"))
    assert followup["input_url"] == target_url
    assert followup["run_id"] == "followup-test-01"
    assert followup["stopped_at_stage"] == "discover"
    assert "HTTP 502" in followup["internal_reason"]

    queue_rows = [json.loads(line) for line in queue_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(queue_rows) == 1
    assert queue_rows[0]["input_url"] == target_url

    # Backend follow-up file must NEVER be downloadable via the Web API
    st_dl, _, _, _ = app.handle_get("/api/runs/followup-test-01/download/followup_request.json")
    assert st_dl == 400
