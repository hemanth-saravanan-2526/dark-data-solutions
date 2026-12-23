"""Provider-agnostic Tier-2 Web Unlocker fallback (Bright Data Proxy & Direct API)."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol
from urllib.parse import quote, urlparse

import requests
import urllib3
from bs4 import BeautifulSoup

from darkdata_scraper.config import FallbackUnblockerConfig, RunContext
from darkdata_scraper.models import FetchResult

logger = logging.getLogger(__name__)

_STAGE_SUFFIXES = ("-discover", "-search", "-comp")
_SOFT_BLOCK_HTTP_CODES = frozenset({403, 405, 429, 502, 503, 504})
_TRANSIENT_RETRY_HTTP_CODES = frozenset({502, 503, 504})
_MAX_REGISTRY_ENTRIES = 200

_CHALLENGE_TITLE_MARKERS = (
    "access denied",
    "human verification",
    "just a moment",
    "attention required",
    "robot or human",
    "pardon our interruption",
    "verify you are human",
    "bot or not",
    "security check",
    "request blocked",
)
_WAF_BODY_MARKERS = (
    "px-captcha",
    "incapsula incident",
    "cf-challenge",
    "cdn-cgi/challenge-platform",
    "enable cookies and reload",
    "errors.edgesuite.net",
)
_JS_REQUIRED_MARKERS = (
    "enable javascript to access",
    "please enable javascript",
    "javascript is required",
    "you need to enable javascript",
    "enable javascript to run this app",
)

_CCTLD_COUNTRY_MAP: tuple[tuple[str, str], ...] = (
    (".co.uk", "gb"),
    (".com.au", "au"),
    (".co.in", "in"),
    (".co.nz", "nz"),
    (".co.jp", "jp"),
    (".com.br", "br"),
    (".com.mx", "mx"),
    (".uk", "gb"),
    (".de", "de"),
    (".es", "es"),
    (".fr", "fr"),
    (".nl", "nl"),
    (".it", "it"),
    (".ie", "ie"),
    (".ca", "ca"),
    (".au", "au"),
    (".in", "in"),
    (".be", "be"),
    (".ch", "ch"),
    (".at", "at"),
    (".se", "se"),
    (".dk", "dk"),
    (".no", "no"),
    (".pl", "pl"),
    (".pt", "pt"),
    (".jp", "jp"),
    (".mx", "mx"),
    (".br", "br"),
)
_LOCALE_PATH_RE = re.compile(r"^/[a-z]{2}-([a-z]{2})(?:/|$)", re.I)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_URL_CRED_RE = re.compile(r"(://)([^:@/\s]+):([^@/\s]+)(@)")


def normalize_base_run_id(run_id: str) -> str:
    """Strip stage suffixes (-discover, -search, -comp) so all stages share sticky state."""
    cleaned = (run_id or "default").strip()
    changed = True
    while changed and cleaned:
        changed = False
        for suf in _STAGE_SUFFIXES:
            if cleaned.endswith(suf) and len(cleaned) > len(suf):
                cleaned = cleaned[: -len(suf)]
                changed = True
    return cleaned or "default"


def domain_for_escalation(url: str) -> str:
    """Extract normalized lowercase registrable host (without port or leading www.)."""
    host = (urlparse(url).netloc or "").split(":")[0].strip().lower()
    if host.startswith("www."):
        host = host[4:]
    return host or "unknown"


def infer_country_from_url(url: str, default: str = "us") -> str:
    """Infer 2-letter ISO country code from ccTLD or locale URL path prefix."""
    parsed = urlparse(url)
    host = (parsed.netloc or "").split(":")[0].strip().lower()
    for suffix, code in _CCTLD_COUNTRY_MAP:
        if host.endswith(suffix):
            return code
    m_loc = _LOCALE_PATH_RE.match(parsed.path or "")
    if m_loc:
        region = m_loc.group(1).lower()
        return "gb" if region == "uk" else region
    return (default or "us").strip().lower()


def _sanitize_error(message: str) -> str:
    """Redact any embedded proxy credentials (user:pass@) from error strings."""
    return _URL_CRED_RE.sub(r"\1***:***\4", message or "")


def is_soft_blocked_html(
    html: str | None,
    upstream_status: int | None = None,
) -> tuple[bool, str | None]:
    """
    Detect WAF/CAPTCHA interstitials and empty JS-required SPA shells.

    Returns (is_blocked, reason). Carefully avoids false positives on real product pages.
    """
    if upstream_status in _SOFT_BLOCK_HTTP_CODES:
        return True, f"upstream_http_{upstream_status}"
    if not html or not html.strip():
        return True, "empty_html"

    html_len = len(html)
    title_match = _TITLE_RE.search(html[:12000])
    if title_match and html_len < 60_000:
        title_low = re.sub(r"\s+", " ", title_match.group(1)).strip().lower()
        if any(marker in title_low for marker in _CHALLENGE_TITLE_MARKERS):
            return True, "challenge_title"

    html_low = html.lower()
    if html_len < 25_000 and any(marker in html_low for marker in _WAF_BODY_MARKERS):
        return True, "waf_interstitial"

    if any(marker in html_low for marker in _JS_REQUIRED_MARKERS):
        soup = BeautifulSoup(html, "lxml")
        anchor_count = len(soup.find_all("a", href=True))
        for tag in soup.find_all(["script", "style", "noscript"]):
            tag.decompose()
        visible_text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()
        if len(visible_text) < 500 and anchor_count < 3:
            return True, "js_required_empty_shell"

    return False, None


class FallbackClientProtocol(Protocol):
    """Protocol implemented by Tier-2 Web Unlocker fallback clients."""

    provider_name: str

    def fetch_url(
        self,
        url: str,
        run_id: str,
        country: str | None = None,
    ) -> FetchResult: ...


class BrightDataUnlockerClient:
    """Bright Data Web Unlocker Tier-2 client supporting Proxy Mode and Direct REST API Mode."""

    provider_name = "brightdata"

    def __init__(
        self,
        config: FallbackUnblockerConfig,
        session: requests.Session | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.session = session or requests.Session()
        self.sleep_fn = sleep_fn

    def fetch_url(
        self,
        url: str,
        run_id: str,
        country: str | None = None,
    ) -> FetchResult:
        mode = self.config.effective_mode
        if mode is None:
            return FetchResult(
                url=url,
                ok=False,
                agent_result="service_error",
                service="brightdata_web_unlocker",
                strategy="tier2_fallback:brightdata",
                error="Bright Data fallback is not configured.",
            )
        resolved_country = (
            country or infer_country_from_url(url, self.config.default_country)
        ).strip().lower()
        if mode == "proxy":
            return self._fetch_via_proxy(url, resolved_country, run_id)
        return self._fetch_via_api(url, resolved_country, run_id)

    def _build_proxy_url(self, country: str) -> str:
        proxy_user = (self.config.username or "").strip()
        if country and "-country-" not in proxy_user.lower():
            proxy_user = f"{proxy_user}-country-{country}"
        password = self.config.password or ""
        return (
            f"http://{quote(proxy_user, safe='')}:{quote(password, safe='')}"
            f"@{self.config.proxy_host}:{self.config.proxy_port}"
        )

    def _fetch_via_proxy(self, url: str, country: str, run_id: str) -> FetchResult:
        strategy = "tier2_fallback:brightdata_proxy"
        domain = domain_for_escalation(url)
        short_url = url[:140]
        proxy_url = self._build_proxy_url(country)
        proxies = {"http": proxy_url, "https": proxy_url}
        verify_arg: bool | str = self.config.ca_cert if self.config.ca_cert else self.config.verify_ssl
        max_attempts = max(0, int(self.config.retries)) + 1
        last_error = "Bright Data proxy request failed"
        last_result = "service_error"
        last_status: int | None = None

        emit_fallback_log(
            run_id,
            f"Bright Data (proxy, country={country}) fetching {short_url}",
            level="info",
        )

        for attempt in range(1, max_attempts + 1):
            t0 = time.monotonic()
            try:
                with warnings.catch_warnings():
                    if verify_arg is False:
                        warnings.simplefilter("ignore", urllib3.exceptions.InsecureRequestWarning)
                    resp = self.session.get(
                        url,
                        proxies=proxies,
                        timeout=self.config.timeout_seconds,
                        verify=verify_arg,
                        allow_redirects=True,
                    )
            except requests.Timeout as exc:
                last_result = "timeout"
                last_error = _sanitize_error(str(exc))
                if attempt < max_attempts:
                    emit_fallback_log(
                        run_id,
                        f"Bright Data (proxy) attempt {attempt}/{max_attempts} failed on {domain} (timeout); retrying in {self.config.retry_backoff_seconds:.0f}s...",
                        level="warn",
                    )
                    self.sleep_fn(max(0.0, self.config.retry_backoff_seconds))
                    continue
                break
            except requests.RequestException as exc:
                last_result = "service_error"
                last_error = _sanitize_error(str(exc))
                if attempt < max_attempts:
                    emit_fallback_log(
                        run_id,
                        f"Bright Data (proxy) attempt {attempt}/{max_attempts} failed on {domain} ({last_error}); retrying in {self.config.retry_backoff_seconds:.0f}s...",
                        level="warn",
                    )
                    self.sleep_fn(max(0.0, self.config.retry_backoff_seconds))
                    continue
                break

            tat_ms = round((time.monotonic() - t0) * 1000.0, 2)
            status = int(resp.status_code)
            last_status = status

            if status in {404, 410}:
                emit_fallback_log(
                    run_id,
                    f"Bright Data (proxy) failed on {domain} (not_found: HTTP {status})",
                    level="warn",
                )
                return FetchResult(
                    url=url,
                    ok=False,
                    agent_result="not_found",
                    strategy=strategy,
                    attempts=attempt,
                    http_status=status,
                    upstream_status_code=status,
                    final_url=str(resp.url) if getattr(resp, "url", None) else url,
                    service="brightdata_web_unlocker",
                    tat_ms=tat_ms,
                    error=f"HTTP {status}",
                    permanent_failure=True,
                )

            if status in {401, 407}:
                emit_fallback_log(
                    run_id,
                    f"Bright Data (proxy) failed on {domain} (unauthorized: HTTP {status})",
                    level="warn",
                )
                return FetchResult(
                    url=url,
                    ok=False,
                    agent_result="unauthorized",
                    strategy=strategy,
                    attempts=attempt,
                    http_status=status,
                    upstream_status_code=status,
                    service="brightdata_web_unlocker",
                    tat_ms=tat_ms,
                    error="Bright Data proxy authentication failed.",
                    permanent_failure=True,
                )

            if status in _TRANSIENT_RETRY_HTTP_CODES:
                last_result = "service_error"
                last_error = f"Bright Data proxy HTTP {status}"
                if attempt < max_attempts:
                    emit_fallback_log(
                        run_id,
                        f"Bright Data (proxy) attempt {attempt}/{max_attempts} failed on {domain} (HTTP {status}); retrying in {self.config.retry_backoff_seconds:.0f}s...",
                        level="warn",
                    )
                    self.sleep_fn(max(0.0, self.config.retry_backoff_seconds))
                    continue
                break

            html = resp.text or ""
            if 200 <= status < 400:
                soft_blocked, sb_reason = is_soft_blocked_html(html, status)
                if not soft_blocked:
                    emit_fallback_log(
                        run_id,
                        f"Bright Data (proxy) succeeded on {domain} (HTTP {status}, {len(html):,} bytes, {tat_ms:.0f} ms, attempt {attempt}/{max_attempts})",
                        level="info",
                    )
                    return FetchResult(
                        url=url,
                        ok=True,
                        agent_result="success",
                        strategy=strategy,
                        attempts=attempt,
                        http_status=200,
                        upstream_status_code=status,
                        final_url=str(resp.url) if getattr(resp, "url", None) else url,
                        service="brightdata_web_unlocker",
                        tat_ms=tat_ms,
                        content_length=len(html),
                        content_encoding="text",
                        html_content=html,
                    )
                last_result = "blocked"
                last_error = f"soft_blocked:{sb_reason}"
                if attempt < max_attempts:
                    emit_fallback_log(
                        run_id,
                        f"Bright Data (proxy) attempt {attempt}/{max_attempts} failed on {domain} ({last_error}); retrying in {self.config.retry_backoff_seconds:.0f}s...",
                        level="warn",
                    )
                    self.sleep_fn(max(0.0, self.config.retry_backoff_seconds))
                    continue
                break

            last_result = "blocked" if status == 403 else "service_error"
            last_error = f"HTTP {status}"
            if attempt < max_attempts and status in _TRANSIENT_RETRY_HTTP_CODES:
                self.sleep_fn(max(0.0, self.config.retry_backoff_seconds))
                continue
            break

        safe_err = _sanitize_error(last_error)
        emit_fallback_log(
            run_id,
            f"Bright Data (proxy) failed on {domain} ({last_result}: {safe_err})",
            level="warn",
        )
        return FetchResult(
            url=url,
            ok=False,
            agent_result=last_result,
            strategy=strategy,
            attempts=max_attempts,
            http_status=last_status,
            upstream_status_code=last_status,
            service="brightdata_web_unlocker",
            error=safe_err,
            permanent_failure=False,
        )

    def _fetch_via_api(self, url: str, country: str, run_id: str) -> FetchResult:
        strategy = "tier2_fallback:brightdata_api"
        domain = domain_for_escalation(url)
        short_url = url[:140]
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.config.api_key or ''}",
        }
        payload: dict[str, Any] = {
            "zone": self.config.zone,
            "url": url,
            "format": "json",
        }
        if country:
            payload["country"] = country

        max_attempts = max(0, int(self.config.retries)) + 1
        last_error = "Bright Data API request failed"
        last_result = "service_error"
        last_http: int | None = None
        last_upstream: int | None = None

        emit_fallback_log(
            run_id,
            f"Bright Data (api, country={country or '-'}) fetching {short_url}",
            level="info",
        )

        for attempt in range(1, max_attempts + 1):
            t0 = time.monotonic()
            try:
                resp = self.session.post(
                    self.config.endpoint,
                    headers=headers,
                    json=payload,
                    timeout=self.config.timeout_seconds,
                )
            except requests.Timeout as exc:
                last_result = "timeout"
                last_error = _sanitize_error(str(exc))
                if attempt < max_attempts:
                    emit_fallback_log(
                        run_id,
                        f"Bright Data (api) attempt {attempt}/{max_attempts} failed on {domain} (timeout); retrying in {self.config.retry_backoff_seconds:.0f}s...",
                        level="warn",
                    )
                    self.sleep_fn(max(0.0, self.config.retry_backoff_seconds))
                    continue
                break
            except requests.RequestException as exc:
                last_result = "service_error"
                last_error = _sanitize_error(str(exc))
                if attempt < max_attempts:
                    emit_fallback_log(
                        run_id,
                        f"Bright Data (api) attempt {attempt}/{max_attempts} failed on {domain} ({last_error}); retrying in {self.config.retry_backoff_seconds:.0f}s...",
                        level="warn",
                    )
                    self.sleep_fn(max(0.0, self.config.retry_backoff_seconds))
                    continue
                break

            tat_ms = round((time.monotonic() - t0) * 1000.0, 2)
            http_status = int(resp.status_code)
            last_http = http_status

            if http_status in {401, 403}:
                emit_fallback_log(
                    run_id,
                    f"Bright Data (api) failed on {domain} (unauthorized: HTTP {http_status})",
                    level="warn",
                )
                return FetchResult(
                    url=url,
                    ok=False,
                    agent_result="unauthorized",
                    strategy=strategy,
                    attempts=attempt,
                    http_status=http_status,
                    service="brightdata_web_unlocker",
                    tat_ms=tat_ms,
                    error="Bright Data API authentication failed.",
                    permanent_failure=True,
                )

            if http_status in _TRANSIENT_RETRY_HTTP_CODES:
                last_result = "service_error"
                last_error = f"Bright Data API HTTP {http_status}"
                if attempt < max_attempts:
                    emit_fallback_log(
                        run_id,
                        f"Bright Data (api) attempt {attempt}/{max_attempts} failed on {domain} (HTTP {http_status}); retrying in {self.config.retry_backoff_seconds:.0f}s...",
                        level="warn",
                    )
                    self.sleep_fn(max(0.0, self.config.retry_backoff_seconds))
                    continue
                break

            upstream_status: int | None = http_status
            html = ""
            final_url = url
            if 200 <= http_status < 300:
                try:
                    data = resp.json()
                except (ValueError, json.JSONDecodeError):
                    data = None
                if isinstance(data, dict) and ("body" in data or "status_code" in data):
                    raw_sc = data.get("status_code")
                    if isinstance(raw_sc, int):
                        upstream_status = raw_sc
                    elif isinstance(raw_sc, str) and raw_sc.isdigit():
                        upstream_status = int(raw_sc)
                    html = str(data.get("body") or "")
                    if data.get("final_url"):
                        final_url = str(data["final_url"])
                else:
                    html = resp.text or ""
            else:
                last_result = "service_error"
                last_error = f"Bright Data API HTTP {http_status}"
                break

            last_upstream = upstream_status
            if upstream_status in {404, 410}:
                emit_fallback_log(
                    run_id,
                    f"Bright Data (api) failed on {domain} (not_found: HTTP {upstream_status})",
                    level="warn",
                )
                return FetchResult(
                    url=url,
                    ok=False,
                    agent_result="not_found",
                    strategy=strategy,
                    attempts=attempt,
                    http_status=http_status,
                    upstream_status_code=upstream_status,
                    final_url=final_url,
                    service="brightdata_web_unlocker",
                    tat_ms=tat_ms,
                    error=f"Upstream HTTP {upstream_status}",
                    permanent_failure=True,
                )

            soft_blocked, sb_reason = is_soft_blocked_html(html, upstream_status)
            if not soft_blocked:
                emit_fallback_log(
                    run_id,
                    f"Bright Data (api) succeeded on {domain} (HTTP {upstream_status}, {len(html):,} bytes, {tat_ms:.0f} ms, attempt {attempt}/{max_attempts})",
                    level="info",
                )
                return FetchResult(
                    url=url,
                    ok=True,
                    agent_result="success",
                    strategy=strategy,
                    attempts=attempt,
                    http_status=http_status,
                    upstream_status_code=upstream_status,
                    final_url=final_url,
                    service="brightdata_web_unlocker",
                    tat_ms=tat_ms,
                    content_length=len(html),
                    content_encoding="text",
                    html_content=html,
                )

            last_result = "blocked"
            last_error = f"soft_blocked:{sb_reason}"
            if attempt < max_attempts:
                emit_fallback_log(
                    run_id,
                    f"Bright Data (api) attempt {attempt}/{max_attempts} failed on {domain} ({last_error}); retrying in {self.config.retry_backoff_seconds:.0f}s...",
                    level="warn",
                )
                self.sleep_fn(max(0.0, self.config.retry_backoff_seconds))
                continue
            break

        safe_err = _sanitize_error(last_error)
        emit_fallback_log(
            run_id,
            f"Bright Data (api) failed on {domain} ({last_result}: {safe_err})",
            level="warn",
        )
        return FetchResult(
            url=url,
            ok=False,
            agent_result=last_result,
            strategy=strategy,
            attempts=max_attempts,
            http_status=last_http,
            upstream_status_code=last_upstream,
            service="brightdata_web_unlocker",
            error=safe_err,
            permanent_failure=False,
        )


@dataclass
class Tier2RunState:
    """Per-run sticky escalation and telemetry counters shared across all pipeline stages."""

    base_run_id: str
    provider: str = "none"
    mode: str | None = None
    escalated_domains: set[str] = field(default_factory=set)
    tier1_attempts: int = 0
    tier1_success: int = 0
    tier1_failures: int = 0
    tier2_attempts: int = 0
    tier2_success: int = 0
    tier2_failures: int = 0
    tier2_cap_skips: int = 0
    created_at: float = field(default_factory=time.time)


_REGISTRY_LOCK = threading.Lock()
_RUN_STATES: dict[str, Tier2RunState] = {}
_RUN_LOGGERS: dict[str, Callable[[str, str], None]] = {}


def register_fallback_logger(
    run_id: str,
    log_fn: Callable[[str, str], None],
) -> None:
    """Register a backend-only log sink (message, level) for a run_id."""
    base = normalize_base_run_id(run_id)
    with _REGISTRY_LOCK:
        if len(_RUN_LOGGERS) >= _MAX_REGISTRY_ENTRIES and base not in _RUN_LOGGERS:
            oldest_key = next(iter(_RUN_LOGGERS))
            _RUN_LOGGERS.pop(oldest_key, None)
        _RUN_LOGGERS[base] = log_fn


def emit_fallback_log(
    run_id: str,
    message: str,
    level: str = "info",
) -> None:
    """Emit a credential-sanitized fallback log line to the run's backend log sink."""
    safe_msg = _sanitize_error(message)
    norm_level = (level or "info").lower()
    if norm_level in {"warn", "warning", "error"}:
        logger.warning("%s", safe_msg)
    else:
        logger.info("%s", safe_msg)
    base = normalize_base_run_id(run_id)
    with _REGISTRY_LOCK:
        sink = _RUN_LOGGERS.get(base)
    if sink is not None:
        try:
            sink(safe_msg, "warn" if norm_level == "warning" else norm_level)
        except Exception:
            pass


