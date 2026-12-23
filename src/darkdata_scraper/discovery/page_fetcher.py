"""Pluggable page fetcher abstraction for Stage 1 discovery."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import requests

from darkdata_scraper.orchestrator.client import OrchestratorClient

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


@dataclass
class PageResponse:
    """Normalized HTTP/fixture response consumed by Stage 1 crawlers."""

    url: str
    final_url: str
    status_code: int
    text: str
    ok: bool
    error: str | None = None
    service: str | None = None
    strategy: str = ""


class ListingPageFetcher(Protocol):
    """Protocol implemented by direct, orchestrator, and mock listing fetchers."""

    def fetch_page(self, url: str, expected_text: str | None = None) -> PageResponse:
        """Fetch a listing page or auxiliary resource (e.g., products.json)."""


class DirectHttpFetcher:
    """Fast direct HTTP fetcher using requests.Session."""

    def __init__(self, timeout: float = 30.0) -> None:
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(_BROWSER_HEADERS)

    def fetch_page(self, url: str, expected_text: str | None = None) -> PageResponse:
        try:
            resp = self.session.get(url, timeout=self.timeout)
            ok = 200 <= resp.status_code < 400 and (
                expected_text is None or expected_text in resp.text
            )
            return PageResponse(
                url=url,
                final_url=str(resp.url),
                status_code=resp.status_code,
                text=resp.text,
                ok=ok,
                error=None if ok else f"HTTP {resp.status_code}",
            )
        except requests.RequestException as exc:
            return PageResponse(
                url=url,
                final_url=url,
                status_code=0,
                text="",
                ok=False,
                error=str(exc),
            )


class OrchestratorListingFetcher:
    """Routes listing pages through the Orchestration Agent API (/v1/fetch)."""

    def __init__(self, client: OrchestratorClient, run_id: str) -> None:
        self.client = client
        self.discover_run_id = f"{run_id}-discover"

    def fetch_page(self, url: str, expected_text: str | None = None) -> PageResponse:
        result = self.client.fetch_url(
            url=url,
            run_id=self.discover_run_id,
            expected_text=expected_text,
        )
        return PageResponse(
            url=url,
            final_url=result.final_url or url,
            status_code=result.upstream_status_code or (200 if result.ok else 0),
            text=result.html_content or "",
            ok=result.ok and bool(result.html_content),
            error=result.error or (None if result.ok else result.agent_result),
            service=result.service,
            strategy=result.strategy,
        )

    def escalate_to_fallback(self, url: str) -> bool:
        return self.client.force_escalate_domain(url, self.discover_run_id)

    @property
    def fallback_enable_page_jump(self) -> bool:
        return bool(self.client.config.fallback.enable_page_jump)

    @property
    def fallback_max_listing_pages(self) -> int:
        return max(1, int(self.client.config.fallback.max_listing_pages))


class MockFixtureFetcher:
    """
    Offline fixture fetcher reading URL-to-file mappings from a fixtures directory.

    Looks for `url_map.json` inside `fixtures_dir`, or maps URL SHA-256 prefix `<hash>.html`.
    """

    def __init__(self, fixtures_dir: Path) -> None:
        self.fixtures_dir = fixtures_dir
        self.url_map: dict[str, str] = {}
        map_file = fixtures_dir / "url_map.json"
        if map_file.exists():
            self.url_map = json.loads(map_file.read_text(encoding="utf-8"))

    def fetch_page(self, url: str, expected_text: str | None = None) -> PageResponse:
        rel_path = self.url_map.get(url)
        if rel_path is None:
            digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
            candidate = self.fixtures_dir / f"{digest}.html"
            if candidate.exists():
                rel_path = candidate.name

        if rel_path is None:
            return PageResponse(
                url=url,
                final_url=url,
                status_code=404,
                text="",
                ok=False,
                error=f"No mock fixture mapped for {url}",
            )

        target = self.fixtures_dir / rel_path
        if not target.exists():
            return PageResponse(
                url=url,
                final_url=url,
                status_code=404,
                text="",
                ok=False,
                error=f"Missing fixture file: {target}",
            )

        content = target.read_text(encoding="utf-8")
        if expected_text and expected_text not in content:
            return PageResponse(
                url=url,
                final_url=url,
                status_code=200,
                text=content,
                ok=False,
                error="expected_text not found in mock fixture",
            )
        return PageResponse(
            url=url,
            final_url=url,
            status_code=200,
            text=content,
            ok=True,
        )
