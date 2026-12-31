"""Unified Typer CLI for Phase 1: discover, fetch, extract, and run."""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Optional
import webbrowser

import typer
from rich.console import Console
from rich.table import Table

from darkdata_scraper.config import (
    LLMConfig,
    OrchestratorConfig,
    RunContext,
    load_app_config,
    load_site_profile,
)
from darkdata_scraper.cost_tracker import RunCostReport, RunCostTracker
from darkdata_scraper.discovery.link_extractor import discover_pdp_links
from darkdata_scraper.discovery.page_fetcher import (
    DirectHttpFetcher,
    ListingPageFetcher,
    MockFixtureFetcher,
    OrchestratorListingFetcher,
)
from darkdata_scraper.extraction.content_extractor import extract_run_contents
from darkdata_scraper.extraction.rule_synthesizer import synthesize_site_rules_for_run
from darkdata_scraper.models import CategoryScope, RunSummary
from darkdata_scraper.orchestrator.batch_runner import load_urls_from_txt, run_batch_fetch
from darkdata_scraper.orchestrator.client import OrchestratorClient
from darkdata_scraper.orchestrator.fallback import write_fallback_summary
from darkdata_scraper.orchestrator.mock_client import MockOrchestratorClient
from darkdata_scraper.phase2.pipeline import run_phase2_analysis

app = typer.Typer(help="Dark Data Solutions Phase 1 Scraping & Extraction CLI")
console = Console()


def _build_listing_fetcher(
    mode: Literal["live", "mock", "direct"],
    run_id: str,
    orch_cfg: OrchestratorConfig,
    fixtures_dir: Path | None,
) -> ListingPageFetcher:
    if mode == "mock":
        if fixtures_dir is None:
            raise typer.BadParameter("--fixtures-dir is required when --mode mock")
        return MockFixtureFetcher(fixtures_dir)
    if mode == "direct":
        return DirectHttpFetcher()
    return OrchestratorListingFetcher(OrchestratorClient(orch_cfg), run_id=run_id)


def _build_fetch_client(
    mode: Literal["live", "mock"],
    orch_cfg: OrchestratorConfig,
    fixtures_dir: Path | None,
):
    if mode == "mock":
        if fixtures_dir is None:
            raise typer.BadParameter("--fixtures-dir is required when --mode mock")
        return MockOrchestratorClient(fixtures_dir)
    return OrchestratorClient(orch_cfg)