def _get_or_create_locked(
    base_run_id: str,
    provider: str = "none",
    mode: str | None = None,
) -> Tier2RunState:
    state = _RUN_STATES.get(base_run_id)
    if state is None:
        if len(_RUN_STATES) >= _MAX_REGISTRY_ENTRIES:
            oldest_key = min(_RUN_STATES.items(), key=lambda kv: kv[1].created_at)[0]
            _RUN_STATES.pop(oldest_key, None)
        state = Tier2RunState(base_run_id=base_run_id, provider=provider, mode=mode)
        _RUN_STATES[base_run_id] = state
    else:
        if provider and provider != "none":
            state.provider = provider
        if mode:
            state.mode = mode
    return state


def get_run_state(
    run_id: str,
    provider: str = "none",
    mode: str | None = None,
) -> Tier2RunState:
    base = normalize_base_run_id(run_id)
    with _REGISTRY_LOCK:
        return _get_or_create_locked(base, provider=provider, mode=mode)


def is_domain_escalated(run_id: str, domain: str) -> bool:
    base = normalize_base_run_id(run_id)
    with _REGISTRY_LOCK:
        state = _RUN_STATES.get(base)
        return bool(state is not None and domain in state.escalated_domains)


def mark_domain_escalated(
    run_id: str,
    domain: str,
    provider: str,
    mode: str | None,
) -> bool:
    base = normalize_base_run_id(run_id)
    with _REGISTRY_LOCK:
        state = _get_or_create_locked(base, provider=provider, mode=mode)
        if domain in state.escalated_domains:
            return False
        state.escalated_domains.add(domain)
        return True


