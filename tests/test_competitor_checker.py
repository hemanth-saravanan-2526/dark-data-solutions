"""Unit, integration, and strict privacy tests for the Competitor Filter Check feature."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import responses
import yaml
from pydantic import ValidationError
from typer.testing import CliRunner

from darkdata_scraper.cli import app as cli_app
from darkdata_scraper.config import (
    CompetitorBenchmarkConfig,
    CompetitorsRegistry,
    LLMConfig,
    RunContext,
    load_competitors_registry,
    resolve_competitor_benchmark,
)
from darkdata_scraper.cost_tracker import RunCostReport, RunCostTracker
from darkdata_scraper.discovery.page_fetcher import PageResponse
from darkdata_scraper.phase2.competitor_checker import (
    CompetitorAuditReport,
    extract_competitor_filters,
    run_automated_competitor_filter_check,
    run_competitor_filter_check,
)
from darkdata_scraper.phase2.dashboard_renderer import render_dashboard_html
from darkdata_scraper.phase2.models import (
    AttributeSpec,
    CategorySchema,
    DashboardDataset,
    DashboardMeta,
)
from darkdata_scraper.phase2.pipeline import run_phase2_analysis
from darkdata_scraper.web.server import WebApp

FIXTURES = Path(__file__).parent / "fixtures"


class _MappingPageFetcher:
    """Offline ListingPageFetcher returning deterministic HTML/status per URL."""

    def __init__(self, responses_by_url: dict[str, PageResponse]) -> None:
        self.responses_by_url = responses_by_url

    def fetch_page(self, url: str, expected_text: str | None = None) -> PageResponse:
        return self.responses_by_url.get(
            url,
            PageResponse(
                url=url,
                final_url=url,
                status_code=404,
                text="",
                ok=False,
                error="HTTP 404",
            ),
        )


class _StubCompetitorLLM:
    """Duck-typed Phase 2 LLM stub inspected via call_phase2_json."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def complete_json(self, system_prompt: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(payload)
        filters = payload.get("observed_filters") or []
        filter_text = " ".join(
            f"{f.get('name', '')}: {' '.join(f.get('options', []))}" for f in filters
        ).lower()

        results = []
        for attr in payload.get("decision_attributes", []):
            name = attr["name"]
            lname = name.lower()
            status = "No"
            filter_seen = "Not in filters"
            if "water" in lname and ("water resistant" in filter_text or "waterproof" in filter_text):
                status = "Yes"
                filter_seen = "Features: Water resistant"
            elif "lining" in lname and ("fleece" in filter_text or "warm lining" in filter_text):
                status = "Yes"
                filter_seen = "Lining: Fleece, Faux fur"
            elif "heel" in lname and "heel height" in filter_text:
                status = "Yes"
                filter_seen = "Heel height: Low, Mid, High"
            elif "width" in lname and ("wide" in filter_text or "fit" in filter_text):
                status = "Yes"
                filter_seen = "Fit: Wide fit"
            elif "insul" in lname and ("down" in filter_text or "insulation" in filter_text):
                status = "Yes"
                filter_seen = "Insulation: Down, Synthetic"
            results.append({"attribute": name, "status": status, "filter_seen": filter_seen})
        return {"results": results}


def _sample_competitor_html(filter_sections: list[tuple[str, list[str]]], include_sort: bool = False) -> str:
    sections_html = []
    for title, opts in filter_sections:
        lis = "".join(f"<li><label><input type='checkbox'/> {o}</label></li>" for o in opts)
        sections_html.append(f"<fieldset><legend>{title}</legend><ul>{lis}</ul></fieldset>")
    sort_html = (
        "<fieldset><legend>Sort by</legend><ul><li><label>Waterproof</label></li></ul></fieldset>"
        if include_sort
        else ""
    )
    cards = "<article class='product-card'><a href='/p/boot-1'>Leather Boot £90</a></article>" * 4
    return (
        "<html><head><title>Women's Boots</title></head><body>"
        f"<aside data-testid='filter-panel'>{''.join(sections_html)}{sort_html}</aside>"
        f"<main>{cards}<p>Showing 24 products · All waterproof leather boots</p></main>"
        "</body></html>"
    )