def _parse_core_types(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    return parts


@app.command()
def discover(
    url: str = typer.Argument(..., help="Target e-commerce listing or category URL"),
    run_id: Optional[str] = typer.Option(None, "--run-id", help="Run ID ([A-Za-z0-9._-]+)"),
    mode: Literal["live", "mock", "direct"] = typer.Option(
        "live", "--mode", help="Listing fetch mode: live (Orchestrator), direct (HTTP), or mock"
    ),
    site_config: Optional[Path] = typer.Option(None, "--site-config", help="Override site YAML"),
    fixtures_dir: Optional[Path] = typer.Option(None, "--fixtures-dir", help="Mock fixtures dir"),
    max_pages: Optional[int] = typer.Option(None, "--max-pages", help="Override max pages cap"),
    core_types: Optional[str] = typer.Option(
        None, "--core-types", help="Comma-separated core product types (e.g. 'Boots,Wellies')"
    ),
    scope: Optional[str] = typer.Option(
        None, "--scope", help="Optional agreed category scope note (e.g. 'Adult mountain bikes only')"
    ),
    exclude_types: Optional[str] = typer.Option(
        None, "--exclude-types", help="Comma-separated excluded product types (e.g. 'e-MTBs,kids bikes')"
    ),
    from_full_list: Optional[Path] = typer.Option(
        None, "--from-full-list", help="Reuse an existing category_full_list.json without re-crawling"
    ),
    expected_text: Optional[str] = typer.Option(
        None, "--expected-text", help="Optional text required on listing pages"
    ),
) -> None:
    """Stage 1: Resolve sort, save full list, dedup by Product ID, run eligibility checks & sample 25 PDPs."""
    run_ctx = RunContext(run_id=run_id)
    profile = load_site_profile(site_config)
    if max_pages is not None:
        profile.discovery.max_pages = max_pages

    parsed_core = _parse_core_types(core_types)
    parsed_excl = _parse_core_types(exclude_types)
    cat_scope = None
    if scope or parsed_excl or parsed_core:
        cand_scope = CategoryScope(
            scope_note=(scope or "").strip(),
            include_types=list(parsed_core or []),
            exclude_types=list(parsed_excl or []),
        )
        if not cand_scope.is_empty():
            cat_scope = cand_scope

    orch_cfg = OrchestratorConfig()
    fetcher = _build_listing_fetcher(mode, run_ctx.run_id, orch_cfg, fixtures_dir)
    verifier = _build_fetch_client(mode, orch_cfg, fixtures_dir) if mode in {"live", "mock"} else None
    result = discover_pdp_links(
        url,
        run_ctx,
        fetcher,
        profile,
        expected_text=expected_text,
        core_product_types=parsed_core,
        pdp_verifier_client=verifier,
        from_full_list=from_full_list,
        category_scope=cat_scope,
    )

    table = Table(title=f"Stage 1 Discovery ({run_ctx.run_id})")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="bold")
    table.add_row("Resolved URL", result.sort_resolution.resolved_url)
    table.add_row("Sort Source", result.sort_resolution.sort_source)
    table.add_row("Traversal Mode", result.traversal_mode)
    table.add_row("Unique Catalog N (C)", f"{result.total_products_detected} (C={result.cutoff_c if result.cutoff_c is not None else '-'})")
    table.add_row("ID Duplicates Removed", str(result.duplicates_removed))
    table.add_row("Sampled PDP URLs", str(result.sampled_count))
    table.add_row("Eligibility Skips Logged", str(result.skips_count))
    table.add_row("Page-1 Filter Facets", str(result.filter_facets_count))
    table.add_row("Rejected Links", str(result.rejected_count))
    table.add_row("Output File", str(run_ctx.pdp_urls_path))
    console.print(table)


@app.command()
def fetch(
    urls: Path = typer.Option(..., "--urls", help="Path to pdp_urls.txt"),
    run_id: Optional[str] = typer.Option(None, "--run-id", help="Run ID ([A-Za-z0-9._-]+)"),
    mode: Literal["live", "mock"] = typer.Option("live", "--mode", help="live or mock"),
    concurrency: int = typer.Option(2, "--concurrency", min=1, max=8),
    resume: bool = typer.Option(False, "--resume", help="Skip already fetched URLs"),
    limit: Optional[int] = typer.Option(None, "--limit", help="Limit number of URLs fetched"),
    expected_text: Optional[str] = typer.Option(None, "--expected-text"),
    fixtures_dir: Optional[Path] = typer.Option(None, "--fixtures-dir"),
    compress_html: bool = typer.Option(False, "--compress-html", help="Save .html.gz snapshots"),
) -> None:
    """Stage 2: Fetch PDP HTMLs via the Orchestration Agent API and save locally."""
    run_ctx = RunContext(run_id=run_id)
    orch_cfg = OrchestratorConfig(concurrency=concurrency, compress_html=compress_html)
    client = _build_fetch_client(mode, orch_cfg, fixtures_dir)
    url_list = load_urls_from_txt(urls)

    summary = run_batch_fetch(
        url_list,
        run_ctx,
        client,
        orch_cfg,
        resume=resume,
        limit=limit,
        expected_text=expected_text,
    )

    table = Table(title=f"Stage 2 Batch Fetch ({run_ctx.run_id})")
    table.add_column("Metric", style="cyan")
    table.add_column("Count", style="bold")
    table.add_row("Total URLs", str(summary.total_urls))
    table.add_row("Skipped (Resume)", str(summary.skipped_resume))
    table.add_row("Succeeded", str(summary.succeeded))
    table.add_row("Permanent Failed (404)", str(summary.permanent_failed))
    table.add_row("Retryable Failed (DLQ)", str(summary.retryable_failed))
    table.add_row("Truncated Warnings", str(summary.truncated_warnings))
    console.print(table)


