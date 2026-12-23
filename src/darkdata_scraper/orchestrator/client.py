"""Live HTTP client for the internal Orchestration Agent API (/v1/health, /v1/fetch)."""

from __future__ import annotations

import base64
import logging
from typing import Any

import requests

from darkdata_scraper.config import OrchestratorConfig
from darkdata_scraper.models import FetchResult, OrchestratorHealth
from darkdata_scraper.orchestrator.fallback import (
    BrightDataUnlockerClient,
    FallbackClientProtocol,
    domain_for_escalation,
    emit_fallback_log,
    get_run_state,
    is_domain_escalated,
    is_soft_blocked_html,
    mark_domain_escalated,
    record_tier1_result,
    record_tier2_outcome,
    try_reserve_tier2_slot,
)

logger = logging.getLogger(__name__)

PERMANENT_FAILURE_LABELS = frozenset({"not_found", "unauthorized"})


def _parse_int(value: str | int | None, default: int = 0) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _decode_content(raw_content: str | None, encoding: str) -> str:
    if not raw_content:
        return ""
    if encoding.lower() == "base64":
        return base64.b64decode(raw_content).decode("utf-8", errors="replace")
    return raw_content


class OrchestratorClient:
    """
    Client for POST /v1/fetch and GET /v1/health on the Orchestration Agent,
    with optional automatic Tier-2 Web Unlocker fallback (e.g., Bright Data).
    """

    def __init__(
        self,
        config: OrchestratorConfig,
        session: requests.Session | None = None,
        fallback_client: FallbackClientProtocol | None = None,
    ) -> None:
        self.config = config
        self.session = session or requests.Session()
        if fallback_client is not None:
            self._fallback_client: FallbackClientProtocol | None = fallback_client
        elif config.fallback.configured:
            self._fallback_client = BrightDataUnlockerClient(config.fallback)
        else:
            self._fallback_client = None

    @property
    def fallback_configured(self) -> bool:
        return self._fallback_client is not None

    def force_escalate_domain(self, url: str, run_id: str) -> bool:
        """Manually escalate a domain to Tier 2 for this run (e.g. Page-1 zero-PDP soft block)."""
        if self._fallback_client is None:
            return False
        state = get_run_state(
            run_id,
            provider=self._fallback_client.provider_name,
            mode=self.config.fallback.effective_mode,
        )
        if state.tier2_attempts >= self.config.fallback.max_requests_per_run:
            return False
        domain = domain_for_escalation(url)
        newly = mark_domain_escalated(
            run_id,
            domain,
            self._fallback_client.provider_name,
            self.config.fallback.effective_mode,
        )
        if newly:
            emit_fallback_log(
                run_id,
                f"Tier 1 returned 0 products on Page 1 for {domain}; escalating run to Tier 2 ({self._fallback_client.provider_name}/{self.config.fallback.effective_mode or 'auto'})",
                level="warn",
            )
        return True

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self.config.api_key:
            headers["X-API-Key"] = self.config.api_key
        return headers

    def health_check(self) -> OrchestratorHealth:
        """Query GET /v1/health to verify availability and dynamic runtime limits."""
        url = f"{self.config.base_url}/v1/health"
        resp = self.session.get(
            url,
            headers=self._headers(),
            timeout=self.config.health_timeout_seconds,
        )
        resp.raise_for_status()
        payload = resp.json()
        return OrchestratorHealth.model_validate(payload)

    def _execute_tier2(self, url: str, run_id: str) -> FetchResult:
        assert self._fallback_client is not None
        provider = self._fallback_client.provider_name
        mode = self.config.fallback.effective_mode
        if not try_reserve_tier2_slot(
            run_id,
            self.config.fallback.max_requests_per_run,
            provider=provider,
            mode=mode,
        ):
            emit_fallback_log(
                run_id,
                f"Tier 2 per-run request cap ({self.config.fallback.max_requests_per_run}) reached on {domain_for_escalation(url)}; skipping Tier 2",
                level="warn",
            )
            return FetchResult(
                url=url,
                ok=False,
                agent_result="tier2_cap_exceeded",
                strategy=f"tier2_fallback:{provider}",
                service=f"{provider}_web_unlocker",
                error=f"Tier-2 per-run cap ({self.config.fallback.max_requests_per_run}) reached.",
                permanent_failure=False,
            )
        res = self._fallback_client.fetch_url(url, run_id=run_id)
        record_tier2_outcome(run_id, res.ok and bool(res.html_content))
        return res

    def _fetch_tier1(
        self,
        url: str,
        run_id: str,
        expected_text: str | None = None,
    ) -> FetchResult:
        """
        Fetch one URL through POST /v1/fetch.

        Validates HTTP status == 200, X-Agent-Result == 'success', body status != 'error',
        non-empty decoded HTML, and absence of soft-block/JS-shell pages.
        """
        endpoint = f"{self.config.base_url}/v1/fetch"
        payload: dict[str, Any] = {"url": url, "run_id": run_id}
        if expected_text:
            payload["expected_text"] = expected_text

        try:
            resp = self.session.post(
                endpoint,
                json=payload,
                headers=self._headers(),
                timeout=self.config.timeout_seconds,
            )
        except requests.RequestException as exc:
            return FetchResult(
                url=url,
                ok=False,
                agent_result="network_error",
                error=str(exc),
                permanent_failure=False,
            )

        agent_result = resp.headers.get("X-Agent-Result") or f"http_{resp.status_code}"
        strategy = resp.headers.get("X-Agent-Strategy", "")
        attempts = _parse_int(resp.headers.get("X-Agent-Attempts"), default=0)

        body: dict[str, Any] = {}
        try:
            parsed = resp.json()
            if isinstance(parsed, dict):
                body = parsed
        except ValueError:
            body = {"error": resp.text[:500]}

        if resp.status_code == 401:
            return FetchResult(
                url=url,
                ok=False,
                agent_result="unauthorized",
                strategy=strategy,
                attempts=attempts,
                http_status=resp.status_code,
                upstream_status_code=body.get("status_code"),
                error=body.get("error") or "Invalid or missing ORCHESTRATOR_API_KEY (HTTP 401).",
                permanent_failure=True,
            )

        body_status_err = str(body.get("status") or "").strip().lower() == "error"
        ok = resp.status_code == 200 and agent_result == "success" and not body_status_err
        content_encoding = str(body.get("content_encoding") or "text")
        html_content = _decode_content(body.get("content"), content_encoding) if ok else None
        error_msg = body.get("error") or (None if ok else body.get("block_message"))

        if ok and not html_content:
            ok = False
            agent_result = "empty_content"
            error_msg = error_msg or "empty_content"
            html_content = None
        elif ok and html_content:
            soft_blocked, sb_reason = is_soft_blocked_html(html_content, body.get("status_code"))
            if soft_blocked:
                ok = False
                agent_result = "blocked"
                error_msg = error_msg or f"soft_blocked:{sb_reason}"
                html_content = None

        return FetchResult(
            url=url,
            ok=ok,
            agent_result=agent_result,
            strategy=strategy,
            attempts=attempts,
            http_status=resp.status_code,
            upstream_status_code=body.get("status_code"),
            final_url=body.get("final_url"),
            service=body.get("service"),
            tat_ms=body.get("tat_ms"),
            fetched_ip=body.get("fetched_ip"),
            content_length=body.get("content_length"),
            content_encoding=content_encoding,
            truncated=bool(body.get("truncated", False)),
            html_content=html_content,
            error=error_msg,
            permanent_failure=(agent_result in PERMANENT_FAILURE_LABELS),
        )

    def fetch_url(
        self,
        url: str,
        run_id: str,
        expected_text: str | None = None,
    ) -> FetchResult:
        """Fetch one URL via Tier 1 Orchestrator, escalating to Tier 2 when configured and blocked."""
        domain = domain_for_escalation(url)
        if self._fallback_client is not None and is_domain_escalated(run_id, domain):
            return self._execute_tier2(url, run_id)

        t1 = self._fetch_tier1(url, run_id, expected_text=expected_text)
        record_tier1_result(run_id, t1.ok)
        if t1.ok:
            return t1

        if (
            t1.permanent_failure
            or t1.upstream_status_code in {404, 410}
            or t1.http_status == 401
        ):
            return t1

        if self._fallback_client is not None:
            newly_escalated = mark_domain_escalated(
                run_id,
                domain,
                self._fallback_client.provider_name,
                self.config.fallback.effective_mode,
            )
            if newly_escalated:
                emit_fallback_log(
                    run_id,
                    f"Tier 1 Orchestrator failed on {domain} ({t1.agent_result}: {t1.error or '-'}); escalating run to Tier 2 ({self._fallback_client.provider_name}/{self.config.fallback.effective_mode or 'auto'})",
                    level="warn",
                )
            return self._execute_tier2(url, run_id)

        return t1
