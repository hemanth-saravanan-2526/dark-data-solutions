"""Unit and integration tests for backend-only GPT-5.6 Luna cost tracking & reporting."""

from __future__ import annotations

import json
import math
from pathlib import Path

import responses
from typer.testing import CliRunner

from darkdata_scraper.cli import app as cli_app
from darkdata_scraper.config import LLMConfig, PACKAGE_ROOT, RunContext
from darkdata_scraper.cost_tracker import (
    ModelPricing,
    RunCostReport,
    RunCostTracker,
    calculate_call_cost,
    extract_token_usage,
)
from darkdata_scraper.extraction.content_extractor import extract_run_contents
from darkdata_scraper.phase2.pipeline import run_phase2_analysis
from darkdata_scraper.web.server import WebApp

FIXTURES = Path(__file__).parent / "fixtures"
RULES_DIR = PACKAGE_ROOT / "configs" / "rules"


def test_gpt56_luna_pricing_math_standard_cached_write_reasoning_and_long_context():
    pricing = ModelPricing()
    assert pricing.model_name == "gpt-5.6-luna"
    assert pricing.cache_write_per_1m_usd == 0.25

    # 1. Standard request: 1M uncached input + 1M cached input + 1M cache write + 1M output (with 400K reasoning included)
    usage_std = extract_token_usage(
        {
            "prompt_tokens": 3_000_000,
            "completion_tokens": 1_000_000,
            "total_tokens": 4_000_000,
            "prompt_tokens_details": {
                "cached_tokens": 1_000_000,
                "cache_creation_tokens": 1_000_000,
            },
            "completion_tokens_details": {"reasoning_tokens": 400_000},
        }
    )
    assert usage_std.uncached_input_tokens == 1_000_000
    assert usage_std.cached_input_tokens == 1_000_000
    assert usage_std.cache_write_tokens == 1_000_000
    assert usage_std.completion_tokens == 1_000_000
    assert usage_std.reasoning_tokens == 400_000
    assert usage_std.usage_missing is False

    # Use explicit 272_000 boundary check vs >272_000 trigger separately; above has 3M prompt (>272K) -> 2x input, 1.5x output
    cost_over = calculate_call_cost(usage_std, pricing)
    assert cost_over.long_context_tier is True
    assert cost_over.input_cost_usd == 0.40
    assert cost_over.cached_input_cost_usd == 0.04
    assert cost_over.cache_write_cost_usd == 0.50
    assert cost_over.output_cost_usd == 1.80
    assert math.isclose(cost_over.total_cost_usd, 2.74, rel_tol=1e-9)

    # 2. Exact standard-tier math (<272,000 prompt tokens):
    #    100K total input = 50K uncached ($0.01) + 30K cached ($0.0006) + 20K cache write ($0.005)
    #    10K completion (incl. 6K reasoning, NOT double-billed) = $0.012
    usage_norm = extract_token_usage(
        {
            "prompt_tokens": 100_000,
            "completion_tokens": 10_000,
            "prompt_tokens_details": {
                "cached_tokens": 30_000,
                "cache_creation_tokens": 20_000,
            },
            "completion_tokens_details": {"reasoning_tokens": 6_000},
        }
    )
    cost_norm = calculate_call_cost(usage_norm, pricing)
    assert cost_norm.long_context_tier is False
    assert math.isclose(cost_norm.input_cost_usd, 0.01, rel_tol=1e-9)
    assert math.isclose(cost_norm.cached_input_cost_usd, 0.0006, rel_tol=1e-9)
    assert math.isclose(cost_norm.cache_write_cost_usd, 0.005, rel_tol=1e-9)
    assert math.isclose(cost_norm.output_cost_usd, 0.012, rel_tol=1e-9)
    assert math.isclose(cost_norm.total_cost_usd, 0.0276, rel_tol=1e-9)

    # 3. Boundary check: 272,000 exact -> standard 1x rates; 272,001 -> long-context 2x in / 1.5x out
    u_exact = extract_token_usage({"prompt_tokens": 272_000, "completion_tokens": 1_000})
    u_above = extract_token_usage({"prompt_tokens": 272_001, "completion_tokens": 1_000})
    c_exact = calculate_call_cost(u_exact, pricing)
    c_above = calculate_call_cost(u_above, pricing)
    assert c_exact.long_context_tier is False
    assert c_exact.effective_input_per_1m_usd == 0.20
    assert c_exact.effective_output_per_1m_usd == 1.20
    assert c_above.long_context_tier is True
    assert c_above.effective_input_per_1m_usd == 0.40
    assert c_above.effective_output_per_1m_usd == 1.80

    # 4. Responses API shape & missing usage fallback
    u_resp_api = extract_token_usage(
        {
            "input_tokens": 50_000,
            "output_tokens": 5_000,
            "input_tokens_details": {"cached_tokens": 10_000},
            "output_tokens_details": {"reasoning_tokens": 1_500},
        }
    )
    assert u_resp_api.uncached_input_tokens == 40_000
    assert u_resp_api.cached_input_tokens == 10_000
    assert u_resp_api.reasoning_tokens == 1_500
    assert u_resp_api.total_tokens == 55_000

    u_missing = extract_token_usage(None)
    assert u_missing.usage_missing is True
    assert calculate_call_cost(u_missing, pricing).total_cost_usd == 0.0