@app.command()
def extract(
    run_dir: Path = typer.Option(..., "--run-dir", help="Run directory containing fetch_manifest.jsonl"),
    rules: Optional[Path] = typer.Option(None, "--rules", help="Extraction rules YAML path"),
    auto_synthesize: bool = typer.Option(
        True, "--auto-synthesize/--no-auto-synthesize", help="Auto-synthesize site rules via LLM when gaps exist"
    ),
) -> None:
    """Stage 3: Parse locally saved HTML snapshots offline using YAML rules."""
    run_ctx = RunContext(run_id=run_dir.name, runs_root=run_dir.parent)
    llm_cfg = LLMConfig()
    cost_tracker = RunCostTracker(run_ctx)
    qa = extract_run_contents(
        run_ctx,
        rules_path=rules,
        auto_synthesize=auto_synthesize and llm_cfg.auto_synthesize,
        llm_config=llm_cfg,
        cost_tracker=cost_tracker,
    )
    cost_tracker.write_reports(run_status="completed", sample_size=qa.total_pages)

    table = Table(title=f"Stage 3 Content Extraction ({run_ctx.run_id})")
    table.add_column("Field", style="cyan")
    table.add_column("Fill Rate %", style="bold")
    for fname, rate in qa.field_fill_rates_pct.items():
        table.add_row(fname, f"{rate:.1f}% ({qa.field_fill_counts.get(fname, 0)}/{qa.total_pages})")
    console.print(table)
    if qa.site_rules_used:
        console.print(f"[green]Cached site override applied:[/green] {qa.site_rules_used}")


@app.command("synthesize-rules")
def synthesize_rules(
    run_dir: Path = typer.Option(..., "--run-dir", help="Run directory containing cached HTML snapshots"),
    rules: Optional[Path] = typer.Option(None, "--rules", help="Base extraction rules YAML path"),
    force: bool = typer.Option(False, "--force", help="Overwrite existing cached site override if present"),
) -> None:
    """Layer 2: Use configured OpenAI model once on cached HTML to generate configs/rules/sites/<domain>.yaml."""
    run_ctx = RunContext(run_id=run_dir.name, runs_root=run_dir.parent)
    cost_tracker = RunCostTracker(run_ctx)
    res = synthesize_site_rules_for_run(
        run_ctx,
        base_rules_path=rules,
        force=force,
        cost_tracker=cost_tracker,
    )
    table = Table(title=f"Layer 2 Rule Synthesis ({res.domain})")
    table.add_column("Property", style="cyan")
    table.add_column("Value", style="bold")
    table.add_row("Status", res.status)
    table.add_row("Model", res.model)
    table.add_row("Benchmark Targets", f"{res.before_filled} -> {res.after_filled}")
    table.add_row("Target Fields", ", ".join(res.target_fields) or "-")
    table.add_row("Site Rule File", res.site_rules_path or "-")
    table.add_row("Notes", res.notes or res.error or "-")
    console.print(table)
    sample_pages: int | None = None
    if res.status == "synthesized":
        qa_re = extract_run_contents(run_ctx, rules_path=rules, auto_synthesize=False)
        sample_pages = qa_re.total_pages
        console.print("[green]Re-extracted run using newly synthesized site rules.[/green]")
    cost_tracker.write_reports(
        run_status="completed" if res.status != "error" else "failed",
        sample_size=sample_pages,
    )


