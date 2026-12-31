"""Background scrape job manager powering the local Web UI."""

from __future__ import annotations

import json
import sys
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from darkdata_scraper.web.auth_store import AuthStore

from urllib.parse import urlparse

from pydantic import BaseModel, Field

from darkdata_scraper.config import (
    PACKAGE_ROOT,
    AppPipelineConfig,
    LLMConfig,
    OrchestratorConfig,
    RunContext,
    load_app_config,
    load_site_profile,
)
from darkdata_scraper.cost_tracker import RunCostTracker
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
from darkdata_scraper.models import CategoryScope, ExtractionQAReport, FetchManifestRecord, RunSummary
from darkdata_scraper.orchestrator.batch_runner import load_urls_from_txt, run_batch_fetch
from darkdata_scraper.orchestrator.client import OrchestratorClient
from darkdata_scraper.orchestrator.fallback import (
    register_fallback_logger,
    write_fallback_summary,
)
from darkdata_scraper.orchestrator.mock_client import MockOrchestratorClient

RULES_DIR = PACKAGE_ROOT / "configs" / "rules"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class JobLogEntry(BaseModel):
    ts: str
    stage: str
    level: Literal["info", "warn", "error"] = "info"
    message: str


class AgentNodeState(BaseModel):
    id: str
    title: str
    subtitle: str
    status: Literal["pending", "running", "completed", "failed"] = "pending"
    progress_pct: int = 0
    metric_label: str = ""
    detail_text: str = ""


class QuotaExceededError(ValueError):
    """Raised when a standard user exceeds their configured analysis limit."""


class JobCancelledError(RuntimeError):
    """Raised when a running job is cooperatively stopped by an admin."""


class ScrapeJobState(BaseModel):
    job_id: str
    run_id: str
    owner_user_id: str | None = None
    kind: Literal["scrape", "analyze", "full"] = "scrape"
    url: str = ""
    mode: str = "live"
    rules: str = "default_pdp_rules.yaml"
    concurrency: int = 2
    limit: int | None = None
    expected_text: str | None = None
    core_product_types: list[str] = Field(default_factory=list)
    category_scope: CategoryScope | None = None
    status: Literal["queued", "running", "completed", "failed", "cancelled"] = "queued"
    current_stage: str = "discover"
    active_agent: str = "scout"
    overall_progress_pct: int = 0
    retailer_preview: dict[str, Any] = Field(default_factory=dict)
    agents: list[AgentNodeState] = Field(default_factory=list)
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
    team_followup: bool = False
    error: str | None = None
    created_at: str = Field(default_factory=_utc_now)
    updated_at: str = Field(default_factory=_utc_now)


def _default_full_agents() -> list[AgentNodeState]:
    return [
        AgentNodeState(
            id="scout",
            title="Catalog Scout",
            subtitle="Scanning category catalog & ranking structure",
            detail_text="Waiting to map category listings",
        ),
        AgentNodeState(
            id="collector",
            title="Product Collector",
            subtitle="Gathering representative product pages",
            detail_text="Waiting for curated product sample",
        ),
        AgentNodeState(
            id="architect",
            title="Attribute Architect",
            subtitle="Learning category schema & page specs",
            detail_text="Waiting for product pages",
        ),
        AgentNodeState(
            id="auditor",
            title="Dark Data Auditor",
            subtitle="Auditing traps, gaps & contradictions",
            detail_text="Waiting for extracted catalog",
        ),
        AgentNodeState(
            id="searcher",
            title="Search Discovery Agent",
            subtitle="Benchmarking real shopper search queries",
            detail_text="Waiting for attribute audit",
        ),
        AgentNodeState(
            id="composer",
            title="Insight Composer",
            subtitle="Assembling your executive intelligence",
            detail_text="Waiting for search findings",
        ),
    ]


