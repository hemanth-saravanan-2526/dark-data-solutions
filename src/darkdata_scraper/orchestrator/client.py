"""Live HTTP client for the internal Orchestration Agent API (/v1/health, /v1/fetch)."""

from __future__ import annotations

import base64
from typing import Any

import requests

from darkdata_scraper.config import OrchestratorConfig
from darkdata_scraper.models import FetchResult, OrchestratorHealth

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
    """Client for POST /v1/fetch and GET /v1/health on the Orchestration Agent."""

    def __init__(
        self,
        config: OrchestratorConfig,
        session: requests.Session | None = None,
    ) -> None:
        self.config = config
        self.session = session or requests.Session()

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

    def fetch_url(
        self,
        url: str,
        run_id: str,
        expected_text: str | None = None,
    ) -> FetchResult:
        """
        Fetch one URL through POST /v1/fetch.

        Always validates BOTH HTTP status == 200 and X-Agent-Result == 'success',
        and decodes base64 payloads when content_encoding == 'base64'.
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

        ok = resp.status_code == 200 and agent_result == "success"
        content_encoding = str(body.get("content_encoding") or "text")
        html_content = (
            _decode_content(body.get("content"), content_encoding) if ok else None
        )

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
            error=body.get("error") or (None if ok else body.get("block_message")),
            permanent_failure=(agent_result in PERMANENT_FAILURE_LABELS),
        )