@app.command()
def run(
    url: str = typer.Argument(..., help="Target e-commerce listing or category URL"),
    run_id: Optional[str] = typer.Option(None, "--run-id", help="Run ID ([A-Za-z0-9._-]+)"),
    mode: Literal["live", "mock"] = typer.Option("live", "--mode", help="live or mock"),
    concurrency: int = typer.Option(2, "--concurrency", min=1, max=8),
    site_config: Optional[Path] = typer.Option(None, "--site-config"),
    rules: Optional[Path] = typer.Option(None, "--rules"),
    fixtures_dir: Optional[Path] = typer.Option(None, "--fixtures-dir"),
    max_pages: Optional[int] = typer.Option(None, "--max-pages", help="Override max listing pages cap"),
    core_types: Optional[str] = typer.Option(
        None, "--core-types", help="Comma-separated core product types (e.g. 'Boots,Wellies')"
    ),
    scope: Optional[str] = typer.Option(
        None, "--scope", help="Optional agreed category scope note (e.g. 'Adult mountain bikes only')"
    ),
    exclude_types: Optional[str] = typer.Option(
        None, "--exclude-types", help="Comma-separated excluded product types (e.g. 'e-MTBs,kids bikes')"
    ),
    from_full_list: Optional[Path] = typer.Option(
        None, "--from-full-list", help="Reuse an existing category_full_list.json without re-crawling"
    ),
    expected_text: Optional[str] = typer.Option(None, "--expected-text"),
    resume: bool = typer.Option(False, "--resume"),
    auto_synthesize: bool = typer.Option(
        True, "--auto-synthesize/--no-auto-synthesize", help="Auto-synthesize site rules via LLM when gaps exist"
    ),
) -> None:
    """Run Phase 1 end-to-end: discover (~25 eligible PDPs) -> fetch (Orchestrator) -> extract (offline)."""
    run_ctx = RunContext(run_id=run_id)
    profile = load_site_profile(site_config)
    if max_pages is not None:
        profile.discovery.max_pages = max_pages
    orch_cfg = OrchestratorConfig(concurrency=concurrency)

    parsed_core = _parse_core_types(core_types)
    parsed_excl = _parse_core_types(exclude_types)
    cat_scope = None
    if scope or parsed_excl or parsed_core:
        cand_scope = CategoryScope(
            scope_note=(scope or "").strip(),
            include_types=list(parsed_core or []),
            exclude_types=list(parsed_excl or []),
        )
        if not cand_scope.is_empty():
            cat_scope = cand_scope

    listing_fetcher = _build_listing_fetcher(mode, run_ctx.run_id, orch_cfg, fixtures_dir)
    fetch_client = _build_fetch_client(mode, orch_cfg, fixtures_dir)
    cli_app_cfg = load_app_config()
    discovery_res = discover_pdp_links(
        url,
        run_ctx,
        listing_fetcher,
        profile,
        expected_text=expected_text,
        core_product_types=parsed_core,
        pdp_verifier_client=fetch_client,
        from_full_list=from_full_list,
        llm_config=LLMConfig() if mode != "mock" else None,
        enable_auto_category_relevance=cli_app_cfg.enable_auto_category_relevance if mode != "mock" else False,
        category_scope=cat_scope,
    )
    if discovery_res.sampled_count == 0:
        console.print(
            f"[bold red]Stage 1 failed:[/bold red] No organic PDP links were discovered on "
            f"{discovery_res.sort_resolution.resolved_url} ({discovery_res.rejected_count} non-product links rejected)."
        )
        raise typer.Exit(code=1)

    pdp_urls = load_urls_from_txt(run_ctx.pdp_urls_path)
    fetch_summary = run_batch_fetch(
        pdp_urls,
        run_ctx,
        fetch_client,
        orch_cfg,
        resume=resume or run_ctx.fetch_manifest_path.exists(),
    )

    llm_cfg = LLMConfig()
    cost_tracker = RunCostTracker(run_ctx)
    qa_report = extract_run_contents(
        run_ctx,
        rules_path=rules,
        auto_synthesize=auto_synthesize and llm_cfg.auto_synthesize,
        llm_config=llm_cfg,
        cost_tracker=cost_tracker,
    )
    cost_tracker.write_reports(run_status="completed", sample_size=qa_report.total_pages)
    write_fallback_summary(run_ctx)

    summary = RunSummary(
        run_id=run_ctx.run_id,
        input_url=url,
        resolved_sorted_url=discovery_res.sort_resolution.resolved_url,
        sort_source=discovery_res.sort_resolution.sort_source,
        mode=mode,
        orchestrator_dashboard_url=f"{orch_cfg.base_url}/",
        discovery=discovery_res,
        fetch=fetch_summary,
        extraction_qa=qa_report,
    )
    run_ctx.run_summary_path.write_text(summary.model_dump_json(indent=2), encoding="utf-8")

    console.print(
        f"[bold green]Phase 1 complete[/bold green] for run [cyan]{run_ctx.run_id}[/cyan] -> "
        f"{discovery_res.sampled_count} sampled, {fetch_summary.succeeded} fetched, "
        f"{qa_report.total_pages} extracted. Artifacts: {run_ctx.run_dir}"
    )


