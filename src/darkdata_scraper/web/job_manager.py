"""Background scrape job manager powering the local Web UI."""

from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from darkdata_scraper.config import (
    PACKAGE_ROOT,
    LLMConfig,
    OrchestratorConfig,
    RunContext,
    load_site_profile,
)
from darkdata_scraper.discovery.link_extractor import discover_pdp_links
from darkdata_scraper.discovery.page_fetcher import (
    ListingPageFetcher,
    MockFixtureFetcher,
    OrchestratorListingFetcher,
)
from darkdata_scraper.extraction.content_extractor import extract_run_contents
from darkdata_scraper.extraction.rule_synthesizer import (
    SynthesisResult,
    synthesize_site_rules_for_run,
)
from darkdata_scraper.models import ExtractionQAReport, FetchManifestRecord, RunSummary
from darkdata_scraper.orchestrator.batch_runner import load_urls_from_txt, run_batch_fetch
from darkdata_scraper.orchestrator.client import OrchestratorClient
from darkdata_scraper.orchestrator.mock_client import MockOrchestratorClient

RULES_DIR = PACKAGE_ROOT / "configs" / "rules"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class JobLogEntry(BaseModel):
    ts: str
    stage: str
    level: Literal["info", "warn", "error"] = "info"
    message: str


class ScrapeJobState(BaseModel):
    job_id: str
    run_id: str
    kind: Literal["scrape", "analyze"] = "scrape"
    url: str = ""
    mode: str = "live"
    rules: str = "apparel_outerwear.yaml"
    concurrency: int = 2
    limit: int | None = None
    expected_text: str | None = None
    core_product_types: list[str] = Field(default_factory=list)
    status: Literal["queued", "running", "completed", "failed"] = "queued"
    current_stage: str = "discover"
    stages: dict[str, dict[str, Any]] = Field(
        default_factory=lambda: {
            "discover": {"status": "pending", "summary": None},
            "fetch": {"status": "pending", "summary": None},
            "extract": {"status": "pending", "summary": None},
        }
    )
    fetch_done: int = 0
    fetch_total: int = 0
    logs: list[JobLogEntry] = Field(default_factory=list)
    error: str | None = None
    created_at: str = Field(default_factory=_utc_now)
    updated_at: str = Field(default_factory=_utc_now)


def resolve_rules_path(rules_name: str | None) -> Path | None:
    """Safely resolve a rule pack filename under configs/rules/."""
    if not rules_name:
        return None
    clean_name = Path(rules_name).name
    if clean_name != rules_name or not clean_name.endswith(".yaml"):
        raise ValueError(f"Invalid rule pack name: {rules_name}")
    target = (RULES_DIR / clean_name).resolve()
    if target.parent != RULES_DIR.resolve() or not target.exists():
        raise FileNotFoundError(f"Rule pack not found: {clean_name}")
    return target


