"""Unit and integration tests for backend-only GPT-6 Luna cost tracking & reporting."""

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
    pricing_for_model,
)
from darkdata_scraper.extraction.content_extractor import extract_run_contents
from darkdata_scraper.phase2.pipeline import run_phase2_analysis
from darkdata_scraper.web.server import WebApp

FIXTURES = Path(__file__).parent / "fixtures"
RULES_DIR = PACKAGE_ROOT / "configs" / "rules"


def test_gpt6_luna_pricing_math_standard_cached_write_reasoning_long_context_and_web_search():
    pricing = ModelPricing()
    assert pricing.model_name == "gpt-6-luna"
    assert pricing.cache_write_per_1m_usd == 0.125

    # Backward-compatible GPT-5.6 Luna + GPT-6.1 Terra + GPT-6.2 Sol lookups
    legacy_pricing = pricing_for_model("gpt-5.6-luna")
    assert legacy_pricing.model_name == "gpt-5.6-luna"
    assert legacy_pricing.input_per_1m_usd == 0.20
    assert legacy_pricing.output_per_1m_usd == 1.20

    terra_pricing = pricing_for_model("gpt-6.1-terra")
    assert terra_pricing.model_name == "gpt-6.1-terra"
    assert terra_pricing.input_per_1m_usd == 1.00
    assert terra_pricing.output_per_1m_usd == 5.00

    sol_pricing = pricing_for_model("gpt-6.2-sol")
    assert sol_pricing.model_name == "gpt-6.2-sol"
    assert sol_pricing.input_per_1m_usd == 2.00
    assert sol_pricing.cached_input_per_1m_usd == 0.10
    assert sol_pricing.cache_write_per_1m_usd == 2.50
    assert sol_pricing.output_per_1m_usd == 10.00

    # 1. Long-context request (>272K -> 2x input, 1.5x output):
    #    1M uncached ($0.20) + 1M cached ($0.02) + 1M cache write ($0.25) + 1M output ($0.75) = $1.22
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

    cost_over = calculate_call_cost(usage_std, pricing)
    assert cost_over.long_context_tier is True
    assert cost_over.input_cost_usd == 0.20
    assert cost_over.cached_input_cost_usd == 0.02
    assert cost_over.cache_write_cost_usd == 0.25
    assert cost_over.output_cost_usd == 0.75
    assert math.isclose(cost_over.total_cost_usd, 1.22, rel_tol=1e-9)

    # 2. Exact standard-tier math (<272,000 prompt tokens) + web_search tool fee ($0.01/call):
    #    100K total input = 50K uncached ($0.005) + 30K cached ($0.0003) + 20K cache write ($0.0025)
    #    10K completion (incl. 6K reasoning, NOT double-billed) = $0.005
    #    2 web_search calls = $0.02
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
    cost_norm = calculate_call_cost(usage_norm, pricing, web_search_calls=2)
    assert cost_norm.long_context_tier is False
    assert math.isclose(cost_norm.input_cost_usd, 0.005, rel_tol=1e-9)
    assert math.isclose(cost_norm.cached_input_cost_usd, 0.0003, rel_tol=1e-9)
    assert math.isclose(cost_norm.cache_write_cost_usd, 0.0025, rel_tol=1e-9)
    assert math.isclose(cost_norm.output_cost_usd, 0.005, rel_tol=1e-9)
    assert math.isclose(cost_norm.tool_cost_usd, 0.02, rel_tol=1e-9)
    assert math.isclose(cost_norm.total_cost_usd, 0.0328, rel_tol=1e-9)

    # 3. Boundary check: 272,000 exact -> standard 1x rates; 272,001 -> long-context 2x in / 1.5x out
    u_exact = extract_token_usage({"prompt_tokens": 272_000, "completion_tokens": 1_000})
    u_above = extract_token_usage({"prompt_tokens": 272_001, "completion_tokens": 1_000})
    c_exact = calculate_call_cost(u_exact, pricing)
    c_above = calculate_call_cost(u_above, pricing)
    assert c_exact.long_context_tier is False
    assert c_exact.effective_input_per_1m_usd == 0.10
    assert c_exact.effective_output_per_1m_usd == 0.50
    assert c_above.long_context_tier is True
    assert c_above.effective_input_per_1m_usd == 0.20
    assert c_above.effective_output_per_1m_usd == 0.75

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
    monkeypatch.setenv("OPENAI_MODEL", "gpt-6-luna")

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
                "model": "gpt-6-luna",
                "choices": [{"message": {"content": json.dumps(payload)}}],
                "usage": usage,
            },
            status=200,
        )

    tracker = RunCostTracker(ctx)
    cfg = LLMConfig(api_key="sk-cost-test", model="gpt-6-luna")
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
    expected_step_costs = [0.0, 0.002, 0.001, 0.00455, 0.0009, 0.00045]
    for step, exp in zip(report.steps, expected_step_costs):
        assert math.isclose(step.total_cost_usd, exp, rel_tol=1e-7), (step.step_name, step.total_cost_usd)

    assert report.totals.total_llm_calls == 5
    assert math.isclose(report.totals.total_cost_usd, 0.0089, rel_tol=1e-7)
    assert math.isclose(sum(s.total_cost_usd for s in report.steps), report.totals.total_cost_usd, rel_tol=1e-7)

    md_text = ctx.cost_report_md_path.read_text(encoding="utf-8")
    assert "$0.008900" in md_text
    for s_name in ("Smart Sampling", "Deep Page Read", "Dark Data Detection", "Enrichment", "Search Stress Test", "Impact Report"):
        assert s_name in md_text

    # CLI `cost-report` command prints cleanly on backend
    cli_runner = CliRunner()
    cli_res = cli_runner.invoke(cli_app, ["cost-report", "--run-dir", str(ctx.run_dir)])
    assert cli_res.exit_code == 0, cli_res.output
    assert "Full Run" in cli_res.output
    assert "0.008900" in cli_res.output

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