@app.command()
def analyze(
    run_dir: Path = typer.Option(..., "--run-dir", help="Completed Phase 1 run directory"),
    search_mode: Literal["simulated", "live"] = typer.Option(
        "simulated", "--search-mode", help="Search audit mode: simulated (offline benchmark) or live"
    ),
    workbooks: bool = typer.Option(
        True, "--workbooks/--no-workbooks", help="Export the 4 formula-driven Excel workbooks"
    ),
) -> None:
    """Phase 2: Dynamic schema discovery, audit/enrichment, search simulation & dashboard export."""
    run_ctx = RunContext(run_id=run_dir.name, runs_root=run_dir.parent)
    cost_tracker = RunCostTracker(run_ctx)
    dataset = run_phase2_analysis(
        run_ctx,
        search_mode=search_mode,
        generate_workbooks=workbooks,
        cost_tracker=cost_tracker,
        on_event=lambda msg: console.print(f"[cyan][phase2][/cyan] {msg}"),
    )
    m = dataset.summary_metrics
    k1 = m["kpi1"]
    se = m["search"]["all"]
    lift = m["pilot_lift"]

    table = Table(title=f"Phase 2 Dark Data Intelligence ({dataset.meta.retailer_name} · {dataset.meta.category_name})")
    table.add_column("Metric", style="dark_orange")
    table.add_column("Value", style="bold")
    table.add_row("Decision Attributes Filterable", f"{k1['today_pct']}% -> {k1['after_pct']}%")
    table.add_row("Search Not Matching (Top 10)", f"{se['not_matching_pct']}% ({dataset.meta.search_mode})")
    table.add_row("Pilot Search Lift", f"{lift['found_today']} -> {lift['found_after']} of {lift['total_pairs']}")
    table.add_row("Issues / Brand Approval Queue", f"{m['issues_total']} issues · {len(dataset.brand_approval_queue)} approvals")
    table.add_row("Standalone Dashboard", str(run_ctx.dashboard_html_path))
    if workbooks:
        table.add_row("Excel Workbooks Dir", str(run_ctx.workbooks_dir))
    console.print(table)


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host"),
    port: int = typer.Option(8080, "--port", help="Bind port"),
    open_browser: bool = typer.Option(False, "--open", help="Open Web UI in default browser"),
    fixtures_dir: Optional[Path] = typer.Option(None, "--fixtures-dir", help="Fixtures dir for mock runs"),
    runs_dir: Optional[Path] = typer.Option(None, "--runs-dir", help="Runs directory (defaults to ./runs)"),
) -> None:
    """Launch the local HTML frontend & backend console."""
    from darkdata_scraper.web.server import run_server

    url = f"http://{host}:{port}"
    console.print(f"[bold cyan]Dark Data Solutions Console[/bold cyan] running at [link={url}]{url}[/link]")
    console.print("Press Ctrl+C to stop.")
    if open_browser:
        webbrowser.open(url)
    run_server(host=host, port=port, runs_root=runs_dir, fixtures_dir=fixtures_dir)