class JobManager:
    """Thread-safe manager executing Phase 1 pipeline jobs in background threads."""

    def __init__(self, runs_root: Path, fixtures_dir: Path | None = None) -> None:
        self.runs_root = runs_root
        self.fixtures_dir = fixtures_dir
        self._lock = threading.Lock()
        self._jobs: dict[str, ScrapeJobState] = {}

    def get_job(self, job_id: str) -> ScrapeJobState | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.model_copy(deep=True) if job else None

    def _append_log(
        self,
        job_id: str,
        stage: str,
        message: str,
        level: Literal["info", "warn", "error"] = "info",
    ) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.logs.append(JobLogEntry(ts=_utc_now(), stage=stage, level=level, message=message))
            job.updated_at = _utc_now()

    def _update_job(self, job_id: str, **kwargs: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            for k, v in kwargs.items():
                setattr(job, k, v)
            job.updated_at = _utc_now()

    def _set_stage(self, job_id: str, stage: str, status: str, summary: Any = None) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.stages[stage] = {"status": status, "summary": summary}
            job.updated_at = _utc_now()

    def start_job(
        self,
        *,
        url: str,
        mode: Literal["live", "mock"] = "live",
        rules: str = "apparel_outerwear.yaml",
        run_id: str | None = None,
        concurrency: int = 2,
        limit: int | None = None,
        expected_text: str | None = None,
        core_product_types: list[str] | None = None,
    ) -> ScrapeJobState:
        rules_path = resolve_rules_path(rules)
        run_ctx = RunContext(run_id=run_id, runs_root=self.runs_root)
        job_id = uuid.uuid4().hex[:12]

        job = ScrapeJobState(
            job_id=job_id,
            run_id=run_ctx.run_id,
            url=url,
            mode=mode,
            rules=rules_path.name if rules_path else "default_pdp_rules.yaml",
            concurrency=max(1, min(8, concurrency)),
            limit=limit,
            expected_text=expected_text,
            core_product_types=[t.strip() for t in (core_product_types or []) if t and t.strip()],
        )
        with self._lock:
            self._jobs[job_id] = job
            snapshot = job.model_copy(deep=True)

        worker = threading.Thread(
            target=self._run_worker,
            args=(job_id, run_ctx, rules_path),
            daemon=True,
        )
        worker.start()
        return snapshot

    def _run_worker(self, job_id: str, run_ctx: RunContext, rules_path: Path | None) -> None:
        job = self.get_job(job_id)
        if job is None:
            return

        self._update_job(job_id, status="running", current_stage="discover")
        self._set_stage(job_id, "discover", "running")
        self._append_log(job_id, "discover", f"Initialized run workspace: {run_ctx.run_id}")

        try:
            profile = load_site_profile()
            orch_cfg = OrchestratorConfig(concurrency=job.concurrency)

            if job.mode == "mock":
                if self.fixtures_dir is None:
                    raise RuntimeError("Mock mode requires --fixtures-dir when launching server")
                listing_fetcher: ListingPageFetcher = MockFixtureFetcher(self.fixtures_dir)
                fetch_client = MockOrchestratorClient(self.fixtures_dir)
            else:
                listing_fetcher = OrchestratorListingFetcher(
                    OrchestratorClient(orch_cfg), run_id=run_ctx.run_id
                )
                fetch_client = OrchestratorClient(orch_cfg)

            # Stage 1: Full sorted list -> dedup by ID -> 25 eligible stratified PDPs
            discovery_res = discover_pdp_links(
                job.url,
                run_ctx,
                listing_fetcher,
                profile,
                expected_text=job.expected_text,
                core_product_types=job.core_product_types or None,
                pdp_verifier_client=fetch_client,
                on_event=lambda msg: self._append_log(job_id, "discover", msg),
            )
            if discovery_res.sampled_count == 0:
                raise RuntimeError(
                    f"No organic PDP links were discovered on {discovery_res.sort_resolution.resolved_url} "
                    f"({discovery_res.rejected_count} non-product links rejected). "
                    "Try a category/product-grid URL or provide an Expected Text hint in Advanced Options."
                )
            self._set_stage(
                job_id,
                "discover",
                "done",
                {
                    "sampled_count": discovery_res.sampled_count,
                    "total_products_detected": discovery_res.total_products_detected,
                    "cutoff_c": discovery_res.cutoff_c,
                    "duplicates_removed": discovery_res.duplicates_removed,
                    "skips_count": discovery_res.skips_count,
                    "traversal_mode": discovery_res.traversal_mode,
                    "sort_source": discovery_res.sort_resolution.sort_source,
                    "filter_facets_count": discovery_res.filter_facets_count,
                },
            )

            # Stage 2: Fetch remaining PDP HTMLs via Orchestrator (reuses Stage 1 Check-5e cached HTMLs)
            pdp_urls = load_urls_from_txt(run_ctx.pdp_urls_path)
            target_total = min(len(pdp_urls), job.limit) if job.limit else len(pdp_urls)
            self._update_job(job_id, current_stage="fetch", fetch_done=0, fetch_total=target_total)
            self._set_stage(job_id, "fetch", "running")
            self._append_log(
                job_id,
                "fetch",
                f"Starting Orchestrator batch fetch for {target_total} PDP URLs (mode={job.mode}, concurrency={job.concurrency})",
            )

            def _on_fetch_progress(done: int, total: int, rec: FetchManifestRecord) -> None:
                self._update_job(job_id, fetch_done=done, fetch_total=total)
                status_lbl = "OK" if rec.ok else f"FAIL ({rec.agent_result})"
                self._append_log(
                    job_id,
                    "fetch",
                    f"[{done}/{total}] {status_lbl} via {rec.strategy or '-'} ({rec.attempts} attempts) {rec.url}",
                    level="info" if rec.ok else "warn",
                )

            fetch_summary = run_batch_fetch(
                pdp_urls,
                run_ctx,
                fetch_client,
                orch_cfg,
                resume=run_ctx.fetch_manifest_path.exists(),
                limit=job.limit,
                on_progress=_on_fetch_progress,
            )
            self._update_job(
                job_id,
                fetch_done=min(target_total, fetch_summary.skipped_resume + fetch_summary.succeeded),
                fetch_total=target_total,
            )
            if fetch_summary.skipped_resume:
                self._append_log(
                    job_id,
                    "fetch",
                    f"Reused {fetch_summary.skipped_resume} verified PDP HTMLs already cached during Stage 1 Check 5e.",
                )
            self._set_stage(job_id, "fetch", "done", fetch_summary.model_dump())

            # Stage 3: Offline Content Extraction (+ Layer 2 LLM Rule Synthesis if needed)
            self._update_job(job_id, current_stage="extract")
            self._set_stage(job_id, "extract", "running")
            llm_cfg = LLMConfig()
            qa_report = extract_run_contents(
                run_ctx,
                rules_path=rules_path,
                on_event=lambda msg: self._append_log(job_id, "extract", msg),
                auto_synthesize=llm_cfg.auto_synthesize,
                llm_config=llm_cfg,
            )
            self._set_stage(job_id, "extract", "done", qa_report.model_dump())

            summary = RunSummary(
                run_id=run_ctx.run_id,
                input_url=job.url,
                resolved_sorted_url=discovery_res.sort_resolution.resolved_url,
                sort_source=discovery_res.sort_resolution.sort_source,
                mode=job.mode,
                orchestrator_dashboard_url=f"{orch_cfg.base_url}/",
                discovery=discovery_res,
                fetch=fetch_summary,
                extraction_qa=qa_report,
            )
            run_ctx.run_summary_path.write_text(summary.model_dump_json(indent=2), encoding="utf-8")

            self._append_log(
                job_id,
                "extract",
                f"Pipeline complete: {qa_report.total_pages} products extracted with {qa_report.pages_with_missing_required} missing required.",
            )
            self._update_job(job_id, status="completed", current_stage="done")

        except Exception as exc:
            err_msg = str(exc)
            cur = (self.get_job(job_id) or job).current_stage
            if cur in {"discover", "fetch", "extract"}:
                self._set_stage(job_id, cur, "failed", {"error": err_msg})
            self._append_log(job_id, cur, f"Job failed: {err_msg}", level="error")
            self._update_job(job_id, status="failed", error=err_msg)

    def rerun_extract(self, run_id: str, rules_name: str | None = None) -> ExtractionQAReport:
        """Re-run Stage 3 offline extraction on an existing run directory."""
        run_ctx = RunContext(run_id=run_id, runs_root=self.runs_root)
        if not run_ctx.run_dir.exists():
            raise FileNotFoundError(f"Run not found: {run_id}")
        rules_path = resolve_rules_path(rules_name)
        return extract_run_contents(run_ctx, rules_path=rules_path, auto_synthesize=False)

    def synthesize_rules(
        self,
        run_id: str,
        rules_name: str | None = None,
        *,
        force: bool = True,
    ) -> tuple[SynthesisResult, ExtractionQAReport | None]:
        """Synthesize per-domain rules via LLM from cached HTML and re-extract."""
        run_ctx = RunContext(run_id=run_id, runs_root=self.runs_root)
        if not run_ctx.run_dir.exists():
            raise FileNotFoundError(f"Run not found: {run_id}")
        rules_path = resolve_rules_path(rules_name)
        syn = synthesize_site_rules_for_run(
            run_ctx,
            base_rules_path=rules_path,
            force=force,
        )
        qa: ExtractionQAReport | None = None
        if syn.status == "synthesized":
            qa = extract_run_contents(run_ctx, rules_path=rules_path, auto_synthesize=False)
        elif run_ctx.extraction_qa_path.exists():
            qa = ExtractionQAReport.model_validate_json(
                run_ctx.extraction_qa_path.read_text(encoding="utf-8")
            )
        return syn, qa

    def start_phase2_job(
        self,
        *,
        run_id: str,
        search_mode: Literal["simulated", "live"] = "simulated",
        generate_workbooks: bool = True,
    ) -> ScrapeJobState:
        """Launch Phase 2 Dark Data analysis in a background thread for an existing run."""
        run_ctx = RunContext(run_id=run_id, runs_root=self.runs_root)
        if not run_ctx.run_dir.exists() or not run_ctx.extracted_jsonl_path.exists():
            raise FileNotFoundError(
                f"Run '{run_id}' has no extracted products yet. Run Stage 1-3 first."
            )

        job_id = uuid.uuid4().hex[:12]
        job = ScrapeJobState(
            job_id=job_id,
            run_id=run_ctx.run_id,
            kind="analyze",
            url=str(run_ctx.run_dir),
            mode=search_mode,
            rules="",
            current_stage="analyze",
            stages={
                "analyze": {"status": "pending", "summary": None},
            },
        )
        with self._lock:
            self._jobs[job_id] = job
            snapshot = job.model_copy(deep=True)

        worker = threading.Thread(
            target=self._run_phase2_worker,
            args=(job_id, run_ctx, search_mode, generate_workbooks),
            daemon=True,
        )
        worker.start()
        return snapshot

    def _run_phase2_worker(
        self,
        job_id: str,
        run_ctx: RunContext,
        search_mode: str,
        generate_workbooks: bool,
    ) -> None:
        from darkdata_scraper.phase2.pipeline import run_phase2_analysis

        self._update_job(job_id, status="running", current_stage="analyze")
        self._set_stage(job_id, "analyze", "running")
        self._append_log(job_id, "phase2", f"Starting Phase 2 analysis for {run_ctx.run_id} (search_mode={search_mode})")
        try:
            dataset = run_phase2_analysis(
                run_ctx,
                search_mode=search_mode,
                generate_workbooks=generate_workbooks,
                on_event=lambda msg: self._append_log(job_id, "phase2", msg),
            )
            self._set_stage(
                job_id,
                "analyze",
                "done",
                {
                    "retailer": dataset.meta.retailer_name,
                    "category": dataset.meta.category_name,
                    "kpi1": dataset.summary_metrics.get("kpi1"),
                    "pilot_lift": dataset.summary_metrics.get("pilot_lift"),
                },
            )
            self._update_job(job_id, status="completed", current_stage="done")
        except Exception as exc:
            err_msg = str(exc)
            self._set_stage(job_id, "analyze", "failed", {"error": err_msg})
            self._append_log(job_id, "phase2", f"Phase 2 failed: {err_msg}", level="error")
            self._update_job(job_id, status="failed", error=err_msg)
