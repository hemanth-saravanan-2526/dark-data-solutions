"""Offline mock Orchestrator client for deterministic tests and --mode mock runs."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any

from darkdata_scraper.models import FetchResult, OrchestratorHealth
from darkdata_scraper.orchestrator.client import PERMANENT_FAILURE_LABELS


class MockOrchestratorClient:
    """Simulates /v1/health and /v1/fetch locally using fixture files."""

    def __init__(self, fixtures_dir: Path) -> None:
        self.fixtures_dir = fixtures_dir
        self.url_map: dict[str, str] = {}
        self.scenarios: dict[str, dict[str, Any]] = {}

        map_path = fixtures_dir / "url_map.json"
        if map_path.exists():
            self.url_map = json.loads(map_path.read_text(encoding="utf-8"))

        scen_path = fixtures_dir / "mock_scenarios.json"
        if scen_path.exists():
            self.scenarios = json.loads(scen_path.read_text(encoding="utf-8"))

    def health_check(self) -> OrchestratorHealth:
        return OrchestratorHealth(
            ok=True,
            running=0,
            max_running=10,
            url_time_limit_s=90.0,
            client_timeout_s=250.0,
            api_key_required=False,
        )

    def fetch_url(
        self,
        url: str,
        run_id: str,  # noqa: ARG002 - kept for interface parity
        expected_text: str | None = None,
    ) -> FetchResult:
        scenario = self.scenarios.get(url, {})
        if scenario and scenario.get("agent_result", "success") != "success":
            res = str(scenario["agent_result"])
            return FetchResult(
                url=url,
                ok=False,
                agent_result=res,
                strategy=str(scenario.get("strategy", "requests")),
                attempts=int(scenario.get("attempts", 4)),
                http_status=int(scenario.get("http_status", 200)),
                upstream_status_code=scenario.get("upstream_status_code"),
                error=scenario.get("error", f"Simulated failure: {res}"),
                permanent_failure=(res in PERMANENT_FAILURE_LABELS),
            )

        rel_file = scenario.get("file") or self.url_map.get(url)
        if rel_file is None:
            digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
            hashed = self.fixtures_dir / f"{digest}.html"
            if hashed.exists():
                rel_file = hashed.name
            elif (self.fixtures_dir / "pdp_default.html").exists():
                rel_file = "pdp_default.html"

        if rel_file is None or not (self.fixtures_dir / rel_file).exists():
            return FetchResult(
                url=url,
                ok=False,
                agent_result="not_found",
                strategy="requests",
                attempts=1,
                http_status=200,
                upstream_status_code=404,
                error=f"No mock fixture for {url}",
                permanent_failure=True,
            )

        html = (self.fixtures_dir / rel_file).read_text(encoding="utf-8")
        # Allow generic pdp_default.html fixture to reflect the requested URL slug cleanly
        if rel_file == "pdp_default.html":
            slug = url.rstrip("/").split("/")[-1].replace("-", " ").title()
            html = html.replace("{{PRODUCT_URL}}", url).replace("{{PRODUCT_SLUG}}", slug)

        if expected_text and expected_text not in html:
            return FetchResult(
                url=url,
                ok=False,
                agent_result="wrong_page",
                strategy="requests",
                attempts=4,
                http_status=200,
                upstream_status_code=200,
                error=f"expected_text {expected_text!r} missing",
                permanent_failure=False,
            )

        encoding = str(scenario.get("content_encoding", "text"))
        if encoding == "base64":
            encoded = base64.b64encode(html.encode("utf-8")).decode("ascii")
            decoded = base64.b64decode(encoded).decode("utf-8", errors="replace")
        else:
            decoded = html

        return FetchResult(
            url=url,
            ok=True,
            agent_result="success",
            strategy=str(scenario.get("strategy", "requests")),
            attempts=int(scenario.get("attempts", 1)),
            http_status=200,
            upstream_status_code=200,
            final_url=url,
            service="mock",
            tat_ms=12.5,
            fetched_ip="127.0.0.1",
            content_length=len(decoded),
            content_encoding=encoding,
            truncated=bool(scenario.get("truncated", False)),
            html_content=decoded,
        )
