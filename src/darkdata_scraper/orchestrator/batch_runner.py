"""Stage 2 batch runner: checkpoint/resume, concurrency, HTML storage, and retry DLQ."""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Protocol

from darkdata_scraper.config import OrchestratorConfig, RunContext
from darkdata_scraper.models import (
    BatchFetchSummary,
    FetchManifestRecord,
    FetchResult,
    OrchestratorHealth,
)

logger = logging.getLogger(__name__)

_RATE_LIMIT_LABELS = frozenset({"rate_limited", "service_error"})


class FetchClientProtocol(Protocol):
    """Interface shared by OrchestratorClient and MockOrchestratorClient."""

    def health_check(self) -> OrchestratorHealth: ...

    def fetch_url(
        self,
        url: str,
        run_id: str,
        expected_text: str | None = None,
    ) -> FetchResult: ...


def load_urls_from_txt(urls_path: Path) -> list[str]:
    """Load unique URLs from a call_api.py-compatible text file (UTF-8 BOM safe)."""
    seen: set[str] = set()
    urls: list[str] = []
    for line in urls_path.read_text(encoding="utf-8-sig").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped not in seen:
            seen.add(stripped)
            urls.append(stripped)
    return urls


def _load_completed_urls(manifest_path: Path) -> set[str]:
    """Return URLs already resolved with success or permanent failure (404)."""
    if not manifest_path.exists():
        return set()
    completed: set[str] = set()
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("ok") or rec.get("permanent_failure"):
            if rec.get("url"):
                completed.add(rec["url"])
    return completed


def _save_html(run_ctx: RunContext, url: str, html: str, compress: bool) -> str:
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    if compress:
        target = run_ctx.raw_html_dir / f"{digest}.html.gz"
        with gzip.open(target, "wt", encoding="utf-8") as gz:
            gz.write(html)
    else:
        target = run_ctx.raw_html_dir / f"{digest}.html"
        target.write_text(html, encoding="utf-8")
    return str(target.relative_to(run_ctx.run_dir)).replace("\\", "/")


def run_batch_fetch(
    urls: list[str],
    run_ctx: RunContext,
    client: FetchClientProtocol,
    config: OrchestratorConfig,
    *,
    resume: bool = False,
    limit: int | None = None,
    expected_text: str | None = None,
    sleep_fn: callable = time.sleep,
    on_progress: Callable[[int, int, FetchManifestRecord], None] | None = None,
) -> BatchFetchSummary:
    """
    Fetch all URLs through the Orchestrator with checkpoint/resume and bounded concurrency.
    """
    run_ctx.ensure_dirs()
    selected = urls[:limit] if limit is not None and limit > 0 else list(urls)

    # Pre-flight health check to honor live server timeout & concurrency ceilings.
    # When Tier-2 fallback is configured, tolerate an unreachable Tier-1 health endpoint.
    has_fallback = bool(getattr(client, "fallback_configured", False))
    effective_concurrency = max(1, config.concurrency)
    try:
        health = client.health_check()
        if not health.ok:
            if has_fallback:
                logger.warning("Orchestrator /v1/health reported ok=false; continuing with Tier-2 fallback.")
            else:
                raise RuntimeError("Orchestrator /v1/health reported ok=false")
        else:
            if hasattr(client, "config"):
                client.config.timeout_seconds = max(client.config.timeout_seconds, health.client_timeout_s)
            effective_concurrency = max(1, min(config.concurrency, max(1, health.max_running - 1)))
    except RuntimeError:
        raise
    except Exception as exc:
        if has_fallback:
            logger.warning(
                "Orchestrator /v1/health check failed (%s); continuing with Tier-2 fallback.",
                exc,
            )
        else:
            raise

    completed = _load_completed_urls(run_ctx.fetch_manifest_path) if resume else set()
    pending = [u for u in selected if u not in completed]
    skipped_resume = len(selected) - len(pending)

    manifest_mode = "a" if resume and run_ctx.fetch_manifest_path.exists() else "w"
    lock = threading.Lock()
    state = {
        "done": 0,
        "succeeded": 0,
        "permanent_failed": 0,
        "retryable_failed": 0,
        "truncated_warnings": 0,
        "consecutive_rl": 0,
        "backoff_idx": 0,
    }
    retryable_urls: list[str] = []

    def _process_one(target_url: str) -> None:
        result = client.fetch_url(target_url, run_id=run_ctx.run_id, expected_text=expected_text)
        rel_html_path: str | None = None
        if result.ok and result.html_content is not None:
            rel_html_path = _save_html(
                run_ctx, target_url, result.html_content, config.compress_html
            )
            if result.truncated:
                logger.warning("Truncated HTML content returned for %s", target_url)

        record = FetchManifestRecord(
            url=target_url,
            ok=result.ok,
            agent_result=result.agent_result,
            strategy=result.strategy,
            attempts=result.attempts,
            http_status=result.http_status,
            upstream_status_code=result.upstream_status_code,
            final_url=result.final_url,
            service=result.service,
            tat_ms=result.tat_ms,
            fetched_ip=result.fetched_ip,
            content_length=result.content_length,
            content_encoding=result.content_encoding,
            truncated=result.truncated,
            permanent_failure=result.permanent_failure,
            html_path=rel_html_path,
            error=result.error,
            timestamp=datetime.now(timezone.utc).isoformat(),
        )

        pause_for = 0.0
        with lock:
            with run_ctx.fetch_manifest_path.open(manifest_mode if not run_ctx.fetch_manifest_path.exists() else "a", encoding="utf-8") as mf:
                mf.write(record.model_dump_json() + "\n")

            state["done"] += 1
            if result.ok:
                state["succeeded"] += 1
                state["consecutive_rl"] = 0
                state["backoff_idx"] = 0
                if result.truncated:
                    state["truncated_warnings"] += 1
            elif result.permanent_failure:
                state["permanent_failed"] += 1
                state["consecutive_rl"] = 0
            else:
                state["retryable_failed"] += 1
                retryable_urls.append(target_url)
                if result.agent_result in _RATE_LIMIT_LABELS:
                    state["consecutive_rl"] += 1
                    if state["consecutive_rl"] >= config.consecutive_error_pause_threshold:
                        b_idx = min(state["backoff_idx"], len(config.backoff_seconds) - 1)
                        pause_for = config.backoff_seconds[b_idx]
                        state["backoff_idx"] += 1
                        state["consecutive_rl"] = 0
            if on_progress is not None:
                on_progress(state["done"], len(pending), record)

        if pause_for > 0:
            logger.warning("Consecutive rate limits detected; pausing %.1fs", pause_for)
            sleep_fn(pause_for)

    if not resume or not run_ctx.fetch_manifest_path.exists():
        run_ctx.fetch_manifest_path.write_text("", encoding="utf-8")

    with ThreadPoolExecutor(max_workers=effective_concurrency) as pool:
        futures = [pool.submit(_process_one, u) for u in pending]
        for fut in as_completed(futures):
            fut.result()

    # Always write failed_urls.txt (empty if 0 retryable failures, so state is clear)
    run_ctx.failed_urls_path.write_text(
        ("\n".join(retryable_urls) + "\n") if retryable_urls else "",
        encoding="utf-8",
    )

    return BatchFetchSummary(
        total_urls=len(selected),
        skipped_resume=skipped_resume,
        succeeded=state["succeeded"],
        permanent_failed=state["permanent_failed"],
        retryable_failed=state["retryable_failed"],
        truncated_warnings=state["truncated_warnings"],
    )