@responses.activate
def test_end_to_end_six_step_cost_report_and_strict_backend_only_isolation(
    tmp_path: Path,
    monkeypatch,
):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-cost-test")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-5.6-luna")

    runs_root = tmp_path / "runs"
    run_id = "cost-e2e-01"
    ctx = RunContext(run_id=run_id, runs_root=runs_root)
    ctx.ensure_dirs()

    html_p1 = """<!doctype html><html><head><title>Arctic Parka | FrostWear</title></head>
    <body><h1>Arctic Parka</h1><span class="p">$220</span><div class="c">Olive</div></body></html>"""
    p1_path = ctx.raw_html_dir / "p1.html"
    p1_path.write_text(html_p1, encoding="utf-8")

    ctx.sampled_meta_path.write_text(
        json.dumps(
            {
                "sample_index": 1,
                "rank": 1,
                "segment": "Short head",
                "url": "https://www.frostwear.example.com/p/arctic-parka",
                "total_catalog_products": 45,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    ctx.fetch_manifest_path.write_text(
        json.dumps(
            {
                "url": "https://www.frostwear.example.com/p/arctic-parka",
                "final_url": "https://www.frostwear.example.com/p/arctic-parka",
                "ok": True,
                "html_path": "raw_html/p1.html",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    ctx.listing_filters_path.write_text(
        json.dumps([{"name": "Colour", "options": ["Olive", "Black"]}]),
        encoding="utf-8",
    )
    ctx.run_summary_path.write_text(
        json.dumps(
            {
                "run_id": run_id,
                "input_url": "https://www.frostwear.example.com/outerwear",
                "mode": "mock",
                "discovery": {"total_products_detected": 45},
            }
        ),
        encoding="utf-8",
    )

    # Sequence of 5 OpenAI calls across Steps 2, 3, 4, 5, 6 with explicit token usages:
    # Step 2 (rule_synthesis): 10,000 uncached + 2,000 out -> $0.0020 + $0.0024 = $0.0044
    synth_payload = {
        "notes": "Simple FrostWear extractor",
        "spec_kv_rules": [],
        "fields": {
            "product_name": {"sources": [{"type": "css", "selector": "h1"}]},
            "price": {"sources": [{"type": "css", "selector": ".p"}], "transforms": ["parse_currency"]},
            "colour": {"sources": [{"type": "css", "selector": ".c"}]},
        },
    }
    schema_payload = {
        "retailer_name": "FrostWear",
        "category_name": "Outerwear",
        "search_url_template": "https://www.frostwear.example.com/search?q={q}",
        "filter_attrs": [{"name": "Colour", "label": "Colour", "multi_value": True}],
        "decision_attrs": [{"name": "Warmth", "label": "Warmth", "allowed_values": ["Light", "High"]}],
    }
    audit_payload = {
        "products": [
            {
                "n": 1,
                "subtype": "Parka",
                "today": {"Colour": {"st": "filter", "ev": "Olive"}, "Warmth": {"st": "na", "ev": ""}},
                "after": {
                    "Colour": {"v": "Olive", "status": "Unchanged", "src": "Shopper filter", "ev": "Olive", "conf": 1.0, "nba": False},
                    "Warmth": {"v": "High", "status": "Added", "src": "Product name", "ev": "Arctic Parka", "conf": 0.9, "nba": False},
                },
                "issues": [],
                "fixes": [],
            }
        ],
        "listing_issues": [],
    }
    queries_payload = {
        "queries": [
            {
                "id": "Q1",
                "attr": "Warmth",
                "q": "warm arctic parka",
                "kind": "Short",
                "required_criteria": {"Warmth": ["High"]},
                "excluded_criteria": {},
            }
        ]
    }
    findings_payload = {
        "key_findings": ["Warmth jumps from 0% to 100% filterable after enrichment."],
        "listing_issues": [],
    }

    call_specs = [
        (
            synth_payload,
            {"prompt_tokens": 10_000, "completion_tokens": 2_000},
        ),  # Step 2: $0.004400
        (
            schema_payload,
            {"prompt_tokens": 5_000, "completion_tokens": 1_000},
        ),  # Step 3: $0.002200
        (
            audit_payload,
            {
                "prompt_tokens": 25_000,
                "completion_tokens": 5_000,
                "prompt_tokens_details": {"cached_tokens": 5_000},
                "completion_tokens_details": {"reasoning_tokens": 1_500},
            },
        ),  # Step 4: 20K*0.2/1M + 5K*0.02/1M + 5K*1.2/1M = 0.004 + 0.0001 + 0.006 = $0.010100
        (
            queries_payload,
            {"prompt_tokens": 4_000, "completion_tokens": 1_000},
        ),  # Step 5: $0.002000
        (
            findings_payload,
            {"prompt_tokens": 2_000, "completion_tokens": 500},
        ),  # Step 6: $0.001000
    ]
    for payload, usage in call_specs:
        responses.add(
            responses.POST,
            "https://api.openai.com/v1/chat/completions",
            json={
                "model": "gpt-5.6-luna",
                "choices": [{"message": {"content": json.dumps(payload)}}],
                "usage": usage,
            },
            status=200,
        )

    tracker = RunCostTracker(ctx)
    cfg = LLMConfig(api_key="sk-cost-test", model="gpt-5.6-luna")
    extract_run_contents(
        ctx,
        rules_path=RULES_DIR / "default_pdp_rules.yaml",
        auto_synthesize=True,
        always_synthesize=True,
        per_run_rules=True,
        llm_config=cfg,
        cost_tracker=tracker,
    )
    run_phase2_analysis(
        ctx,
        search_mode="simulated",
        generate_workbooks=False,
        llm_config=cfg,
        cost_tracker=tracker,
    )

    assert len(responses.calls) == 5
    assert ctx.llm_usage_events_path.exists()
    assert ctx.cost_report_json_path.exists()
    assert ctx.cost_report_md_path.exists()

    report = RunCostReport.model_validate_json(
        ctx.cost_report_json_path.read_text(encoding="utf-8")
    )
    assert [s.step_number for s in report.steps] == [1, 2, 3, 4, 5, 6]
    assert [s.step_name for s in report.steps] == [
        "Smart Sampling",
        "Deep Page Read",
        "Dark Data Detection",
        "Enrichment",
        "Search Stress Test",
        "Impact Report",
    ]
    expected_step_costs = [0.0, 0.0044, 0.0022, 0.0101, 0.002, 0.001]
    for step, exp in zip(report.steps, expected_step_costs):
        assert math.isclose(step.total_cost_usd, exp, rel_tol=1e-7), (step.step_name, step.total_cost_usd)

    assert report.totals.total_llm_calls == 5
    assert math.isclose(report.totals.total_cost_usd, 0.0197, rel_tol=1e-7)
    assert math.isclose(sum(s.total_cost_usd for s in report.steps), report.totals.total_cost_usd, rel_tol=1e-7)

    md_text = ctx.cost_report_md_path.read_text(encoding="utf-8")
    assert "$0.019700" in md_text
    for s_name in ("Smart Sampling", "Deep Page Read", "Dark Data Detection", "Enrichment", "Search Stress Test", "Impact Report"):
        assert s_name in md_text

    # CLI `cost-report` command prints cleanly on backend
    cli_runner = CliRunner()
    cli_res = cli_runner.invoke(cli_app, ["cost-report", "--run-dir", str(ctx.run_dir)])
    assert cli_res.exit_code == 0, cli_res.output
    assert "Full Run" in cli_res.output
    assert "0.019700" in cli_res.output

    # STRICT BACKEND-ONLY PRIVACY CHECKS:
    # Cost files must NOT appear in WebApp APIs or downloads, nor in frontend dashboard payloads.
    web_app = WebApp(runs_root=runs_root, fixtures_dir=FIXTURES)
    for blocked_name in ("cost_report.json", "cost_report.md", "llm_usage_events.jsonl"):
        st, _, _, _ = web_app.handle_get(f"/api/runs/{run_id}/download/{blocked_name}")
        assert st == 400

    for api_path in (
        "/api/runs",
        f"/api/runs/{run_id}",
        "/api/dashboards",
        f"/api/runs/{run_id}/dashboard-data",
    ):
        st, _, body, _ = web_app.handle_get(api_path)
        assert st == 200
        body_text = body.decode("utf-8").lower()
        assert "cost_report" not in body_text
        assert "total_cost_usd" not in body_text
        assert "llm_usage_events" not in body_text

    dash_html = ctx.dashboard_html_path.read_text(encoding="utf-8").lower()
    assert "cost_report" not in dash_html
    assert "total_cost_usd" not in dash_html