def try_reserve_tier2_slot(
    run_id: str,
    max_requests: int,
    provider: str,
    mode: str | None,
) -> bool:
    base = normalize_base_run_id(run_id)
    with _REGISTRY_LOCK:
        state = _get_or_create_locked(base, provider=provider, mode=mode)
        if state.tier2_attempts >= max_requests:
            state.tier2_cap_skips += 1
            return False
        state.tier2_attempts += 1
        return True


def record_tier1_result(run_id: str, ok: bool) -> None:
    base = normalize_base_run_id(run_id)
    with _REGISTRY_LOCK:
        state = _get_or_create_locked(base)
        state.tier1_attempts += 1
        if ok:
            state.tier1_success += 1
        else:
            state.tier1_failures += 1


def record_tier2_outcome(run_id: str, ok: bool) -> None:
    base = normalize_base_run_id(run_id)
    with _REGISTRY_LOCK:
        state = _get_or_create_locked(base)
        if ok:
            state.tier2_success += 1
        else:
            state.tier2_failures += 1


def _build_summary_dict(state: Tier2RunState) -> dict[str, Any]:
    accuracy = (
        round((state.tier2_success / state.tier2_attempts) * 100.0, 1)
        if state.tier2_attempts > 0
        else None
    )
    return {
        "run_id": state.base_run_id,
        "tier1_attempts": state.tier1_attempts,
        "tier1_success": state.tier1_success,
        "tier1_failures": state.tier1_failures,
        "tier2_provider": state.provider if state.tier2_attempts > 0 or state.escalated_domains else "none",
        "tier2_mode": state.mode,
        "tier2_escalated_domains": sorted(state.escalated_domains),
        "tier2_attempts": state.tier2_attempts,
        "tier2_success": state.tier2_success,
        "tier2_failures": state.tier2_failures,
        "tier2_cap_skips": state.tier2_cap_skips,
        "tier2_accuracy_pct": accuracy,
    }