@app.command("cost-report")
def cost_report(
    run_dir: Path = typer.Option(..., "--run-dir", help="Run directory containing LLM cost artifacts"),
    rebuild: bool = typer.Option(
        False, "--rebuild", help="Recompute cost_report.json and cost_report.md from llm_usage_events.jsonl"
    ),
) -> None:
    """Display the backend-only 6-step + total GPT-6 Luna cost report for a run."""
    run_ctx = RunContext(run_id=run_dir.name, runs_root=run_dir.parent)
    if not run_ctx.run_dir.exists():
        console.print(f"[bold red]Run directory not found:[/bold red] {run_ctx.run_dir}")
        raise typer.Exit(code=1)

    tracker = RunCostTracker(run_ctx)
    if rebuild or not run_ctx.cost_report_json_path.exists():
        report = tracker.write_reports(run_status="completed")
    else:
        report = RunCostReport.model_validate_json(
            run_ctx.cost_report_json_path.read_text(encoding="utf-8")
        )

    table = Table(title=f"LLM Cost Report — {report.run_id} ({report.pricing.model_name})")
    table.add_column("Step", justify="right", style="cyan", no_wrap=True)
    table.add_column("Stage", style="bold", no_wrap=True)
    table.add_column("Calls", justify="right", no_wrap=True)
    table.add_column("Input", justify="right", no_wrap=True)
    table.add_column("Cached", justify="right", no_wrap=True)
    table.add_column("Output", justify="right", no_wrap=True)
    table.add_column("Cost (USD)", justify="right", style="green", no_wrap=True)
    table.add_column("Share", justify="right", no_wrap=True)

    for step in report.steps:
        table.add_row(
            str(step.step_number),
            step.step_name,
            str(step.llm_calls),
            f"{step.uncached_input_tokens:,}",
            f"{step.cached_input_tokens:,}",
            f"{step.completion_tokens:,}",
            f"${step.total_cost_usd:.6f}",
            f"{step.share_of_total_cost_pct:.1f}%",
        )

    t = report.totals
    table.add_row(
        "Total",
        "Full Run",
        str(t.total_llm_calls),
        f"{t.uncached_input_tokens:,}",
        f"{t.cached_input_tokens:,}",
        f"{t.completion_tokens:,}",
        f"${t.total_cost_usd:.6f}",
        "100.0%",
        style="bold",
    )
    console.print(table)
    console.print(
        f"[bold green]Total Run LLM Cost:[/bold green] ${t.total_cost_usd:.6f} USD "
        f"({t.total_llm_calls} calls)"
    )
    console.print(
        f"Saved JSON: [cyan]{run_ctx.cost_report_json_path}[/cyan] · "
        f"Markdown: [cyan]{run_ctx.cost_report_md_path}[/cyan]"
    )


@app.command("rerender-dashboards")
def rerender_dashboards(
    runs_dir: Optional[Path] = typer.Option(None, "--runs-dir", help="Runs directory (defaults to ./runs)"),
) -> None:
    """Regenerate standalone dark_data_dashboard.html from dashboard_data.json for all saved runs."""
    from darkdata_scraper.phase2.dashboard_renderer import render_dashboard_html
    from darkdata_scraper.phase2.models import DashboardDataset

    root = (runs_dir or (Path.cwd() / "runs")).resolve()
    if not root.exists():
        console.print(f"[bold red]Runs directory not found:[/bold red] {root}")
        raise typer.Exit(code=1)

    count = 0
    for d in sorted(root.iterdir()):
        if not d.is_dir():
            continue
        data_path = d / "dashboard_data.json"
        if not data_path.exists():
            continue
        dataset = DashboardDataset.model_validate_json(data_path.read_text(encoding="utf-8"))
        out = render_dashboard_html(dataset, d / "dark_data_dashboard.html")
        console.print(f"[green]Rendered[/green] {out} ({out.stat().st_size:,} bytes)")
        count += 1
    console.print(f"Regenerated {count} standalone dashboard HTML file(s).")


