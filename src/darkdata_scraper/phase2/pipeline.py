"""End-to-end Phase 2 orchestrator: Schema -> Audit/Enrich -> Search Sim -> Dashboard & Workbooks."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from darkdata_scraper.config import (
    PACKAGE_ROOT,
    LLMConfig,
    OrchestratorConfig,
    RunContext,
    load_app_config,
    load_competitors_registry,
    resolve_competitor_benchmark,
)
from darkdata_scraper.cost_tracker import RunCostTracker
from darkdata_scraper.discovery.page_fetcher import (
    ListingPageFetcher,
    OrchestratorListingFetcher,
)
from darkdata_scraper.orchestrator.client import OrchestratorClient
from darkdata_scraper.phase2.competitor_checker import (
    run_automated_competitor_filter_check,
    run_competitor_filter_check,
    run_llm_only_competitor_filter_check,
)
from darkdata_scraper.phase2.dashboard_renderer import render_dashboard_html
from darkdata_scraper.phase2.llm_client import Phase2LLMClient, call_phase2_json, resolve_brain_model
from darkdata_scraper.phase2.logo_extractor import ensure_retailer_logo_url
from darkdata_scraper.phase2.metrics import compute_summary_metrics
from darkdata_scraper.phase2.models import (
    AuditedProduct,
    CategorySchema,
    CompetitorBenchmarkSummary,
    DashboardDataset,
    DashboardMeta,
    SearchQueryResult,
)
from darkdata_scraper.phase2.product_auditor import audit_and_enrich_products
from darkdata_scraper.phase2.schema_discoverer import discover_category_schema
from darkdata_scraper.phase2.search_simulator import generate_and_run_search_audit
from darkdata_scraper.phase2.translator import (
    detect_dataset_language,
    translate_dashboard_dataset_to_english,
)
from darkdata_scraper.phase2.workbook_exporter import export_brand_approval_csv, export_phase2_workbooks

_FINDINGS_SYSTEM_PROMPT = """You are writing the Executive Key Findings bullets for an e-commerce Dark Data Solution report.
Given `sample_size`, computed `summary_metrics`, product contradiction examples, and top search failures, write 5 to 6 concise, high-impact executive findings backed strictly by the supplied numbers.

CRITICAL TERMINOLOGY:
- `summary_metrics.kpi1.today_count`, `after_count`, and `denom` count applicable (product x decision_attribute) cells across the `sample_size` sampled products. NEVER refer to `kpi1.denom` or `kpi1.after_count` as "sampled products" — call them "applicable attribute cells" or "attribute instances" (and cite `sample_size` when mentioning how many products were audited).
- If `category_pollution` is present and `category_pollution.is_major_finding` is true (`pollution_pct >= 10%`), you MUST promote it to the FIRST bullet in `key_findings` citing exact `non_core_count`, `total_catalog_items`, `pollution_pct%`, and top concrete non-core examples, AND include it in `listing_issues`.

