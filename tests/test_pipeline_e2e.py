"""End-to-end Phase 1 test: discover (~25 PDPs) -> fetch (mock) -> extract (offline)."""

import csv
import json
from pathlib import Path

from typer.testing import CliRunner

from darkdata_scraper.cli import app

FIXTURES = Path(__file__).parent / "fixtures"


def test_cli_full_pipeline_mock_e2e(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "run",
            "https://shop.example.com/collections/jackets",
            "--mode",
            "mock",
            "--fixtures-dir",
            str(FIXTURES),
            "--run-id",
            "e2e-demo-01",
        ],
    )
    assert result.exit_code == 0, result.output

    run_dir = tmp_path / "runs" / "e2e-demo-01"
    assert (run_dir / "pdp_urls.txt").exists()
    assert (run_dir / "listing_filters.json").exists()
    assert (run_dir / "sampled_products_meta.jsonl").exists()
    assert (run_dir / "fetch_manifest.jsonl").exists()
    assert (run_dir / "extracted_products.jsonl").exists()
    assert (run_dir / "extracted_products.csv").exists()
    assert (run_dir / "extraction_qa_report.json").exists()
    assert (run_dir / "run_summary.json").exists()

    jsonl_lines = (run_dir / "extracted_products.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(jsonl_lines) == 25

    first = json.loads(jsonl_lines[0])
    assert first["sample_index"] == 1
    assert first["rank"] == 1
    assert first["segment"] == "Best seller"
    assert first["price"] == 189.95
    assert "Padding type=Warm padding" in first["kv_pairs"]

    with (run_dir / "extracted_products.csv").open(encoding="utf-8") as cf:
        rows = list(csv.DictReader(cf))
    assert len(rows) == 25

    qa = json.loads((run_dir / "extraction_qa_report.json").read_text(encoding="utf-8"))
    assert qa["total_pages"] == 25
    assert qa["pages_with_missing_required"] == 0
    assert qa["field_fill_rates_pct"]["product_name"] == 100.0