@app.command("competitor-check")
def competitor_check(
    run_dir: Path = typer.Option(..., "--run-dir", help="Completed Phase 2 run directory containing dashboard_data.json"),
    mode: Literal["live", "direct", "llm-only"] = typer.Option(
        "live",
        "--mode",
        help="Competitor check mode: live (Orchestrator), direct (requests.Session), or llm-only (single gpt-6-luna estimate)",
    ),
    competitors_file: Optional[Path] = typer.Option(
        None,
        "--competitors-file",
        help="Optional YAML override; by default fresh automated discovery runs via GPT-6 Luna web search + Orchestrator",
    ),
) -> None:
    """Run fresh automated Competitor Filter Check for a completed run without modifying other outputs."""
    from darkdata_scraper.config import (
        load_app_config,
        load_competitors_registry,
        resolve_competitor_benchmark,
    )
    from darkdata_scraper.phase2.competitor_checker import (
        run_automated_competitor_filter_check,
        run_competitor_filter_check,
        run_llm_only_competitor_filter_check,
    )
    from darkdata_scraper.phase2.dashboard_renderer import render_dashboard_html
    from darkdata_scraper.phase2.llm_client import Phase2LLMClient
    from darkdata_scraper.phase2.models import DashboardDataset

    run_ctx = RunContext(run_id=run_dir.name, runs_root=run_dir.parent)
    if not run_ctx.dashboard_data_path.exists():
        console.print(f"[bold red]dashboard_data.json not found:[/bold red] {run_ctx.dashboard_data_path}")
        raise typer.Exit(code=1)

    dataset = DashboardDataset.model_validate_json(
        run_ctx.dashboard_data_path.read_text(encoding="utf-8")
    )
    app_cfg = load_app_config()
    tracker = RunCostTracker(run_ctx)
    llm_client = Phase2LLMClient(LLMConfig(), cost_tracker=tracker)

    if mode == "llm-only" and competitors_file is None:
        summary = run_llm_only_competitor_filter_check(
            run_ctx=run_ctx,
            schema=dataset.schema_info,
            input_url=dataset.meta.input_url,
            llm_client=llm_client,
            target_count=app_cfg.competitor_target_count,
            on_event=lambda msg: console.print(f"[cyan][competitors][/cyan] {msg}"),
        )
        if summary is None:
            console.print("[bold red]LLM-only competitor check did not return a valid benchmark.[/bold red]")
            raise typer.Exit(code=1)
    else:
        fetcher: ListingPageFetcher = (
            OrchestratorListingFetcher(OrchestratorClient(OrchestratorConfig()), run_id=f"{run_ctx.run_id}-comp")
            if mode == "live"
            else DirectHttpFetcher(timeout=25.0)
        )

        if competitors_file is not None:
            registry = load_competitors_registry(competitors_file)
            benchmark = resolve_competitor_benchmark(
                registry,
                domain=dataset.schema_info.domain,
                category_name=dataset.schema_info.category_name,
                input_url=dataset.meta.input_url,
            )
            if benchmark is None:
                console.print(
                    f"[yellow]No matching 5-competitor benchmark found for {dataset.schema_info.domain} · "
                    f"{dataset.schema_info.category_name} in {competitors_file}[/yellow]"
                )
                raise typer.Exit(code=1)
            summary = run_competitor_filter_check(
                run_ctx=run_ctx,
                schema=dataset.schema_info,
                benchmark=benchmark,
                llm_client=llm_client,
                fetcher=fetcher,
                on_event=lambda msg: console.print(f"[cyan][competitors][/cyan] {msg}"),
            )
        else:
            summary = run_automated_competitor_filter_check(
                run_ctx=run_ctx,
                schema=dataset.schema_info,
                input_url=dataset.meta.input_url,
                llm_client=llm_client,
                fetcher=fetcher,
                target_count=app_cfg.competitor_target_count,
                max_candidates=app_cfg.competitor_max_candidates,
                on_event=lambda msg: console.print(f"[cyan][competitors][/cyan] {msg}"),
            )
            if summary is None:
                console.print("[bold red]Automated competitor discovery did not return a valid benchmark.[/bold red]")
                raise typer.Exit(code=1)

    tracker.write_reports(run_status="completed", sample_size=dataset.meta.sample_size)

    dataset.competitor_benchmark = summary
    run_ctx.dashboard_data_path.write_text(
        dataset.model_dump_json(indent=2, by_alias=True),
        encoding="utf-8",
    )
    render_dashboard_html(dataset, run_ctx.dashboard_html_path)

    table = Table(
        title=(
            f"Competitor Filter Benchmark — {summary.market} · {summary.category_label} "
            f"({summary.checked_count}/{summary.competitor_count} verified)"
        )
    )
    table.add_column("Decision Attribute", style="bold")
    table.add_column("Verified Filters", justify="right", style="dark_orange")
    for score in summary.attributes:
        table.add_row(score.attribute, f"{score.yes} of {score.checked}")
    console.print(table)
    console.print(f"Internal audit table saved to: [cyan]{run_ctx.competitor_audit_md_path}[/cyan]")