def snapshot_fallback_summary(run_id: str) -> dict[str, Any] | None:
    base = normalize_base_run_id(run_id)
    with _REGISTRY_LOCK:
        state = _RUN_STATES.get(base)
        if state is None:
            return None
        return _build_summary_dict(state)


def write_fallback_summary(run_ctx: RunContext) -> Path | None:
    """Persist runs/<run_id>/fallback_summary.json, emit summary log, and free in-memory state."""
    base = normalize_base_run_id(run_ctx.run_id)
    with _REGISTRY_LOCK:
        state = _RUN_STATES.pop(base, None)
    try:
        if state is None or (state.tier1_attempts == 0 and state.tier2_attempts == 0):
            return None
        run_ctx.ensure_dirs()
        payload = _build_summary_dict(state)
        if state.tier2_attempts > 0 or state.escalated_domains:
            acc = payload["tier2_accuracy_pct"]
            emit_fallback_log(
                run_ctx.run_id,
                (
                    f"Tier 2 summary ({payload['tier2_provider']}/{payload['tier2_mode'] or 'auto'}): "
                    f"{payload['tier2_success']}/{payload['tier2_attempts']} succeeded "
                    f"({acc if acc is not None else 0}%), "
                    f"cap_skips={payload['tier2_cap_skips']}, "
                    f"escalated={payload['tier2_escalated_domains']}"
                ),
                level="info",
            )
        target = run_ctx.fallback_summary_path
        target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return target
    finally:
        with _REGISTRY_LOCK:
            _RUN_LOGGERS.pop(base, None)


def clear_all_run_states() -> None:
    """Clear process-wide sticky fallback state and log sinks (intended for test isolation)."""
    with _REGISTRY_LOCK:
        _RUN_STATES.clear()
        _RUN_LOGGERS.clear()