def _sample_schema(num_decision_attrs: int = 4) -> CategorySchema:
    all_dec = [
        AttributeSpec(name="Waterproof", label="Waterproof", group="decision", allowed_values=["Yes", "No"]),
        AttributeSpec(name="Warm lining", label="Warm lining", group="decision", allowed_values=["Fleece", "Unlined"]),
        AttributeSpec(name="Heel height", label="Heel height", group="decision", allowed_values=["Low", "Mid", "High"]),
        AttributeSpec(name="Width", label="Width", group="decision", allowed_values=["Standard", "Wide"]),
        AttributeSpec(name="Insulation", label="Insulation", group="decision", allowed_values=["Down", "Synthetic"]),
    ]
    return CategorySchema(
        retailer_name="ClientCo",
        domain="clientco.co.uk",
        category_name="Women's Boots",
        currency_code="GBP",
        currency_symbol="£",
        filter_attrs=[
            AttributeSpec(name="Brand", label="Brand", group="filter", allowed_values=["ClientCo"]),
            AttributeSpec(name="Colour", label="Colour", group="filter", allowed_values=["Black"]),
        ],
        decision_attrs=all_dec[:num_decision_attrs],
    )


def test_competitor_benchmark_config_enforces_exact_five_and_resolves_cleanly(tmp_path: Path):
    four_entries = [{"name": f"Comp{i}", "url": f"https://comp{i}.example/boots"} for i in range(4)]
    with pytest.raises(ValidationError):
        CompetitorBenchmarkConfig(
            market="UK",
            category_label="women's boots",
            competitors=four_entries,
        )

    six_entries = [{"name": f"Comp{i}", "url": f"https://comp{i}.example/boots"} for i in range(6)]
    with pytest.raises(ValidationError):
        CompetitorBenchmarkConfig(
            market="UK",
            category_label="women's boots",
            competitors=six_entries,
        )

    five_entries = [{"name": f"Comp{i}", "url": f"https://comp{i}.example/boots"} for i in range(5)]
    yaml_path = tmp_path / "competitors.yaml"
    yaml_path.write_text(
        yaml.safe_dump(
            {
                "benchmarks": [
                    {
                        "market": "UK",
                        "category_label": "women's boots",
                        "match_categories": ["womens boots", "boots"],
                        "match_domains": ["clientco.co.uk"],
                        "competitors": five_entries,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    registry = load_competitors_registry(yaml_path)
    assert len(registry.benchmarks) == 1

    matched = resolve_competitor_benchmark(
        registry,
        domain="www.clientco.co.uk",
        category_name="Women's Boots",
    )
    assert matched is not None
    assert matched.market == "UK"

    # Option A: unconfigured market/category returns None rather than guessing competitors
    unmatched = resolve_competitor_benchmark(
        registry,
        domain="other-shop.de",
        category_name="Men's Jackets",
    )
    assert unmatched is None
    assert isinstance(CompetitorsRegistry(), CompetitorsRegistry)


def test_filter_extraction_ignores_sort_and_search_controls():
    html = _sample_competitor_html(
        [("Features", ["Water resistant", "Breathable"]), ("Brand", ["Timberland"])],
        include_sort=True,
    )
    facets = extract_competitor_filters(html)
    names = [f["name"].lower() for f in facets]
    assert "features" in names
    assert "brand" in names
    assert all("sort" not in n for n in names)


def test_competitor_filter_check_synonyms_blocked_handling_and_strict_privacy(tmp_path: Path):
    runs_root = tmp_path / "runs"
    ctx = RunContext(run_id="run-comp-privacy", runs_root=runs_root)
    ctx.ensure_dirs()

    secret_competitors = [
        {"name": "SecretRetailerAlpha", "url": "https://secret-alpha-retail.example/womens-boots"},
        {"name": "SecretRetailerBeta", "url": "https://secret-beta-retail.example/womens-boots"},
        {"name": "SecretRetailerGamma", "url": "https://secret-gamma-retail.example/womens-boots"},
        {"name": "SecretRetailerDelta", "url": "https://secret-delta-retail.example/womens-boots"},
        {"name": "SecretRetailerEpsilon", "url": "https://secret-epsilon-retail.example/womens-boots"},
    ]
    benchmark = CompetitorBenchmarkConfig(
        market="UK",
        category_label="women's boots",
        competitors=secret_competitors,
    )

    # 4 readable pages + 1 bot-blocked page (HTTP 403 -> marked "Not checked", NEVER substituted)
    responses_by_url = {
        secret_competitors[0]["url"]: PageResponse(
            url=secret_competitors[0]["url"],
            final_url=secret_competitors[0]["url"],
            status_code=200,
            ok=True,
            text=_sample_competitor_html(
                [
                    ("Features", ["Water resistant"]),
                    ("Lining", ["Fleece", "Faux fur"]),
                    ("Heel height", ["Low", "Mid"]),
                    ("Fit", ["Wide fit"]),
                ]
            ),
        ),
        secret_competitors[1]["url"]: PageResponse(
            url=secret_competitors[1]["url"],
            final_url=secret_competitors[1]["url"],
            status_code=200,
            ok=True,
            text=_sample_competitor_html(
                [
                    ("Weatherproof", ["Waterproof"]),
                    ("Heel height", ["Flat", "High"]),
                ],
                include_sort=True,  # Sort mentioning Waterproof must NOT pollute filter check
            ),
        ),
        secret_competitors[2]["url"]: PageResponse(
            url=secret_competitors[2]["url"],
            final_url=secret_competitors[2]["url"],
            status_code=200,
            ok=True,
            text=_sample_competitor_html(
                [
                    ("Features", ["Water resistant"]),
                    ("Heel height", ["Mid"]),
                    ("Fit", ["Wide fit", "Regular"]),
                ]
            ),
        ),
        secret_competitors[3]["url"]: PageResponse(
            url=secret_competitors[3]["url"],
            final_url=secret_competitors[3]["url"],
            status_code=200,
            ok=True,
            text="<html><head><title>Just a moment...</title></head><body>Please verify you are human (captcha)</body></html>",
        ),
        secret_competitors[4]["url"]: PageResponse(
            url=secret_competitors[4]["url"],
            final_url=secret_competitors[4]["url"],
            status_code=403,
            ok=False,
            text="Access Denied",
            error="HTTP 403",
        ),
    }

    # Verify with 4 readable vs 3 readable; make comp4 a clean 200 listing so we test exact 4 of 5 checked!
    responses_by_url[secret_competitors[3]["url"]] = PageResponse(
        url=secret_competitors[3]["url"],
        final_url=secret_competitors[3]["url"],
        status_code=200,
        ok=True,
        text=_sample_competitor_html([("Brand", ["UGG"]), ("Colour", ["Black"])]),
    )

    schema = _sample_schema(num_decision_attrs=4)
    stub_llm = _StubCompetitorLLM()
    summary = run_competitor_filter_check(
        run_ctx=ctx,
        schema=schema,
        benchmark=benchmark,
        llm_client=stub_llm,
        fetcher=_MappingPageFetcher(responses_by_url),
        checked_date="04 Dec 2026",
    )

    assert summary.competitor_count == 5
    assert summary.checked_count == 4
    assert summary.market == "UK"
    assert summary.category_label == "women's boots"
    assert summary.checked_date == "04 Dec 2026"

    scores = {s.attribute: (s.yes, s.checked) for s in summary.attributes}
    assert scores == {
        "Waterproof": (3, 4),    # Alpha + Beta + Gamma yes; Delta no; Epsilon not checked
        "Warm lining": (1, 4),   # Alpha yes
        "Heel height": (3, 4),   # Alpha + Beta + Gamma yes
        "Width": (2, 4),         # Alpha + Gamma yes
    }

    # Internal working table contains all 20 rows (5 competitors x 4 attributes) + required columns
    assert ctx.competitor_audit_md_path.exists()
    md_text = ctx.competitor_audit_md_path.read_text(encoding="utf-8")
    assert "| Competitor | URL | Date checked | Attribute | Yes/No/Not checked | Filter name and values seen |" in md_text
    assert "SecretRetailerEpsilon" in md_text
    assert "| Not checked |" in md_text

    internal_obj = CompetitorAuditReport.model_validate_json(
        ctx.competitor_audit_json_path.read_text(encoding="utf-8")
    )
    assert len(internal_obj.rows) == 20
    assert sum(1 for r in internal_obj.rows if r.status == "Not checked") == 4

    # Build client DashboardDataset + standalone HTML & test STRICT PRIVACY ISOLATION
    dataset = DashboardDataset(
        meta=DashboardMeta(
            run_id=ctx.run_id,
            retailer_name=schema.retailer_name,
            domain=schema.domain,
            category_name=schema.category_name,
            input_url="https://clientco.co.uk/womens-boots",
            captured_date="04 Dec 2026",
            sample_size=0,
            total_catalog_products=0,
            model_used="gpt-6-luna",
            generated_at="2026-12-04T12:00:00Z",
        ),
        schema=schema,
        products=[],
        queries=[],
        key_findings=["Test finding."],
        summary_metrics={
            "kpi1": {"today_pct": 0, "after_pct": 80, "today_count": 0, "after_count": 0, "denom": 0},
            "kpi2_attr": None,
            "kpi3_attr": None,
            "filters_today_count": 2,
            "filters_after_count": 6,
            "search": {"query_count": 0, "all": {"M": 0, "N": 0, "W": 0, "total": 0, "match_pct": 0, "not_confirmed_pct": 0, "wrong_pct": 0, "not_matching_pct": 0}, "short": {}, "detailed": {}},
            "pilot_lift": {"total_pairs": 0, "found_today": 0, "found_after": 0, "by_attr": {}},
            "per_attribute": {},
            "per_subtype": [],
            "issues_total": 0,
        },
        competitor_benchmark=summary,
    )
    ctx.dashboard_data_path.write_text(dataset.model_dump_json(indent=2, by_alias=True), encoding="utf-8")
    render_dashboard_html(dataset, ctx.dashboard_html_path)

    client_json_text = ctx.dashboard_data_path.read_text(encoding="utf-8").lower()
    client_html_text = ctx.dashboard_html_path.read_text(encoding="utf-8").lower()

    # Zero competitor names or URLs may ever exist in client artifacts
    for entry in secret_competitors:
        assert entry["name"].lower() not in client_json_text
        assert entry["url"].lower() not in client_json_text
        assert "secret-" not in client_json_text
        assert entry["name"].lower() not in client_html_text
        assert entry["url"].lower() not in client_html_text
        assert "secret-" not in client_html_text

    # Anonymized benchmark payload is present in client artifacts
    assert '"checked_count": 4' in client_json_text
    assert "competitor_benchmark" in client_html_text
    assert "women's boots" in client_html_text

    # WebApp must NEVER serve internal competitor audit files or leak competitor identities
    web_app = WebApp(runs_root=runs_root, fixtures_dir=FIXTURES)
    for blocked_file in (
        "competitor_filter_audit.json",
        "competitor_filter_audit.md",
        "competitor_filter_audit.csv",
    ):
        st, _, _, _ = web_app.handle_get(f"/api/runs/{ctx.run_id}/download/{blocked_file}")
        assert st == 400

    for api_route in ("/api/runs", f"/api/runs/{ctx.run_id}", "/api/dashboards", f"/api/runs/{ctx.run_id}/dashboard-data"):
        st, _, body, _ = web_app.handle_get(api_route)
        assert st == 200
        body_lower = body.decode("utf-8").lower()
        for entry in secret_competitors:
            assert entry["name"].lower() not in body_lower
            assert "secret-" not in body_lower


def test_dynamic_decision_attribute_count_and_cost_tracker(tmp_path: Path):
    """Supports any number of discovered decision attributes (e.g. 5) and records cost under Step 6."""
    runs_root = tmp_path / "runs"
    ctx = RunContext(run_id="run-5-attrs", runs_root=runs_root)
    ctx.ensure_dirs()

    benchmark = CompetitorBenchmarkConfig(
        market="Germany",
        category_label="men's jackets",
        competitors=[{"name": f"CompDE{i}", "url": f"https://compde{i}.example/jackets"} for i in range(5)],
    )
    schema = _sample_schema(num_decision_attrs=5)

    # All 5 return HTTP 200 with all 5 attributes filterable
    html = _sample_competitor_html(
        [
            ("Features", ["Water resistant"]),
            ("Lining", ["Fleece"]),
            ("Heel height", ["Low"]),
            ("Fit", ["Wide fit"]),
            ("Insulation", ["Down"]),
        ]
    )
    fetcher = _MappingPageFetcher(
        {
            c.url: PageResponse(url=c.url, final_url=c.url, status_code=200, ok=True, text=html)
            for c in benchmark.competitors
        }
    )

    from darkdata_scraper.phase2.llm_client import Phase2LLMClient

    tracker = RunCostTracker(ctx)
    cfg = LLMConfig(api_key="sk-comp-test", model="gpt-6-luna")
    client = Phase2LLMClient(cfg, cost_tracker=tracker)

    llm_reply = {
        "results": [
            {"attribute": a.name, "status": "Yes", "filter_seen": f"{a.name}: Test"}
            for a in schema.decision_attrs
        ]
    }
    with responses.RequestsMock() as rsps:
        for _ in range(5):
            rsps.add(
                responses.POST,
                "https://api.openai.com/v1/chat/completions",
                json={
                    "model": "gpt-6-luna",
                    "choices": [{"message": {"content": json.dumps(llm_reply)}}],
                    "usage": {"prompt_tokens": 1000, "completion_tokens": 200},
                },
                status=200,
            )
        summary = run_competitor_filter_check(
            run_ctx=ctx,
            schema=schema,
            benchmark=benchmark,
            llm_client=client,
            fetcher=fetcher,
        )

    tracker.write_reports(run_status="completed")
    report = RunCostReport.model_validate_json(ctx.cost_report_json_path.read_text(encoding="utf-8"))
    assert len(report.steps) == 6
    assert report.totals.total_llm_calls == 5
    assert report.steps[5].step_key == "impact_report"
    assert report.steps[5].llm_calls == 5
    assert len(summary.attributes) == 5
    assert all(a.yes == 5 and a.checked == 5 for a in summary.attributes)


def test_cli_competitor_check_command_updates_dashboard_and_html(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """CLI `competitor-check` refreshes an existing run without touching other analytics."""
    runs_root = tmp_path / "runs"
    ctx = RunContext(run_id="run-cli-comp", runs_root=runs_root)
    ctx.ensure_dirs()

    schema = _sample_schema(num_decision_attrs=3)
    dataset = DashboardDataset(
        meta=DashboardMeta(
            run_id=ctx.run_id,
            retailer_name=schema.retailer_name,
            domain=schema.domain,
            category_name=schema.category_name,
            input_url="https://clientco.co.uk/womens-boots",
            captured_date="04 Dec 2026",
            sample_size=0,
            total_catalog_products=0,
            model_used="gpt-6-luna",
            generated_at="2026-12-04T12:00:00Z",
        ),
        schema=schema,
        products=[],
        queries=[],
        key_findings=["Initial finding"],
        summary_metrics={
            "kpi1": {"today_pct": 0, "after_pct": 0, "today_count": 0, "after_count": 0, "denom": 0},
            "kpi2_attr": None,
            "kpi3_attr": None,
            "filters_today_count": 2,
            "filters_after_count": 5,
            "search": {"query_count": 0, "all": {"M": 0, "N": 0, "W": 0, "total": 0, "match_pct": 0, "not_confirmed_pct": 0, "wrong_pct": 0, "not_matching_pct": 0}, "short": {}, "detailed": {}},
            "pilot_lift": {"total_pairs": 0, "found_today": 0, "found_after": 0, "by_attr": {}},
            "per_attribute": {},
            "per_subtype": [],
            "issues_total": 0,
        },
    )
    ctx.dashboard_data_path.write_text(dataset.model_dump_json(indent=2, by_alias=True), encoding="utf-8")

    comp_yaml = tmp_path / "team_competitors.yaml"
    comp_yaml.write_text(
        yaml.safe_dump(
            {
                "benchmarks": [
                    {
                        "market": "UK",
                        "category_label": "women's boots",
                        "match_domains": ["clientco.co.uk"],
                        "competitors": [
                            {"name": f"HiddenComp{i}", "url": f"https://hidden{i}.example/boots"}
                            for i in range(5)
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    sample_html = _sample_competitor_html([("Features", ["Water resistant"])])
    fake_fetcher = _MappingPageFetcher(
        {
            f"https://hidden{i}.example/boots": PageResponse(
                url=f"https://hidden{i}.example/boots",
                final_url=f"https://hidden{i}.example/boots",
                status_code=200,
                ok=True,
                text=sample_html,
            )
            for i in range(5)
        }
    )
    monkeypatch.setattr(
        "darkdata_scraper.cli.DirectHttpFetcher",
        lambda timeout=25.0: fake_fetcher,
    )
    monkeypatch.setenv("OPENAI_API_KEY", "sk-cli-comp-test")

    llm_reply = {
        "results": [
            {"attribute": "Waterproof", "status": "Yes", "filter_seen": "Features: Water resistant"},
            {"attribute": "Warm lining", "status": "No", "filter_seen": "Not in filters"},
            {"attribute": "Heel height", "status": "No", "filter_seen": "Not in filters"},
        ]
    }
    with responses.RequestsMock() as rsps:
        for _ in range(5):
            rsps.add(
                responses.POST,
                "https://api.openai.com/v1/chat/completions",
                json={
                    "model": "gpt-6-luna",
                    "choices": [{"message": {"content": json.dumps(llm_reply)}}],
                    "usage": {"prompt_tokens": 500, "completion_tokens": 100},
                },
                status=200,
            )
        runner = CliRunner()
        res = runner.invoke(
            cli_app,
            [
                "competitor-check",
                "--run-dir",
                str(ctx.run_dir),
                "--mode",
                "direct",
                "--competitors-file",
                str(comp_yaml),
            ],
        )

    assert res.exit_code == 0, res.output
    updated = DashboardDataset.model_validate_json(ctx.dashboard_data_path.read_text(encoding="utf-8"))
    assert updated.competitor_benchmark is not None
    assert updated.competitor_benchmark.attributes[0].yes == 5
    assert updated.competitor_benchmark.attributes[1].yes == 0
    assert ctx.dashboard_html_path.exists()
    html_text = ctx.dashboard_html_path.read_text(encoding="utf-8")
    assert "HiddenComp" not in html_text
    assert "hidden0.example" not in html_text
    assert "Filter available on competitor website" in html_text
    assert "Not in competitor filters" in html_text
    # Suppress unused import warning on run_phase2_analysis
    assert callable(run_phase2_analysis)


def test_automated_competitor_discovery_skips_blocked_refills_to_five_and_isolates_privacy(tmp_path: Path):
    """
    Automated flow discovers candidates via GPT-6 Luna Responses web_search, excludes client domain
    & duplicates, skips blocked/CAPTCHA/empty sites via Orchestrator fetcher, refills to 5 working
    competitors, tracks web_search tool fees, and never leaks picked or skipped competitors to client outputs.
    """
    from darkdata_scraper.phase2.llm_client import Phase2LLMClient

    runs_root = tmp_path / "runs"
    ctx = RunContext(run_id="run-auto-comp", runs_root=runs_root)
    ctx.ensure_dirs()

    schema = _sample_schema(num_decision_attrs=4)
    round1_discovery = {
        "market": "UK",
        "category_label": "women's boots",
        "competitors": [
            {"name": "ClientSelf", "url": "https://www.clientco.co.uk/womens-boots"},
            {"name": "SearchBadUrl", "url": "https://www.zalando.co.uk/women/?q=womens+boots"},
            {"name": "BlockedStoreOne", "url": "https://blocked1-retail.co.uk/boots"},
            {"name": "CaptchaStoreTwo", "url": "https://captcha2-retail.co.uk/boots"},
            {"name": "TwoFacetThinShell", "url": "https://thin2-retail.co.uk/boots"},
            {"name": "WorkStoreA", "url": "https://work-a-retail.co.uk/boots"},
            {"name": "WorkStoreADup", "url": "https://shop.work-a-retail.co.uk/other-boots"},
            {"name": "WorkStoreB", "url": "https://work-b-retail.co.uk/boots"},
            {"name": "EmptyShellThree", "url": "https://empty3-retail.co.uk/boots"},
            {"name": "WorkStoreC", "url": "https://work-c-retail.co.uk/boots"},
        ],
    }
    round2_refill = {
        "market": "UK",
        "category_label": "women's boots",
        "competitors": [
            {"name": "WorkStoreD", "url": "https://work-d-retail.co.uk/boots"},
            {"name": "WorkStoreE", "url": "https://work-e-retail.co.uk/boots"},
        ],
    }

    responses_by_url = {
        "https://blocked1-retail.co.uk/boots": PageResponse(
            url="https://blocked1-retail.co.uk/boots",
            final_url="https://blocked1-retail.co.uk/boots",
            status_code=403,
            ok=False,
            text="Access Denied",
            error="HTTP 403",
        ),
        "https://captcha2-retail.co.uk/boots": PageResponse(
            url="https://captcha2-retail.co.uk/boots",
            final_url="https://captcha2-retail.co.uk/boots",
            status_code=200,
            ok=True,
            text="<html><head><title>Just a moment...</title></head><body>Please verify you are human (captcha)</body></html>",
        ),
        "https://thin2-retail.co.uk/boots": PageResponse(
            url="https://thin2-retail.co.uk/boots",
            final_url="https://thin2-retail.co.uk/boots",
            status_code=200,
            ok=True,
            text=_sample_competitor_html([("Brand", ["Next"]), ("Colour", ["Black"])]),
        ),
        "https://empty3-retail.co.uk/boots": PageResponse(
            url="https://empty3-retail.co.uk/boots",
            final_url="https://empty3-retail.co.uk/boots",
            status_code=200,
            ok=True,
            text="<html><head><title>Women's Boots</title></head><body><main>" + ("Boot " * 120) + " £90</main></body></html>",
        ),
        "https://work-a-retail.co.uk/boots": PageResponse(
            url="https://work-a-retail.co.uk/boots",
            final_url="https://work-a-retail.co.uk/boots",
            status_code=200,
            ok=True,
            text=_sample_competitor_html([("Brand", ["A"]), ("Colour", ["Black"]), ("Features", ["Water resistant"]), ("Width", ["Wide fit"])]),
        ),
        "https://work-b-retail.co.uk/boots": PageResponse(
            url="https://work-b-retail.co.uk/boots",
            final_url="https://work-b-retail.co.uk/boots",
            status_code=200,
            ok=True,
            text=_sample_competitor_html([("Brand", ["B"]), ("Colour", ["Tan"]), ("Weatherproof", ["Waterproof"]), ("Heel height", ["Low"])]),
        ),
        "https://work-c-retail.co.uk/boots": PageResponse(
            url="https://work-c-retail.co.uk/boots",
            final_url="https://work-c-retail.co.uk/boots",
            status_code=200,
            ok=True,
            text=_sample_competitor_html([("Brand", ["Timberland"]), ("Colour", ["Brown"]), ("Size", ["UK 5"])]),
        ),
        "https://work-d-retail.co.uk/boots": PageResponse(
            url="https://work-d-retail.co.uk/boots",
            final_url="https://work-d-retail.co.uk/boots",
            status_code=200,
            ok=True,
            text=_sample_competitor_html([("Brand", ["D"]), ("Lining", ["Fleece"]), ("Heel height", ["Mid"])]),
        ),
        "https://work-e-retail.co.uk/boots": PageResponse(
            url="https://work-e-retail.co.uk/boots",
            final_url="https://work-e-retail.co.uk/boots",
            status_code=200,
            ok=True,
            text=_sample_competitor_html([("Size", ["UK 6"]), ("Features", ["Water resistant"]), ("Fit", ["Wide fit"])]),
        ),
    }

    classify_yes_water = {
        "results": [
            {"attribute": "Waterproof", "status": "Yes", "filter_seen": "Features: Water resistant"},
            {"attribute": "Warm lining", "status": "No", "filter_seen": "Not in filters"},
            {"attribute": "Heel height", "status": "No", "filter_seen": "Not in filters"},
            {"attribute": "Width", "status": "Yes", "filter_seen": "Width: Wide fit"},
        ]
    }
    classify_all_no = {
        "results": [
            {"attribute": a.name, "status": "No", "filter_seen": "Not in filters"}
            for a in schema.decision_attrs
        ]
    }

    tracker = RunCostTracker(ctx)
    client = Phase2LLMClient(LLMConfig(api_key="sk-auto-test", model="gpt-6-luna"), cost_tracker=tracker)

    with responses.RequestsMock() as rsps:
        # 1st discovery /v1/responses call (includes 2 web_search calls)
        rsps.add(
            responses.POST,
            "https://api.openai.com/v1/responses",
            json={
                "model": "gpt-6-luna",
                "output": [
                    {"type": "web_search_call", "id": "ws_1"},
                    {"type": "web_search_call", "id": "ws_2"},
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": json.dumps(round1_discovery)}],
                    },
                ],
                "usage": {"input_tokens": 2000, "output_tokens": 300},
            },
            status=200,
        )
        # Classification calls for WorkStoreA, WorkStoreB, WorkStoreC
        for reply in (classify_yes_water, classify_yes_water, classify_all_no):
            rsps.add(
                responses.POST,
                "https://api.openai.com/v1/chat/completions",
                json={
                    "model": "gpt-6-luna",
                    "choices": [{"message": {"content": json.dumps(reply)}}],
                    "usage": {"prompt_tokens": 800, "completion_tokens": 120},
                },
                status=200,
            )
        # 2nd refill /v1/responses call (1 web_search call)
        rsps.add(
            responses.POST,
            "https://api.openai.com/v1/responses",
            json={
                "model": "gpt-6-luna",
                "output": [
                    {"type": "web_search_call", "id": "ws_3"},
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": json.dumps(round2_refill)}],
                    },
                ],
                "usage": {"input_tokens": 1800, "output_tokens": 200},
            },
            status=200,
        )
        # Classification calls for WorkStoreD, WorkStoreE
        for reply in (classify_all_no, classify_yes_water):
            rsps.add(
                responses.POST,
                "https://api.openai.com/v1/chat/completions",
                json={
                    "model": "gpt-6-luna",
                    "choices": [{"message": {"content": json.dumps(reply)}}],
                    "usage": {"prompt_tokens": 800, "completion_tokens": 120},
                },
                status=200,
            )

        summary = run_automated_competitor_filter_check(
            run_ctx=ctx,
            schema=schema,
            input_url="https://www.clientco.co.uk/womens-boots",
            llm_client=client,
            fetcher=_MappingPageFetcher(responses_by_url),
            target_count=5,
            max_candidates=15,
            checked_date="07 Dec 2026",
        )

    assert summary is not None
    assert summary.competitor_count == 5
    assert summary.checked_count == 5
    assert summary.market == "UK"
    assert summary.category_label == "women's boots"
    scores = {s.attribute: (s.yes, s.checked) for s in summary.attributes}
    assert scores == {
        "Waterproof": (3, 5),
        "Warm lining": (0, 5),
        "Heel height": (0, 5),
        "Width": (3, 5),
    }

    # Verify backend audit JSON/MD capture all 5 selected sites & all 3 skipped sites
    audit_report = CompetitorAuditReport.model_validate_json(
        ctx.competitor_audit_json_path.read_text(encoding="utf-8")
    )
    assert audit_report.discovery_mode == "auto"
    assert len(audit_report.rows) == 20  # 5 working competitors x 4 decision attributes
    assert len(audit_report.skipped_candidates) == 4
    skipped_names = {s.competitor for s in audit_report.skipped_candidates}
    assert skipped_names == {"BlockedStoreOne", "CaptchaStoreTwo", "TwoFacetThinShell", "EmptyShellThree"}
    assert "zalando.co.uk" not in {s.url for s in audit_report.skipped_candidates}

    md_text = ctx.competitor_audit_md_path.read_text(encoding="utf-8")
    assert "## Skipped / Blocked Candidates" in md_text
    assert "BlockedStoreOne" in md_text
    assert "WorkStoreE" in md_text

    # Cost report includes Step 6 calls + 3 live web_search calls ($0.03)
    cost_rep = tracker.write_reports(run_status="completed")
    assert cost_rep.totals.web_search_calls == 3
    assert cost_rep.totals.tool_cost_usd == pytest.approx(0.03)

    # Strict privacy: render dashboard & query WebApp
    dataset = DashboardDataset(
        meta=DashboardMeta(
            run_id=ctx.run_id,
            retailer_name=schema.retailer_name,
            domain=schema.domain,
            category_name=schema.category_name,
            input_url="https://www.clientco.co.uk/womens-boots",
            captured_date="07 Dec 2026",
            sample_size=0,
            total_catalog_products=0,
            model_used="gpt-6-luna",
            generated_at="2026-12-07T06:00:00Z",
        ),
        schema=schema,
        products=[],
        queries=[],
        key_findings=["Test finding."],
        summary_metrics={
            "kpi1": {"today_pct": 0, "after_pct": 75, "today_count": 0, "after_count": 0, "denom": 0},
            "kpi2_attr": None,
            "kpi3_attr": None,
            "filters_today_count": 2,
            "filters_after_count": 5,
            "search": {"query_count": 0, "all": {"M": 0, "N": 0, "W": 0, "total": 0, "match_pct": 0, "not_confirmed_pct": 0, "wrong_pct": 0, "not_matching_pct": 0}, "short": {}, "detailed": {}},
            "pilot_lift": {"total_pairs": 0, "found_today": 0, "found_after": 0, "by_attr": {}},
            "per_attribute": {},
            "per_subtype": [],
            "issues_total": 0,
        },
        competitor_benchmark=summary,
    )
    ctx.dashboard_data_path.write_text(dataset.model_dump_json(indent=2, by_alias=True), encoding="utf-8")
    render_dashboard_html(dataset, ctx.dashboard_html_path)

    client_json_lower = ctx.dashboard_data_path.read_text(encoding="utf-8").lower()
    client_html_lower = ctx.dashboard_html_path.read_text(encoding="utf-8").lower()
    for forbidden in ("workstore", "work-a", "work-e", "blockedstore", "captchastore", "emptyshell"):
        assert forbidden not in client_json_lower
        assert forbidden not in client_html_lower

    web_app = WebApp(runs_root=runs_root, fixtures_dir=FIXTURES)
    for api_route in ("/api/runs", f"/api/runs/{ctx.run_id}", "/api/dashboards", f"/api/runs/{ctx.run_id}/dashboard-data"):
        st, _, body, _ = web_app.handle_get(api_route)
        assert st == 200
        body_lower = body.decode("utf-8").lower()
        assert "workstore" not in body_lower
        assert "blockedstore" not in body_lower


def test_spa_filter_extraction_and_hybrid_discovery_routing(tmp_path: Path):
    """extract_listing_filters handles collapsed refinement buttons & inline JSON facets, and hybrid config routes discovery to Sol."""
    from bs4 import BeautifulSoup
    from darkdata_scraper.discovery.listing_crawler import extract_listing_filters
    from darkdata_scraper.phase2.llm_client import Phase2LLMClient

    spa_html = """
    <html><body>
      <ul data-auto-id="mediumRefinements">
        <li><button>Sort</button></li>
        <li><button>Brand</button></li>
        <li><button>Colour</button></li>
        <li><button>Boot Height</button></li>
      </ul>
      <script id="plpState" type="application/json">
        {"facets": [
          {"name": "Closure", "facetValues": [{"name": "Zip"}, {"name": "Lace-up"}]},
          {"name": "Price Range", "facetValues": [{"name": "Under £50"}]}
        ]}
      </script>
    </body></html>
    """
    facets = extract_listing_filters(BeautifulSoup(spa_html, "html.parser"))
    facet_names = [f.name for f in facets]
    assert "Brand" in facet_names
    assert "Boot Height" in facet_names
    assert "Closure" in facet_names
    assert "Sort" not in facet_names
    assert "Price Range" not in facet_names

    # Hybrid default routes discovery -> gpt-6.2-sol, filter check -> gpt-6-luna
    ctx = RunContext(run_id="run-hybrid-comp", runs_root=tmp_path / "runs")
    ctx.ensure_dirs()
    tracker = RunCostTracker(ctx)
    hybrid_cfg = LLMConfig(api_key="sk-hybrid-test")
    assert hybrid_cfg.effective_brain_model == "gpt-6.2-sol"
    assert hybrid_cfg.effective_phase2_model == "gpt-6-luna"
    client = Phase2LLMClient(hybrid_cfg, cost_tracker=tracker)
    assert client.config.effective_brain_model == "gpt-6.2-sol"