def _guess_retailer_from_url(url: str) -> tuple[str, str]:
    host = (urlparse(url).netloc or "").split(":")[0].lower()
    clean_host = host[4:] if host.startswith("www.") else host
    root = clean_host.split(".")[0] if clean_host else "store"
    pretty = root.upper() if len(root) <= 4 else root.capitalize()
    return clean_host or "unknown-site", pretty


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

    def __init__(
        self,
        runs_root: Path,
        fixtures_dir: Path | None = None,
        auth_store: "AuthStore | None" = None,
    ) -> None:
        self.runs_root = runs_root
        self.fixtures_dir = fixtures_dir
        self.auth_store = auth_store
        self._lock = threading.Lock()
        self._io_lock = threading.Lock()
        self._jobs: dict[str, ScrapeJobState] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._run_to_job: dict[str, str] = {}
        self._purged_runs: set[str] = set()

    def get_job(self, job_id: str) -> ScrapeJobState | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.model_copy(deep=True) if job else None

    def _register_job_locked(self, job: ScrapeJobState) -> ScrapeJobState:
        self._purged_runs.discard(job.run_id)
        self._jobs[job.job_id] = job
        self._cancel_events[job.job_id] = threading.Event()
        self._run_to_job[job.run_id] = job.job_id
        return job.model_copy(deep=True)

    def _is_purged(self, run_id: str) -> bool:
        with self._lock:
            return run_id in self._purged_runs

    def _is_cancelled(self, job_id: str) -> bool:
        ev = self._cancel_events.get(job_id)
        return ev is not None and ev.is_set()

    def _check_cancelled(self, job_id: str) -> None:
        if self._is_cancelled(job_id):
            raise JobCancelledError("Run stopped by admin.")

    def cancel_run(self, run_id: str) -> dict[str, Any]:
        """Cooperatively stop an active or orphaned run without restarting the server."""
        with self._lock:
            job_id = self._run_to_job.get(run_id)
            job = self._jobs.get(job_id) if job_id else None
            if job is not None and job.status in {"queued", "running"}:
                ev = self._cancel_events.get(job.job_id)
                if ev is not None:
                    ev.set()
                cur_stage = job.current_stage
                active_agent = job.active_agent
                is_active = True
                existing_status = job.status
            elif job is not None:
                is_active = False
                existing_status = job.status
                cur_stage = job.current_stage
                active_agent = job.active_agent
            else:
                is_active = False
                existing_status = ""
                cur_stage = ""
                active_agent = ""

        if job_id is not None and is_active:
            self._append_log(job_id, cur_stage or "discover", "Run stopped by admin.", level="warn")
            if cur_stage in {"discover", "fetch", "extract", "analyze"}:
                self._set_stage(job_id, cur_stage, "failed", {"cancelled": True})
            if active_agent:
                self._update_agent(job_id, active_agent, status="failed", detail_text="Stopped by admin")
            self._update_job(job_id, status="cancelled", team_followup=False, error=None)
            if self.auth_store is not None:
                self.auth_store.update_run_record(run_id, status="cancelled")
            return {"ok": True, "run_id": run_id, "status": "cancelled", "was_active": True}

        if job_id is not None and existing_status:
            if existing_status == "cancelled" and self.auth_store is not None:
                self.auth_store.update_run_record(run_id, status="cancelled")
            return {"ok": True, "run_id": run_id, "status": existing_status, "was_active": False}

        if self.auth_store is not None:
            rec = self.auth_store.get_run_record(run_id)
            if rec is not None:
                if rec.get("status") in {"queued", "running"}:
                    self.auth_store.update_run_record(run_id, status="cancelled")
                    return {"ok": True, "run_id": run_id, "status": "cancelled", "was_active": False}
                return {"ok": True, "run_id": run_id, "status": str(rec.get("status") or ""), "was_active": False}

        raise KeyError(f"Run not found: {run_id}")

    def purge_run(self, run_id: str) -> bool:
        """Stop any in-memory job for run_id and evict it from JobManager."""
        with self._lock:
            self._purged_runs.add(run_id)
            job_id = self._run_to_job.get(run_id)
            job = self._jobs.get(job_id) if job_id else None
            is_active = job is not None and job.status in {"queued", "running"}

        if is_active:
            try:
                self.cancel_run(run_id)
            except KeyError:
                pass

        with self._lock:
            evicted_jid = self._run_to_job.pop(run_id, None)
            if evicted_jid:
                ev = self._cancel_events.get(evicted_jid)
                if ev is not None:
                    ev.set()
                self._jobs.pop(evicted_jid, None)
            return evicted_jid is not None

    def _write_backend_only_log(
        self,
        run_id: str,
        stage: str,
        message: str,
        level: Literal["info", "warn", "error"] = "info",
        now_dt: datetime | None = None,
    ) -> None:
        dt = now_dt or datetime.now(timezone.utc)
        stamp = dt.strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{stamp} UTC] [{run_id}] [{stage}] [{level.upper()}] {message}"
        with self._io_lock:
            try:
                sys.stdout.write(line + "\n")
                sys.stdout.flush()
            except UnicodeEncodeError:
                safe_line = line.encode("ascii", "replace").decode("ascii")
                sys.stdout.write(safe_line + "\n")
                sys.stdout.flush()
            except Exception:
                pass

            if self._is_purged(run_id):
                return
            try:
                log_path = RunContext(run_id=run_id, runs_root=self.runs_root).backend_log_path
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except Exception:
                pass

    def _record_manual_followup(
        self,
        job: ScrapeJobState,
        run_ctx: RunContext,
        *,
        stage: str,
        agent_id: str,
        internal_reason: str,
    ) -> None:
        payload = {
            "timestamp": _utc_now(),
            "run_id": run_ctx.run_id,
            "job_id": job.job_id,
            "input_url": job.url,
            "domain": str(job.retailer_preview.get("domain") or ""),
            "retailer_name": str(job.retailer_preview.get("retailer_name") or ""),
            "stopped_at_stage": stage,
            "stopped_at_agent": agent_id,
            "overall_progress_pct": job.overall_progress_pct,
            "internal_reason": internal_reason,
            "status": "pending_team_followup",
        }
        line = json.dumps(payload, ensure_ascii=False)
        pretty = json.dumps(payload, indent=2, ensure_ascii=False)
        with self._io_lock:
            try:
                run_ctx.run_dir.mkdir(parents=True, exist_ok=True)
                run_ctx.followup_request_path.write_text(pretty, encoding="utf-8")
            except Exception:
                pass
            try:
                self.runs_root.mkdir(parents=True, exist_ok=True)
                queue_path = self.runs_root / "manual_followup_requests.jsonl"
                with queue_path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except Exception:
                pass

    def _append_log(
        self,
        job_id: str,
        stage: str,
        message: str,
        level: Literal["info", "warn", "error"] = "info",
    ) -> None:
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            run_id = job.run_id
            job.logs.append(JobLogEntry(ts=now_iso, stage=stage, level=level, message=message))
            job.updated_at = now_iso

        self._write_backend_only_log(run_id, stage, message, level=level, now_dt=now_dt)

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

    def _update_agent(
        self,
        job_id: str,
        agent_id: str,
        *,
        status: Literal["pending", "running", "completed", "failed"] | None = None,
        progress_pct: int | None = None,
        metric_label: str | None = None,
        detail_text: str | None = None,
        overall_progress_pct: int | None = None,
        active_agent: str | None = None,
    ) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            for agent in job.agents:
                if agent.id == agent_id:
                    if status is not None:
                        agent.status = status
                    if progress_pct is not None:
                        agent.progress_pct = progress_pct
                    if metric_label is not None:
                        agent.metric_label = metric_label
                    if detail_text is not None:
                        agent.detail_text = detail_text
                    break
            if overall_progress_pct is not None:
                job.overall_progress_pct = overall_progress_pct
            if active_agent is not None:
                job.active_agent = active_agent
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
        category_scope: CategoryScope | None = None,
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
            category_scope=category_scope if (category_scope and not category_scope.is_empty()) else None,
        )
        with self._lock:
            snapshot = self._register_job_locked(job)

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
        if self.auth_store is not None:
            self.auth_store.update_run_record(run_ctx.run_id, status="running")
        self._append_log(job_id, "discover", f"Initialized run workspace: {run_ctx.run_id}")
        register_fallback_logger(
            run_ctx.run_id,
            lambda msg, level="info": self._write_backend_only_log(
                run_ctx.run_id, "fallback", msg, level=level  # type: ignore[arg-type]
            ),
        )

        cost_tracker = RunCostTracker(run_ctx)
        final_status = "failed"
        sample_size_for_cost: int | None = None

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
            def _on_scrape_discover(msg: str) -> None:
                self._check_cancelled(job_id)
                self._append_log(job_id, "discover", msg)

            self._check_cancelled(job_id)
            discovery_res = discover_pdp_links(
                job.url,
                run_ctx,
                listing_fetcher,
                profile,
                expected_text=job.expected_text,
                core_product_types=job.core_product_types or None,
                pdp_verifier_client=fetch_client,
                on_event=_on_scrape_discover,
                category_scope=job.category_scope,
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
                self._check_cancelled(job_id)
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
            self._check_cancelled(job_id)
            self._update_job(job_id, current_stage="extract")
            self._set_stage(job_id, "extract", "running")
            llm_cfg = LLMConfig()
            qa_report = extract_run_contents(
                run_ctx,
                rules_path=rules_path,
                on_event=lambda msg: self._append_log(job_id, "extract", msg),
                auto_synthesize=llm_cfg.auto_synthesize,
                llm_config=llm_cfg,
                cost_tracker=cost_tracker,
            )
            sample_size_for_cost = qa_report.total_pages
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
            final_status = "completed"

        except JobCancelledError:
            final_status = "cancelled"
            if not self._is_purged(run_ctx.run_id):
                cur = (self.get_job(job_id) or job).current_stage
                if cur in {"discover", "fetch", "extract"}:
                    self._set_stage(job_id, cur, "failed", {"cancelled": True})
                self._append_log(job_id, cur, "Run stopped by admin.", level="warn")
                self._update_job(job_id, status="cancelled", team_followup=False, error=None)
                if self.auth_store is not None:
                    self.auth_store.update_run_record(run_ctx.run_id, status="cancelled")
        except Exception as exc:
            err_msg = str(exc)
            cur = (self.get_job(job_id) or job).current_stage
            if cur in {"discover", "fetch", "extract"}:
                self._set_stage(job_id, cur, "failed", {"error": err_msg})
            self._append_log(job_id, cur, f"Job failed: {err_msg}", level="error")
            self._update_job(job_id, status="failed", error=err_msg)
        finally:
            if not self._is_purged(run_ctx.run_id):
                try:
                    cost_tracker.write_reports(
                        run_status=final_status,
                        sample_size=sample_size_for_cost,
                    )
                except Exception:
                    pass
                try:
                    write_fallback_summary(run_ctx)
                except Exception:
                    pass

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
        cost_tracker = RunCostTracker(run_ctx)
        syn = synthesize_site_rules_for_run(
            run_ctx,
            base_rules_path=rules_path,
            force=force,
            cost_tracker=cost_tracker,
        )
        qa: ExtractionQAReport | None = None
        if syn.status == "synthesized":
            qa = extract_run_contents(run_ctx, rules_path=rules_path, auto_synthesize=False)
        elif run_ctx.extraction_qa_path.exists():
            qa = ExtractionQAReport.model_validate_json(
                run_ctx.extraction_qa_path.read_text(encoding="utf-8")
            )
        try:
            cost_tracker.write_reports(
                run_status="completed" if syn.status != "error" else "failed",
                sample_size=qa.total_pages if qa else None,
            )
        except Exception:
            pass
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
            snapshot = self._register_job_locked(job)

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
        cost_tracker = RunCostTracker(run_ctx)
        app_cfg = load_app_config()
        try:
            competitor_enabled = bool(app_cfg.enable_competitor_check) and (search_mode != "simulated")
            comp_fetcher = (
                OrchestratorListingFetcher(
                    OrchestratorClient(OrchestratorConfig()),
                    run_id=f"{run_ctx.run_id}-comp",
                )
                if competitor_enabled
                else None
            )
            def _on_p2_log(msg: str) -> None:
                self._check_cancelled(job_id)
                self._append_log(job_id, "phase2", msg)

            self._check_cancelled(job_id)
            dataset = run_phase2_analysis(
                run_ctx,
                search_mode=search_mode,
                generate_workbooks=generate_workbooks,
                cost_tracker=cost_tracker,
                competitor_fetcher=comp_fetcher,
                enable_competitor_check=competitor_enabled,
                competitor_fallback_mode="off" if search_mode == "simulated" else app_cfg.competitor_fallback_mode,
                on_event=_on_p2_log,
            )
            self._append_log(
                job_id,
                "phase2",
                f"Phase 2 analysis complete for {dataset.meta.retailer_name} ({dataset.meta.category_name}) — dashboard ready",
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
        except JobCancelledError:
            self._set_stage(job_id, "analyze", "failed", {"cancelled": True})
            self._append_log(job_id, "phase2", "Run stopped by admin.", level="warn")
            self._update_job(job_id, status="cancelled", team_followup=False, error=None)
        except Exception as exc:
            err_msg = str(exc)
            self._set_stage(job_id, "analyze", "failed", {"error": err_msg})
            self._append_log(job_id, "phase2", f"Phase 2 failed: {err_msg}", level="error")
            self._update_job(job_id, status="failed", error=err_msg)

    def start_full_pipeline_job(
        self,
        *,
        url: str,
        run_id: str | None = None,
        mode_override: str | None = None,
        owner_user_id: str | None = None,
    ) -> ScrapeJobState:
        """Launch unified Phase 1 -> Phase 2 customer workflow using configs/app_config.yaml."""
        app_cfg = load_app_config()
        effective_mode = mode_override or app_cfg.fetch_mode
        if effective_mode not in {"live", "mock"}:
            effective_mode = "live"

        rules_path = resolve_rules_path(app_cfg.base_rules_pack)
        run_ctx = RunContext(run_id=run_id, runs_root=self.runs_root)
        job_id = uuid.uuid4().hex[:12]
        domain, pretty_name = _guess_retailer_from_url(url)

        if self.auth_store is not None and owner_user_id:
            allowed, reason = self.auth_store.reserve_run_slot(
                owner_user_id=owner_user_id,
                run_id=run_ctx.run_id,
                job_id=job_id,
                input_url=url,
                domain=domain,
                retailer_name=pretty_name,
            )
            if not allowed:
                raise QuotaExceededError(
                    reason
                    or "You have reached your analysis limit. Please contact our admin team for additional access."
                )

        job = ScrapeJobState(
            job_id=job_id,
            run_id=run_ctx.run_id,
            owner_user_id=owner_user_id,
            kind="full",
            url=url,
            mode=effective_mode,
            rules=rules_path.name if rules_path else "default_pdp_rules.yaml",
            concurrency=max(1, min(8, app_cfg.concurrency)),
            limit=app_cfg.pdp_count,
            core_product_types=list(app_cfg.core_product_types),
            category_scope=(
                CategoryScope(
                    scope_note=app_cfg.category_scope_note,
                    include_types=list(app_cfg.core_product_types),
                    exclude_types=list(app_cfg.exclude_product_types),
                )
                if (app_cfg.category_scope_note or app_cfg.core_product_types or app_cfg.exclude_product_types)
                else None
            ),
            current_stage="discover",
            active_agent="scout",
            overall_progress_pct=2,
            retailer_preview={"domain": domain, "retailer_name": pretty_name, "logo_url": None},
            agents=_default_full_agents(),
            stages={
                "discover": {"status": "pending", "summary": None},
                "fetch": {"status": "pending", "summary": None},
                "extract": {"status": "pending", "summary": None},
                "analyze": {"status": "pending", "summary": None},
            },
        )
        with self._lock:
            snapshot = self._register_job_locked(job)

        worker = threading.Thread(
            target=self._run_full_worker,
            args=(job_id, run_ctx, rules_path, app_cfg),
            daemon=True,
        )
        worker.start()
        return snapshot

    def _run_full_worker(
        self,
        job_id: str,
        run_ctx: RunContext,
        rules_path: Path | None,
        app_cfg: AppPipelineConfig,
    ) -> None:
        from darkdata_scraper.phase2.logo_extractor import ensure_retailer_logo_url
        from darkdata_scraper.phase2.pipeline import run_phase2_analysis

        job = self.get_job(job_id)
        if job is None:
            return

        self._update_job(job_id, status="running", current_stage="discover")
        self._set_stage(job_id, "discover", "running")
        if self.auth_store is not None:
            self.auth_store.update_run_record(run_ctx.run_id, status="running")
        self._append_log(
            job_id,
            "discover",
            f"Initialized full pipeline run: {run_ctx.run_id} (mode={job.mode}, target_pdps={app_cfg.pdp_count}, url={job.url})",
        )
        register_fallback_logger(
            run_ctx.run_id,
            lambda msg, level="info": self._write_backend_only_log(
                run_ctx.run_id, "fallback", msg, level=level  # type: ignore[arg-type]
            ),
        )
        self._update_agent(
            job_id,
            "scout",
            status="running",
            progress_pct=15,
            detail_text="Inspecting category structure and bestseller sort order",
            overall_progress_pct=5,
            active_agent="scout",
        )

        cost_tracker = RunCostTracker(run_ctx)
        final_status = "failed"
        sample_size_for_cost: int | None = None

        try:
            profile = load_site_profile()
            profile.discovery.sample_size = app_cfg.pdp_count
            profile.discovery.max_pages = app_cfg.max_pages
            profile.discovery.listing_crawl_concurrency = max(1, min(8, app_cfg.listing_crawl_concurrency))
            orch_cfg = OrchestratorConfig(concurrency=job.concurrency)

            if job.mode == "mock":
                if self.fixtures_dir is None:
                    raise RuntimeError("Mock mode requires fixtures directory when running in mock mode")
                listing_fetcher: ListingPageFetcher = MockFixtureFetcher(self.fixtures_dir)
                fetch_client = MockOrchestratorClient(self.fixtures_dir)
            else:
                listing_fetcher = OrchestratorListingFetcher(
                    OrchestratorClient(orch_cfg), run_id=run_ctx.run_id
                )
                fetch_client = OrchestratorClient(orch_cfg)

            def _on_discover_event(msg: str) -> None:
                self._check_cancelled(job_id)
                self._append_log(job_id, "discover", msg)
                low = msg.lower()
                if "page " in low or "crawl" in low:
                    self._update_agent(
                        job_id,
                        "scout",
                        progress_pct=55,
                        detail_text="Mapping category listings across pages",
                        overall_progress_pct=12,
                    )
                elif "eligibility" in low or "sample" in low or "target" in low:
                    self._update_agent(
                        job_id,
                        "scout",
                        progress_pct=85,
                        detail_text=f"Curating {app_cfg.pdp_count} stratified representative products",
                        overall_progress_pct=17,
                    )

            self._check_cancelled(job_id)
            discovery_res = discover_pdp_links(
                job.url,
                run_ctx,
                listing_fetcher,
                profile,
                expected_text=job.expected_text,
                core_product_types=job.core_product_types or None,
                pdp_verifier_client=fetch_client,
                on_event=_on_discover_event,
                llm_config=LLMConfig() if job.mode != "mock" else None,
                cost_tracker=cost_tracker if job.mode != "mock" else None,
                enable_auto_category_relevance=app_cfg.enable_auto_category_relevance if job.mode != "mock" else False,
                category_scope=job.category_scope,
            )
            if discovery_res.sampled_count == 0:
                raise RuntimeError(
                    "We couldn't detect individual product listings on that URL. "
                    "Please enter a category or product-grid page URL."
                )

            self._set_stage(
                job_id,
                "discover",
                "done",
                {
                    "sampled_count": discovery_res.sampled_count,
                    "total_products_detected": discovery_res.total_products_detected,
                    "sort_source": discovery_res.sort_resolution.sort_source,
                    "filter_facets_count": discovery_res.filter_facets_count,
                },
            )
            self._update_agent(
                job_id,
                "scout",
                status="completed",
                progress_pct=100,
                metric_label=f"{discovery_res.total_products_detected:,} items found",
                detail_text=f"Selected {discovery_res.sampled_count} representative products",
                overall_progress_pct=20,
            )

            # Update catalog count in preview
            cur_preview = dict((self.get_job(job_id) or job).retailer_preview)
            cur_preview["total_catalog_products"] = discovery_res.total_products_detected
            self._update_job(job_id, retailer_preview=cur_preview)

            # Agent 2: Product Collector
            self._check_cancelled(job_id)
            pdp_urls = load_urls_from_txt(run_ctx.pdp_urls_path)
            target_total = min(len(pdp_urls), app_cfg.pdp_count) if app_cfg.pdp_count else len(pdp_urls)
            self._append_log(
                job_id,
                "fetch",
                f"Starting batch HTML fetch for {target_total} sampled PDPs (mode={job.mode}, concurrency={job.concurrency})",
            )
            self._update_job(job_id, current_stage="fetch", fetch_done=0, fetch_total=target_total)
            self._set_stage(job_id, "fetch", "running")
            self._update_agent(
                job_id,
                "collector",
                status="running",
                progress_pct=5,
                metric_label=f"0 / {target_total} pages",
                detail_text=f"Retrieving full HTML for {target_total} product pages",
                overall_progress_pct=22,
                active_agent="collector",
            )

            def _on_fetch_progress(done: int, total: int, rec: FetchManifestRecord) -> None:
                self._check_cancelled(job_id)
                self._update_job(job_id, fetch_done=done, fetch_total=total)
                pct_done = int(round((done / max(1, total)) * 100))
                self._update_agent(
                    job_id,
                    "collector",
                    progress_pct=pct_done,
                    metric_label=f"{done} / {total} pages",
                    detail_text="Capturing complete product page structures",
                    overall_progress_pct=20 + int(30 * done / max(1, total)),
                )
                status_lbl = "OK" if rec.ok else f"FAIL ({rec.agent_result})"
                self._append_log(
                    job_id,
                    "fetch",
                    f"[{done}/{total}] {status_lbl} {rec.url}",
                    level="info" if rec.ok else "warn",
                )

            fetch_summary = run_batch_fetch(
                pdp_urls,
                run_ctx,
                fetch_client,
                orch_cfg,
                resume=run_ctx.fetch_manifest_path.exists(),
                limit=app_cfg.pdp_count,
                on_progress=_on_fetch_progress,
            )
            fetched_ok = min(target_total, fetch_summary.skipped_resume + fetch_summary.succeeded)
            self._update_job(job_id, fetch_done=fetched_ok, fetch_total=target_total)
            self._set_stage(job_id, "fetch", "done", fetch_summary.model_dump())

            logo_url = ensure_retailer_logo_url(
                run_ctx,
                input_url=job.url,
                allow_network=(job.mode != "mock"),
            )
            if logo_url:
                cur_preview = dict((self.get_job(job_id) or job).retailer_preview)
                cur_preview["logo_url"] = logo_url
                self._update_job(job_id, retailer_preview=cur_preview)

            self._update_agent(
                job_id,
                "collector",
                status="completed",
                progress_pct=100,
                metric_label=f"{fetched_ok} / {target_total} pages",
                detail_text="All sample product pages captured",
                overall_progress_pct=50,
            )

            # Agent 3: Attribute Architect (Per-run category-agnostic LLM rules + extraction)
            self._check_cancelled(job_id)
            self._append_log(
                job_id,
                "extract",
                f"Starting content extraction & per-run rule synthesis (always_synthesize={app_cfg.always_synthesize_rules})",
            )
            self._update_job(job_id, current_stage="extract")
            self._set_stage(job_id, "extract", "running")
            self._update_agent(
                job_id,
                "architect",
                status="running",
                progress_pct=25,
                detail_text="Analyzing category HTML & synthesizing custom extraction rules",
                overall_progress_pct=55,
                active_agent="architect",
            )

            llm_cfg = LLMConfig()

            def _on_extract_event(msg: str) -> None:
                self._check_cancelled(job_id)
                self._append_log(job_id, "extract", msg)
                if "calling" in msg.lower():
                    self._update_agent(
                        job_id,
                        "architect",
                        progress_pct=65,
                        detail_text="Synthesizing AI rules tailored to this site's category attributes",
                        overall_progress_pct=60,
                    )

            qa_report = extract_run_contents(
                run_ctx,
                rules_path=rules_path,
                on_event=_on_extract_event,
                auto_synthesize=True,
                always_synthesize=app_cfg.always_synthesize_rules,
                per_run_rules=True,
                llm_config=llm_cfg,
                cost_tracker=cost_tracker,
            )
            sample_size_for_cost = qa_report.total_pages
            self._set_stage(job_id, "extract", "done", qa_report.model_dump())
            self._update_agent(
                job_id,
                "architect",
                status="completed",
                progress_pct=100,
                metric_label=f"{qa_report.total_pages} products parsed",
                detail_text="Structured attributes extracted across all product pages",
                overall_progress_pct=66,
            )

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

            # Agents 4-6: Phase 2 Intelligence Pipeline
            self._check_cancelled(job_id)
            self._update_job(job_id, current_stage="analyze")
            self._set_stage(job_id, "analyze", "running")
            self._update_agent(
                job_id,
                "auditor",
                status="running",
                progress_pct=25,
                detail_text="Discovering shopper buying criteria & filter baseline",
                overall_progress_pct=70,
                active_agent="auditor",
            )

            def _on_phase2_event(msg: str) -> None:
                self._check_cancelled(job_id)
                self._append_log(job_id, "phase2", msg)
                low = msg.lower()
                if "schema discovered" in low:
                    self._update_agent(
                        job_id,
                        "auditor",
                        progress_pct=55,
                        detail_text="Auditing dark data traps, missing specs & contradictions",
                        overall_progress_pct=74,
                    )
                elif low.startswith("audited "):
                    self._update_agent(
                        job_id,
                        "auditor",
                        status="completed",
                        progress_pct=100,
                        metric_label="Audit complete",
                        detail_text="Identified all dark data opportunities",
                        overall_progress_pct=80,
                    )
                    self._update_agent(
                        job_id,
                        "searcher",
                        status="running",
                        progress_pct=35,
                        detail_text="Running shopper search queries against site search",
                        overall_progress_pct=83,
                        active_agent="searcher",
                    )
                elif "live search" in low or "simulated" in low or "search audit" in low:
                    self._update_agent(
                        job_id,
                        "searcher",
                        progress_pct=75,
                        detail_text="Grading top-10 search relevance & before/after discovery lift",
                        overall_progress_pct=88,
                    )
                elif "synthesizing executive" in low or "exporting" in low:
                    self._update_agent(
                        job_id,
                        "searcher",
                        status="completed",
                        progress_pct=100,
                        metric_label="Queries graded",
                        detail_text="Measured pre- and post-enrichment search visibility",
                        overall_progress_pct=92,
                    )
                    self._update_agent(
                        job_id,
                        "composer",
                        status="running",
                        progress_pct=60,
                        detail_text="Compiling executive dashboard & brand approval queue",
                        overall_progress_pct=96,
                        active_agent="composer",
                    )

            effective_search_mode = (
                "simulated"
                if job.mode == "mock"
                else app_cfg.search_audit_mode
            )
            competitor_enabled = bool(app_cfg.enable_competitor_check) and (job.mode != "mock")
            comp_fetcher = (
                OrchestratorListingFetcher(
                    OrchestratorClient(orch_cfg),
                    run_id=f"{run_ctx.run_id}-comp",
                )
                if competitor_enabled
                else None
            )
            dataset = run_phase2_analysis(
                run_ctx,
                search_mode=effective_search_mode,
                generate_workbooks=app_cfg.generate_backend_workbooks,
                llm_config=llm_cfg,
                cost_tracker=cost_tracker,
                competitor_fetcher=comp_fetcher,
                enable_competitor_check=competitor_enabled,
                competitor_fallback_mode="off" if job.mode == "mock" else app_cfg.competitor_fallback_mode,
                on_event=_on_phase2_event,
            )
            sample_size_for_cost = dataset.meta.sample_size
            final_status = "completed"

            # Ensure preceding agents are marked completed even on condensed mock logs
            for aid in ("auditor", "searcher", "composer"):
                self._update_agent(job_id, aid, status="completed", progress_pct=100)

            self._update_agent(
                job_id,
                "composer",
                status="completed",
                progress_pct=100,
                metric_label=f"{dataset.summary_metrics.get('kpi1', {}).get('after_pct', 0)}% ready",
                detail_text="Dashboard ready",
                overall_progress_pct=100,
                active_agent="composer",
            )
            self._update_job(
                job_id,
                retailer_preview={
                    "domain": dataset.meta.domain,
                    "retailer_name": dataset.meta.retailer_name,
                    "category_name": dataset.meta.category_name,
                    "logo_url": dataset.meta.retailer_logo_url or logo_url,
                    "total_catalog_products": dataset.meta.total_catalog_products,
                    "sample_size": dataset.meta.sample_size,
                },
                status="completed",
                current_stage="done",
            )
            self._append_log(
                job_id,
                "phase2",
                f"Full pipeline complete for {dataset.meta.retailer_name} ({dataset.meta.category_name}) — dashboard ready",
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
            if self.auth_store is not None:
                self.auth_store.update_run_record(
                    run_ctx.run_id,
                    status="completed",
                    retailer_name=dataset.meta.retailer_name,
                    domain=dataset.meta.domain,
                    category_name=dataset.meta.category_name,
                )
        except JobCancelledError:
            final_status = "cancelled"
            if not self._is_purged(run_ctx.run_id):
                snap = self.get_job(job_id) or job
                cur = snap.current_stage
                self._write_backend_only_log(
                    run_ctx.run_id,
                    cur,
                    "Full pipeline stopped by admin.",
                    level="warn",
                )
                if cur in snap.stages:
                    self._set_stage(job_id, cur, "failed", {"cancelled": True})
                self._update_agent(
                    job_id,
                    snap.active_agent,
                    status="failed",
                    detail_text="Stopped by admin",
                )
                self._update_job(job_id, status="cancelled", team_followup=False, error=None)
                if self.auth_store is not None:
                    self.auth_store.update_run_record(run_ctx.run_id, status="cancelled")
        except Exception as exc:
            if not self._is_purged(run_ctx.run_id):
                err_msg = str(exc)
                snap = self.get_job(job_id) or job
                cur = snap.current_stage
                self._write_backend_only_log(
                    run_ctx.run_id,
                    cur,
                    f"Full pipeline stopped mid-run (handed off to team): {err_msg}",
                    level="error",
                )
                self._record_manual_followup(
                    snap,
                    run_ctx,
                    stage=cur,
                    agent_id=snap.active_agent,
                    internal_reason=err_msg,
                )
                if self.auth_store is not None:
                    self.auth_store.update_run_record(run_ctx.run_id, status="assisted_followup")
                    self.auth_store.record_delivery_queue_item(
                        run_id=run_ctx.run_id,
                        job_id=job_id,
                        owner_user_id=snap.owner_user_id,
                        input_url=snap.url,
                        domain=str(snap.retailer_preview.get("domain") or ""),
                        retailer_name=str(snap.retailer_preview.get("retailer_name") or ""),
                        stopped_at_stage=cur,
                        internal_reason=err_msg,
                    )
                if cur in snap.stages:
                    self._set_stage(job_id, cur, "failed", {"team_followup": True})
                self._update_agent(
                    job_id,
                    snap.active_agent,
                    status="failed",
                    detail_text="",
                )
                self._update_job(job_id, status="failed", team_followup=True, error=None, logs=[])
        finally:
            if not self._is_purged(run_ctx.run_id):
                try:
                    cost_rep = cost_tracker.write_reports(
                        run_status=final_status,
                        sample_size=sample_size_for_cost,
                    )
                    if self.auth_store is not None and cost_rep is not None:
                        self.auth_store.update_run_record(
                            run_ctx.run_id,
                            cost_usd=cost_rep.totals.total_cost_usd,
                        )
                except Exception:
                    pass
                try:
                    write_fallback_summary(run_ctx)
                except Exception:
                    pass