def test_hybrid_sol_and_luna_mixed_run_cost_aggregation(tmp_path: Path):
    """Hybrid runs price brain calls at gpt-6.2-sol rates and bulk calls at gpt-6-luna rates."""
    ctx = RunContext(run_id="cost-hybrid-01", runs_root=tmp_path / "runs")
    ctx.ensure_dirs()
    tracker = RunCostTracker(ctx)

    # Step 2 brain (gpt-6.2-sol): 10K input ($0.02) + 1K output ($0.01) = $0.03
    tracker.record_call(
        step_key="deep_page_read",
        operation="rule_synthesis",
        model_requested="gpt-6.2-sol",
        raw_usage={"prompt_tokens": 10_000, "completion_tokens": 1_000},
    )
    # Step 4 bulk (gpt-6-luna): 100K input ($0.01) + 10K output ($0.005) = $0.015
    tracker.record_call(
        step_key="enrichment",
        operation="product_audit_enrich_batch_1",
        model_requested="gpt-6-luna",
        raw_usage={"prompt_tokens": 100_000, "completion_tokens": 10_000},
    )

    report = tracker.write_reports(run_status="completed", sample_size=4)
    assert report.models_used == ["gpt-6.2-sol", "gpt-6-luna"]
    assert math.isclose(report.steps[1].total_cost_usd, 0.03, rel_tol=1e-9)
    assert math.isclose(report.steps[3].total_cost_usd, 0.015, rel_tol=1e-9)
    assert math.isclose(report.totals.total_cost_usd, 0.045, rel_tol=1e-9)
    md = ctx.cost_report_md_path.read_text(encoding="utf-8")
    assert "`gpt-6.2-sol + gpt-6-luna`" in md
    assert "| 2 | `rule_synthesis` | `gpt-6.2-sol` |" in md
    assert "| 4 | `product_audit_enrich_batch_1` | `gpt-6-luna` |" in md
