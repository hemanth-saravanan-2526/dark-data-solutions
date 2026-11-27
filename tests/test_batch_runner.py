"""Tests for Stage 2 BatchRunner checkpoint/resume, DLQ, and HTML persistence."""

import json
from pathlib import Path

from darkdata_scraper.config import OrchestratorConfig, RunContext
from darkdata_scraper.orchestrator.batch_runner import load_urls_from_txt, run_batch_fetch
from darkdata_scraper.orchestrator.mock_client import MockOrchestratorClient

FIXTURES = Path(__file__).parent / "fixtures"


def test_batch_runner_persists_html_dlq_and_resumes(tmp_path: Path):
    # Create custom mock scenarios for success, 404 permanent, and captcha retryable
    scen_dir = tmp_path / "fixtures"
    scen_dir.mkdir()
    (scen_dir / "pdp_default.html").write_text(
        (FIXTURES / "pdp_default.html").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (scen_dir / "mock_scenarios.json").write_text(
        json.dumps(
            {
                "https://shop.example.com/products/ok-1": {"content_encoding": "base64"},
                "https://shop.example.com/products/gone-404": {"agent_result": "not_found"},
                "https://shop.example.com/products/blocked-1": {"agent_result": "captcha"},
            }
        ),
        encoding="utf-8",
    )

    run_ctx = RunContext(run_id="batch-test", runs_root=tmp_path / "runs")
    client = MockOrchestratorClient(scen_dir)
    urls = [
        "https://shop.example.com/products/ok-1",
        "https://shop.example.com/products/gone-404",
        "https://shop.example.com/products/blocked-1",
    ]
    summary = run_batch_fetch(urls, run_ctx, client, OrchestratorConfig(concurrency=2))

    assert summary.succeeded == 1
    assert summary.permanent_failed == 1
    assert summary.retryable_failed == 1
    assert len(list(run_ctx.raw_html_dir.glob("*.html"))) == 1
    # failed_urls.txt must contain ONLY retryable failure (not 404)
    assert load_urls_from_txt(run_ctx.failed_urls_path) == [
        "https://shop.example.com/products/blocked-1"
    ]

    # Resume with captcha fixed -> should skip ok-1 and gone-404, fetch only blocked-1
    (scen_dir / "mock_scenarios.json").write_text("{}", encoding="utf-8")
    summary2 = run_batch_fetch(
        urls, run_ctx, MockOrchestratorClient(scen_dir), OrchestratorConfig(concurrency=2), resume=True
    )
    assert summary2.skipped_resume == 2
    assert summary2.succeeded == 1
    assert len(list(run_ctx.raw_html_dir.glob("*.html"))) == 2