Return ONLY a valid JSON object:
{
  "key_findings": [
    "5–6 concise bullets citing exact counts/percentages from summary_metrics and specific real examples from the catalog."
  ],
  "listing_issues": [
    "Optional additional catalog/listing-level issues observed across the sample."
  ]
}"""


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.strip():
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    out.append(obj)
            except json.JSONDecodeError:
                continue
    return out


def _format_pollution_finding(
    cp: dict[str, Any],
    category_name: str,
    sample_size: int,
) -> str:
    top_types = [
        str(t.get("type")).strip().lower()
        for t in (cp.get("top_non_core_types") or [])
        if isinstance(t, dict) and t.get("type")
    ][:3]
    if not top_types:
        top_types = [
            str(e.get("type")).strip().lower()
            for e in (cp.get("examples") or [])
            if isinstance(e, dict) and e.get("type")
        ][:3]
    examples_str = ", ".join(dict.fromkeys(top_types)) if top_types else "accessories and parts"
    pct_val = float(cp.get("pollution_pct") or 0.0)
    nc_cnt = int(cp.get("non_core_count") or 0)
    tot_cnt = int(cp.get("total_catalog_items") or 0)
    action = (
        f"excluded from the {sample_size}-product audit sample"
        if cp.get("filtering_applied", True)
        else "present across the listing"
    )
    return (
        f"Category pollution: {pct_val:.0f}% of the {category_name} listing ({nc_cnt} of {tot_cnt} products) "
        f"are non-core items (e.g., {examples_str}), {action}."
    )


def _generate_executive_findings(
    schema: CategorySchema,
    products: list[AuditedProduct],
    queries: list[SearchQueryResult],
    summary_metrics: dict[str, Any],
    listing_issues: list[str],
    llm_client: Phase2LLMClient,
    category_pollution: dict[str, Any] | None = None,
) -> tuple[list[str], list[str]]:
    sample_issues = [
        {"n": p.n, "name": p.name, "issues": p.issues}
        for p in products
        if p.issues
    ][:8]
    top_bad_queries = [
        {"q": q.q, "attr": q.attr, "reason": q.reason, "rel": len(q.rel), "found_today": sum(1 for pn in q.rel if (q.pos.get(str(pn)) or 999) <= 20)}
        for q in queries
    ][:8]
    is_major_pollution = bool(category_pollution and category_pollution.get("is_major_finding"))
    canon_pollution_bullet = (
        _format_pollution_finding(category_pollution, schema.category_name, len(products))
        if is_major_pollution and category_pollution is not None
        else None
    )

    def _enforce_pollution(findings_list: list[str], li_list: list[str]) -> tuple[list[str], list[str]]:
        if not canon_pollution_bullet or not category_pollution:
            return findings_list, li_list
        nc_token = str(category_pollution.get("non_core_count") or "")
        already_in_kf = any(
            ("pollution" in f.lower() or "non-core" in f.lower() or "non core" in f.lower())
            and (not nc_token or nc_token in f)
            for f in findings_list
        )
        out_kf = list(findings_list) if already_in_kf else [canon_pollution_bullet, *findings_list]
        already_in_li = any("category pollution" in x.lower() for x in li_list)
        out_li = list(li_list) if already_in_li else [canon_pollution_bullet, *li_list]
        return out_kf[:7], out_li

    try:
        resp = call_phase2_json(
            llm_client,
            _FINDINGS_SYSTEM_PROMPT,
            {
                "retailer_name": schema.retailer_name,
                "category_name": schema.category_name,
                "sample_size": len(products),
                "summary_metrics": summary_metrics,
                "category_pollution": category_pollution,
                "sample_product_issues": sample_issues,
                "listing_issues": listing_issues,
                "top_queries": top_bad_queries,
            },
            step_key="impact_report",
            operation="executive_findings",
            model_override=resolve_brain_model(llm_client),
        )
        findings = [str(f).strip() for f in (resp.get("key_findings") or []) if str(f).strip()]
        extra_li = [str(x).strip() for x in (resp.get("listing_issues") or []) if str(x).strip()]
        merged_li = list(dict.fromkeys([*listing_issues, *extra_li]))
        if findings:
            return _enforce_pollution(findings[:7], merged_li)
    except Exception:
        pass

    # Deterministic numeric fallback if findings generation fails
    k1 = summary_metrics.get("kpi1", {})
    se = (summary_metrics.get("search") or {}).get("all", {})
    fallback = [
        f"Decision attributes jump from {k1.get('today_pct', 0)}% filterable today to {k1.get('after_pct', 0)}% after enrichment across {len(products)} sampled products.",
        f"{se.get('not_matching_pct', 0)}% of top-10 search results fail to match across {len(queries)} benchmark shopper queries.",
        f"{summary_metrics.get('issues_total', 0)} product-level data contradictions and quality issues were flagged across the sample.",
    ]
    return _enforce_pollution(fallback, listing_issues)


def run_phase2_analysis(
    run_ctx: RunContext,
    *,
    search_mode: str | None = None,
    generate_workbooks: bool | None = None,
    llm_config: LLMConfig | None = None,
    cost_tracker: RunCostTracker | None = None,
    competitors_config_path: Path | None = None,
    competitor_fetcher: ListingPageFetcher | None = None,
    enable_competitor_check: bool | None = None,
    competitor_fallback_mode: str | None = None,
    on_event: Callable[[str], None] | None = None,
) -> DashboardDataset:
    """
    Execute complete Phase 2 pipeline on an existing Phase 1 run directory and persist
    dashboard_data.json, dark_data_dashboard.html, brand_approval_queue.csv, and 4 Excel workbooks.
    """
    def _emit(msg: str) -> None:
        if on_event is not None:
            on_event(msg)

    if not run_ctx.extracted_jsonl_path.exists():
        raise FileNotFoundError(
            f"Phase 1 extracted products not found: {run_ctx.extracted_jsonl_path}. "
            "Run Stage 1-3 extraction first."
        )

    raw_products = _read_jsonl(run_ctx.extracted_jsonl_path)
    if not raw_products:
        raise RuntimeError(f"No extracted products found in {run_ctx.extracted_jsonl_path}")

    listing_filters: list[dict[str, Any]] = []
    if run_ctx.listing_filters_path.exists():
        try:
            loaded_f = json.loads(run_ctx.listing_filters_path.read_text(encoding="utf-8"))
            if isinstance(loaded_f, list):
                listing_filters = loaded_f
        except json.JSONDecodeError:
            listing_filters = []

    run_summary: dict[str, Any] = {}
    if run_ctx.run_summary_path.exists():
        try:
            run_summary = json.loads(run_ctx.run_summary_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            run_summary = {}

    sampled_meta = _read_jsonl(run_ctx.sampled_meta_path)
    input_url = str(run_summary.get("input_url") or raw_products[0].get("source_url") or "")
    total_catalog = int(
        ((run_summary.get("discovery") or {}).get("total_products_detected"))
        or (sampled_meta[0].get("total_catalog_products") if sampled_meta else 0)
        or len(raw_products)
    )
    captured_date = datetime.now(timezone.utc).strftime("%d %b %Y")
    if run_ctx.run_summary_path.exists():
        ts = run_ctx.run_summary_path.stat().st_mtime
        captured_date = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%d %b %Y")

    app_cfg = load_app_config()
    effective_search_mode = search_mode or app_cfg.search_audit_mode
    effective_generate_workbooks = (
        app_cfg.generate_backend_workbooks
        if generate_workbooks is None
        else generate_workbooks
    )

    cfg = llm_config or LLMConfig()
    tracker = cost_tracker or RunCostTracker(run_ctx)
    llm_client = Phase2LLMClient(cfg, cost_tracker=tracker)
    _emit(f"Starting Phase 2 Dark Data Intelligence using model={cfg.effective_phase2_model}")

    run_succeeded = False
    try:
        # Step 1: Dynamic Category & Decision Schema Discovery
        schema = discover_category_schema(raw_products, listing_filters, input_url, llm_client, on_event=_emit)
        _emit(
            f"Schema discovered for {schema.retailer_name} · {schema.category_name}: "
            f"{len(schema.filter_attrs)} baseline filters, {len(schema.decision_attrs)} decision attributes"
        )

        # Step 2: Batched BEFORE Audit + Contradictions + Grounded AFTER Enrichment
        audited_products, approval_queue, listing_issues = audit_and_enrich_products(
            schema,
            raw_products,
            listing_filters,
            llm_client,
            on_event=_emit,
        )
        _emit(
            f"Audited {len(audited_products)} products · flagged {sum(len(p.issues) for p in audited_products)} issues · "
            f"queued {len(approval_queue)} items for brand approval"
        )

        # Step 3: Search Discovery Audit & Simulation
        queries, actual_search_mode = generate_and_run_search_audit(
            schema,
            audited_products,
            llm_client,
            search_mode=effective_search_mode,
            total_catalog=total_catalog,
            run_id=run_ctx.run_id,
            on_event=_emit,
        )

        # Step 4: Deterministic Metrics + Executive Key Findings
        summary_metrics = compute_summary_metrics(schema, audited_products, queries)
        category_pollution: dict[str, Any] | None = None
        if run_ctx.sampling_audit_path.exists():
            try:
                sa_payload = json.loads(run_ctx.sampling_audit_path.read_text(encoding="utf-8"))
                if isinstance(sa_payload, dict) and isinstance(sa_payload.get("category_pollution"), dict):
                    category_pollution = sa_payload["category_pollution"]
                    summary_metrics["category_pollution"] = category_pollution
            except json.JSONDecodeError:
                category_pollution = None
        _emit("Synthesizing executive key findings...")
        key_findings, listing_issues = _generate_executive_findings(
            schema,
            audited_products,
            queries,
            summary_metrics,
            listing_issues,
            llm_client,
            category_pollution=category_pollution,
        )

        retailer_logo_url = ensure_retailer_logo_url(run_ctx, input_url=input_url)

        competitor_benchmark: CompetitorBenchmarkSummary | None = None
        auto_comp_enabled = enable_competitor_check is True or (
            enable_competitor_check is None
            and app_cfg.enable_competitor_check
            and (competitor_fetcher is not None or effective_search_mode != "simulated")
        )
        effective_fallback_mode = (
            competitor_fallback_mode
            if competitor_fallback_mode is not None
            else app_cfg.competitor_fallback_mode
        ).strip().lower()
        llm_fallback_enabled = (
            not auto_comp_enabled
            and effective_fallback_mode == "llm_only"
            and (competitor_fallback_mode == "llm_only" or effective_search_mode != "simulated")
        )
        if competitors_config_path is not None and enable_competitor_check is not False:
            registry = load_competitors_registry(competitors_config_path)
            matched_bench = resolve_competitor_benchmark(
                registry,
                domain=schema.domain,
                category_name=schema.category_name,
                input_url=input_url,
            )
            if matched_bench is not None:
                _emit(
                    f"Checking competitor filters ({matched_bench.market} · "
                    f"{matched_bench.category_label})..."
                )
                competitor_benchmark = run_competitor_filter_check(
                    run_ctx=run_ctx,
                    schema=schema,
                    benchmark=matched_bench,
                    llm_client=llm_client,
                    fetcher=competitor_fetcher,
                    on_event=_emit,
                )
        elif auto_comp_enabled:
            try:
                _emit(f"Discovering & verifying {app_cfg.competitor_target_count} real competitors for {schema.domain}...")
                active_comp_fetcher = competitor_fetcher or OrchestratorListingFetcher(
                    OrchestratorClient(OrchestratorConfig()),
                    run_id=f"{run_ctx.run_id}-comp",
                )
                competitor_benchmark = run_automated_competitor_filter_check(
                    run_ctx=run_ctx,
                    schema=schema,
                    input_url=input_url,
                    llm_client=llm_client,
                    fetcher=active_comp_fetcher,
                    target_count=app_cfg.competitor_target_count,
                    max_candidates=app_cfg.competitor_max_candidates,
                    on_event=_emit,
                )
                if competitor_benchmark is not None:
                    _emit(
                        f"Competitor benchmark ready: {competitor_benchmark.checked_count} of "
                        f"{competitor_benchmark.competitor_count} verified working"
                    )
            except Exception as comp_exc:
                _emit(f"Competitor filter check skipped safely: {comp_exc}")
        elif llm_fallback_enabled:
            try:
                competitor_benchmark = run_llm_only_competitor_filter_check(
                    run_ctx=run_ctx,
                    schema=schema,
                    input_url=input_url,
                    llm_client=llm_client,
                    target_count=app_cfg.competitor_target_count,
                    on_event=_emit,
                )
                if competitor_benchmark is not None:
                    _emit(
                        f"Competitor benchmark ready: {competitor_benchmark.checked_count} of "
                        f"{competitor_benchmark.competitor_count} checked"
                    )
            except Exception as comp_exc:
                _emit(f"Competitor benchmark skipped safely: {comp_exc}")

        brain_model = cfg.effective_brain_model
        bulk_model = cfg.effective_phase2_model
        model_label = f"{brain_model} + {bulk_model}" if brain_model != bulk_model else bulk_model
        meta = DashboardMeta(
            run_id=run_ctx.run_id,
            retailer_name=schema.retailer_name,
            domain=schema.domain,
            category_name=schema.category_name,
            input_url=input_url,
            retailer_logo_url=retailer_logo_url,
            captured_date=captured_date,
            sample_size=len(audited_products),
            total_catalog_products=total_catalog,
            currency_code=schema.currency_code,
            currency_symbol=schema.currency_symbol,
            detected_language=schema.detected_language,
            detected_language_name=schema.detected_language_name,
            search_mode=actual_search_mode,  # type: ignore[arg-type]
            model_used=model_label,
            generated_at=datetime.now(timezone.utc).isoformat(),
        )

        dataset = DashboardDataset(
            meta=meta,
            schema=schema,
            products=audited_products,
            queries=queries,
            key_findings=key_findings,
            listing_issues=listing_issues,
            brand_approval_queue=approval_queue,
            summary_metrics=summary_metrics,
            competitor_benchmark=competitor_benchmark,
        )

        # Auto pre-translate non-English dashboards to English (cached for instant UI & offline HTML toggle)
        en_dataset: DashboardDataset | None = None
        lang_code, lang_name = detect_dataset_language(dataset.model_dump(by_alias=True))
        if lang_code != "en":
            if not dataset.meta.detected_language:
                dataset.meta.detected_language = lang_code
                dataset.meta.detected_language_name = lang_name
            if effective_search_mode != "simulated" and cfg.configured:
                try:
                    _emit(f"Pre-translating {lang_name} dashboard to English via {bulk_model}...")
                    en_dataset = translate_dashboard_dataset_to_english(
                        dataset, llm_client, on_event=_emit
                    )
                    dataset.meta.has_english_translation = True
                    run_ctx.dashboard_data_en_path.write_text(
                        en_dataset.model_dump_json(indent=2, by_alias=True),
                        encoding="utf-8",
                    )
                except Exception as trans_exc:
                    _emit(f"English pre-translation skipped safely: {trans_exc}")

        # Step 5: Persist dashboard_data.json, standalone White & Orange HTML, CSV, and 4 Workbooks
        run_ctx.dashboard_data_path.write_text(
            dataset.model_dump_json(indent=2, by_alias=True),
            encoding="utf-8",
        )
        render_dashboard_html(dataset, run_ctx.dashboard_html_path, en_dataset=en_dataset)
        if effective_generate_workbooks:
            _emit("Exporting 4 formula-driven Excel workbooks + brand approval CSV...")
            export_phase2_workbooks(run_ctx, dataset)
        else:
            export_brand_approval_csv(dataset, run_ctx.brand_approval_csv_path)

        _emit(
            f"Phase 2 complete: Decision coverage {summary_metrics['kpi1']['today_pct']}% -> "
            f"{summary_metrics['kpi1']['after_pct']}% | Pilot search lift "
            f"{summary_metrics['pilot_lift']['found_today']} -> {summary_metrics['pilot_lift']['found_after']} of "
            f"{summary_metrics['pilot_lift']['total_pairs']}"
        )
        run_succeeded = True
        return dataset
    finally:
        try:
            tracker.write_reports(
                run_status="completed" if run_succeeded else "failed",
                sample_size=len(raw_products),
            )
        except Exception:
            pass
