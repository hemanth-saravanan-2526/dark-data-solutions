"""Stdlib ThreadingHTTPServer API & static HTML frontend host for Dark Data Solutions."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlparse

from darkdata_scraper.config import (
    PACKAGE_ROOT,
    LLMConfig,
    OrchestratorConfig,
    RunContext,
    load_app_config,
)
from darkdata_scraper.orchestrator.client import OrchestratorClient
from darkdata_scraper.security import validate_public_http_url
from darkdata_scraper.web.auth_store import AuthStore
from darkdata_scraper.web.email_service import EmailService
from darkdata_scraper.web.job_manager import RULES_DIR, JobManager, QuotaExceededError
from darkdata_scraper.web.sheets_sync import GoogleSheetsSyncService

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_INDEX_PATH = STATIC_DIR / "index.html"
STATIC_DIST_DIR = STATIC_DIR / "dist"
logger = logging.getLogger(__name__)
_MAX_POST_BODY_BYTES = 1 * 1024 * 1024
_LOGIN_RATE_LIMIT = 10
_LOGIN_IP_RATE_LIMIT = 30
_LOGIN_RATE_WINDOW_SECONDS = 900

_STATIC_MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".txt": "text/plain; charset=utf-8",
}

_LOGO_MIME_TYPES = {
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
}
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_ALLOWED_DOWNLOADS = {
    "extracted_products.csv": "text/csv; charset=utf-8",
    "extracted_products.jsonl": "application/x-ndjson; charset=utf-8",
    "pdp_urls.txt": "text/plain; charset=utf-8",
    "category_full_list.json": "application/json; charset=utf-8",
    "sampling_audit.json": "application/json; charset=utf-8",
    "extraction_qa_report.json": "application/json; charset=utf-8",
    "listing_filters.json": "application/json; charset=utf-8",
    "fetch_manifest.jsonl": "application/x-ndjson; charset=utf-8",
    "failed_urls.txt": "text/plain; charset=utf-8",
    "run_summary.json": "application/json; charset=utf-8",
    "dashboard_data.json": "application/json; charset=utf-8",
    "dark_data_dashboard.html": "text/html; charset=utf-8",
    "brand_approval_queue.csv": "text/csv; charset=utf-8",
}
_ALLOWED_WORKBOOKS = {
    "1_BEFORE_Product_Audit.xlsx",
    "2_BEFORE_Search_Audit.xlsx",
    "3_AFTER_Enriched.xlsx",
    "4_AFTER_Search_Simulated.xlsx",
}
_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                rows.append(obj)
        except json.JSONDecodeError:
            continue
    return rows


def _read_json(path: Path) -> Any:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def _list_runs(runs_root: Path) -> list[dict[str, Any]]:
    if not runs_root.exists():
        return []
    dirs = [d for d in runs_root.iterdir() if d.is_dir() and _RUN_ID_RE.match(d.name)]
    dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)

    runs: list[dict[str, Any]] = []
    for d in dirs:
        ctx = RunContext(run_id=d.name, runs_root=runs_root)
        summary = _read_json(ctx.run_summary_path)
        qa = _read_json(ctx.extraction_qa_path)
        manifest = _read_jsonl(ctx.fetch_manifest_path)
        sampled = _read_jsonl(ctx.sampled_meta_path)
        runs.append(
            {
                "run_id": d.name,
                "input_url": (summary or {}).get("input_url"),
                "sampled_count": len(sampled),
                "fetched_count": sum(1 for m in manifest if m.get("ok")),
                "extracted_count": (qa or {}).get("total_pages", 0),
                "has_csv": ctx.extracted_csv_path.exists(),
                "has_dashboard": ctx.dashboard_html_path.exists() and ctx.dashboard_data_path.exists(),
                "updated_at": datetime.fromtimestamp(d.stat().st_mtime, tz=timezone.utc).isoformat(),
            }
        )
    return runs


def _list_dashboards(
    runs_root: Path,
    allowed_run_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    if not runs_root.exists():
        return []
    dirs = [d for d in runs_root.iterdir() if d.is_dir() and _RUN_ID_RE.match(d.name)]
    if allowed_run_ids is not None:
        dirs = [d for d in dirs if d.name in allowed_run_ids]
    dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)

    dashboards: list[dict[str, Any]] = []
    for d in dirs:
        ctx = RunContext(run_id=d.name, runs_root=runs_root)
        if not ctx.dashboard_data_path.exists():
            continue
        data = _read_json(ctx.dashboard_data_path)
        if not isinstance(data, dict):
            continue
        meta = data.get("meta") or {}
        metrics = data.get("summary_metrics") or {}
        kpi1 = metrics.get("kpi1") or {}
        pilot_lift = metrics.get("pilot_lift") or {}
        search_all = ((metrics.get("search") or {}).get("all")) or {}
        queue = data.get("brand_approval_queue") or []

        dashboards.append(
            {
                "run_id": d.name,
                "retailer_name": meta.get("retailer_name") or d.name,
                "domain": meta.get("domain") or "",
                "category_name": meta.get("category_name") or "",
                "input_url": meta.get("input_url") or "",
                "retailer_logo_url": f"./api/runs/{d.name}/logo",
                "has_cached_logo": ctx.find_retailer_logo() is not None,
                "captured_date": meta.get("captured_date") or "",
                "generated_at": meta.get("generated_at") or datetime.fromtimestamp(d.stat().st_mtime, tz=timezone.utc).isoformat(),
                "sample_size": meta.get("sample_size") or len(data.get("products") or []),
                "total_catalog_products": meta.get("total_catalog_products") or 0,
                "search_mode": meta.get("search_mode") or "simulated",
                "kpi1_today_pct": kpi1.get("today_pct", 0),
                "kpi1_after_pct": kpi1.get("after_pct", 0),
                "pilot_found_today": pilot_lift.get("found_today", 0),
                "pilot_found_after": pilot_lift.get("found_after", 0),
                "pilot_total_pairs": pilot_lift.get("total_pairs", 0),
                "search_not_matching_pct": search_all.get("not_matching_pct", 0),
                "approval_queue_count": len(queue),
                "issues_total": metrics.get("issues_total", 0),
            }
        )
    return dashboards


def _load_run_detail(runs_root: Path, run_id: str) -> dict[str, Any] | None:
    if not _RUN_ID_RE.match(run_id):
        return None
    ctx = RunContext(run_id=run_id, runs_root=runs_root)
    if not ctx.run_dir.exists():
        return None

    failed_urls = []
    if ctx.failed_urls_path.exists():
        failed_urls = [
            u.strip()
            for u in ctx.failed_urls_path.read_text(encoding="utf-8").splitlines()
            if u.strip() and not u.strip().startswith("#")
        ]

    return {
        "run_id": run_id,
        "summary": _read_json(ctx.run_summary_path),
        "listing_filters": _read_json(ctx.listing_filters_path) or [],
        "sampled_meta": _read_jsonl(ctx.sampled_meta_path),
        "fetch_manifest": _read_jsonl(ctx.fetch_manifest_path),
        "failed_urls": failed_urls,
        "qa_report": _read_json(ctx.extraction_qa_path),
        "products": _read_jsonl(ctx.extracted_jsonl_path),
    }


def _json_response(
    status: int,
    data: Any,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, str, bytes, dict[str, str]]:
    return (
        status,
        "application/json; charset=utf-8",
        json.dumps(data, ensure_ascii=False).encode("utf-8"),
        dict(extra_headers or {}),
    )


_SESSION_COOKIE_NAME = "dds_session"
_SESSION_MAX_AGE = 7 * 24 * 3600
_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
_SIGNUP_RATE_LIMIT = 5
_SIGNUP_RATE_WINDOW_SECONDS = 3600
_BLOCKED_PERSONAL_EMAIL_DOMAINS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "yahoo.com",
        "yahoo.co.uk",
        "yahoo.co.in",
        "yahoo.ca",
        "yahoo.fr",
        "yahoo.de",
        "ymail.com",
        "rocketmail.com",
        "outlook.com",
        "hotmail.com",
        "hotmail.co.uk",
        "live.com",
        "msn.com",
        "icloud.com",
        "me.com",
        "mac.com",
        "aol.com",
        "proton.me",
        "protonmail.com",
        "zoho.com",
        "gmx.com",
        "gmx.net",
        "mail.com",
        "rediffmail.com",
        "inbox.com",
        "fastmail.com",
    }
)


def _is_self_signup_enabled() -> bool:
    val = (os.environ.get("ENABLE_SELF_SIGNUP") or "true").strip().lower()
    return val not in {"false", "0", "no", "off"}


def _is_personal_email_domain(email: str) -> bool:
    cleaned = (email or "").strip().lower()
    if "@" not in cleaned:
        return False
    domain = cleaned.rsplit("@", 1)[1]
    if domain in _BLOCKED_PERSONAL_EMAIL_DOMAINS:
        return True
    return domain.startswith(("yahoo.", "hotmail."))


def _trusted_proxy_ips() -> set[str]:
    ips = {"127.0.0.1", "::1", "localhost"}
    raw = (os.environ.get("TRUSTED_PROXY_IPS") or "").strip()
    if raw:
        ips.update(tok.strip() for tok in raw.split(",") if tok.strip())
    return ips


def _extract_client_ip(headers: dict[str, str] | None, fallback_ip: str = "local") -> str:
    remote = (fallback_ip or "local").strip() or "local"
    if headers and remote in _trusted_proxy_ips():
        for k, v in headers.items():
            if k.lower() == "x-forwarded-for" and v:
                first = v.split(",")[0].strip()
                if first:
                    return first
    return remote


def _format_email_sent_stamp() -> str:
    return datetime.now(timezone.utc).strftime("Sent · %d %b %Y %H:%M UTC")


def _allowed_portal_hosts() -> set[str]:
    raw = (os.environ.get("ALLOWED_PORTAL_HOSTS") or "").strip()
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


def _resolve_portal_url(headers: dict[str, str] | None, configured_url: str = "") -> str:
    if configured_url and configured_url.strip():
        return configured_url.strip().rstrip("/")
    if not headers:
        return ""
    lowered = {k.lower(): v for k, v in headers.items() if v}
    host = (lowered.get("host") or "").strip()
    if not host:
        return ""
    host_only = host.split(":", 1)[0].strip().lower()
    allowed = _allowed_portal_hosts()
    if host_only in {"127.0.0.1", "localhost"}:
        return f"http://{host}".rstrip("/")
    if host_only in allowed:
        return f"https://{host}".rstrip("/")
    return ""


def _is_https_request(headers: dict[str, str] | None, portal_public_url: str = "") -> bool:
    if portal_public_url and portal_public_url.strip().lower().startswith("https://"):
        return True
    if headers:
        for k, v in headers.items():
            if k.lower() == "x-forwarded-proto" and (v or "").split(",")[0].strip().lower() == "https":
                return True
    return False


def _extract_session_token(headers: dict[str, str] | None) -> str | None:
    if not headers:
        return None
    cookie_header = ""
    for k, v in headers.items():
        if k.lower() == "cookie":
            cookie_header = v
            break
    if not cookie_header:
        return None
    jar = SimpleCookie()
    try:
        jar.load(cookie_header)
    except Exception:
        return None
    morsel = jar.get(_SESSION_COOKIE_NAME)
    return morsel.value if morsel else None


def _session_cookie_header(
    token: str,
    max_age: int = _SESSION_MAX_AGE,
    *,
    secure: bool = False,
) -> str:
    suffix = "; Secure" if secure else ""
    return (
        f"{_SESSION_COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}{suffix}"
    )


class WebApp:
    """Transport-agnostic request router for the Scraping Console UI & API."""

    def __init__(
        self,
        runs_root: Path,
        fixtures_dir: Path | None = None,
        *,
        auth_db_path: Path | None = None,
        require_auth: bool = False,
        start_sheets_worker: bool = False,
    ) -> None:
        self.runs_root = runs_root.resolve()
        self.fixtures_dir = fixtures_dir
        self.require_auth = require_auth
        if auth_db_path is not None:
            resolved_db = auth_db_path
        elif self.runs_root == (Path.cwd() / "runs").resolve() and os.environ.get("AUTH_DB_PATH"):
            resolved_db = Path(os.environ["AUTH_DB_PATH"])
        else:
            resolved_db = self.runs_root.parent / "data" / "portal.db"
        self.auth_store = AuthStore(
            db_path=resolved_db,
            require_admin_password=require_auth,
        )
        self.sheets_sync = GoogleSheetsSyncService(self.auth_store)
        self.email_service = EmailService(sheets_client=self.sheets_sync.client)
        if start_sheets_worker:
            self.sheets_sync.start_background_worker()
        self.job_manager = JobManager(
            runs_root=self.runs_root,
            fixtures_dir=fixtures_dir,
            auth_store=self.auth_store,
        )
        self._signup_lock = threading.Lock()
        self._signup_attempts: dict[str, list[float]] = {}
        self._login_lock = threading.Lock()
        self._login_attempts: dict[str, list[float]] = {}
        self._bg_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="portal-bg")
        self._bg_futures_lock = threading.Lock()
        self._bg_futures: set[Future[Any]] = set()

    def _submit_background(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Future[Any]:
        fut = self._bg_executor.submit(fn, *args, **kwargs)
        with self._bg_futures_lock:
            self._bg_futures.add(fut)
        fut.add_done_callback(lambda done: self._discard_future(done))
        return fut

    def _discard_future(self, fut: Future[Any]) -> None:
        with self._bg_futures_lock:
            self._bg_futures.discard(fut)

    def wait_for_background_tasks(self, timeout: float = 10.0) -> None:
        """Block until queued async portal tasks (signup email/sheet sync) finish."""
        with self._bg_futures_lock:
            pending = list(self._bg_futures)
        if pending:
            wait(pending, timeout=timeout)

    def _send_credentials_email_and_record(
        self,
        *,
        user_id: str,
        to_email: str,
        plain_password: str,
        portal_url: str,
        full_name: str = "",
    ) -> tuple[bool, str | None, str | None]:
        if not to_email:
            return False, "User does not have an email address on file.", None
        if not self.email_service.configured:
            return False, "Automated email is not configured (.env SMTP settings missing).", None
        sent, email_err = self.email_service.send_login_credentials(
            to_email=to_email,
            user_id=user_id,
            password=plain_password,
            portal_url=portal_url,
            full_name=full_name,
        )
        self.auth_store.record_email_delivery(user_id, sent=sent, error=email_err)
        sheet_label = _format_email_sent_stamp() if sent else "Failed"
        return sent, email_err, sheet_label

    def _check_signup_rate_limit(self, client_ip: str) -> bool:
        now = time.monotonic()
        cutoff = now - _SIGNUP_RATE_WINDOW_SECONDS
        with self._signup_lock:
            recent = [ts for ts in self._signup_attempts.get(client_ip, []) if ts > cutoff]
            if len(recent) >= _SIGNUP_RATE_LIMIT:
                self._signup_attempts[client_ip] = recent
                return False
            recent.append(now)
            self._signup_attempts[client_ip] = recent
            return True

    def _is_login_rate_limited(self, client_ip: str, user_id: str) -> bool:
        now = time.monotonic()
        cutoff = now - _LOGIN_RATE_WINDOW_SECONDS
        user_key = f"u:{client_ip}:{user_id.lower()}"
        ip_key = f"ip:{client_ip}"
        with self._login_lock:
            u_recent = [ts for ts in self._login_attempts.get(user_key, []) if ts > cutoff]
            i_recent = [ts for ts in self._login_attempts.get(ip_key, []) if ts > cutoff]
            self._login_attempts[user_key] = u_recent
            self._login_attempts[ip_key] = i_recent
            return len(u_recent) >= _LOGIN_RATE_LIMIT or len(i_recent) >= _LOGIN_IP_RATE_LIMIT

    def _record_login_failure(self, client_ip: str, user_id: str) -> None:
        now = time.monotonic()
        cutoff = now - _LOGIN_RATE_WINDOW_SECONDS
        user_key = f"u:{client_ip}:{user_id.lower()}"
        ip_key = f"ip:{client_ip}"
        with self._login_lock:
            u_recent = [ts for ts in self._login_attempts.get(user_key, []) if ts > cutoff]
            i_recent = [ts for ts in self._login_attempts.get(ip_key, []) if ts > cutoff]
            u_recent.append(now)
            i_recent.append(now)
            self._login_attempts[user_key] = u_recent
            self._login_attempts[ip_key] = i_recent

    def _clear_login_failures(self, client_ip: str, user_id: str) -> None:
        user_key = f"u:{client_ip}:{user_id.lower()}"
        with self._login_lock:
            self._login_attempts.pop(user_key, None)

    def _current_user(self, headers: dict[str, str] | None) -> dict[str, Any] | None:
        token = _extract_session_token(headers)
        if not token:
            return None
        return self.auth_store.get_user_by_session(token)

    def _require_user(
        self,
        headers: dict[str, str] | None,
        *,
        admin_only: bool = False,
    ) -> tuple[dict[str, Any] | None, tuple[int, str, bytes, dict[str, str]] | None]:
        user = self._current_user(headers)
        if not self.require_auth and user is None:
            if admin_only:
                # Backward-compatible unit-test mode without require_auth
                return {"user_id": "admin", "role": "admin", "can_run": True}, None
            return None, None
        if user is None:
            return None, _json_response(
                HTTPStatus.UNAUTHORIZED,
                {"error": "Authentication required.", "code": "AUTH_REQUIRED"},
            )
        if admin_only and user["role"] != "admin":
            return None, _json_response(
                HTTPStatus.FORBIDDEN,
                {"error": "Admin access is required for this resource.", "code": "ADMIN_REQUIRED"},
            )
        return user, None

    def _can_access_run(self, run_id: str, user: dict[str, Any] | None) -> bool:
        if user is None:
            return not self.require_auth
        if user["role"] == "admin":
            return True
        return self.auth_store.is_run_owner(run_id, user["user_id"])

    def _serve_frontend_path(self, path: str) -> tuple[int, str, bytes, dict[str, str]] | None:
        dist_index = STATIC_DIST_DIR / "index.html"
        if path in {"/", "/index.html"}:
            if dist_index.exists():
                return (HTTPStatus.OK, "text/html; charset=utf-8", dist_index.read_bytes(), {})
            if STATIC_INDEX_PATH.exists():
                return (HTTPStatus.OK, "text/html; charset=utf-8", STATIC_INDEX_PATH.read_bytes(), {})
            return _json_response(HTTPStatus.NOT_FOUND, {"error": "Frontend HTML not found"})

        if not path.startswith("/api/") and STATIC_DIST_DIR.exists():
            rel = unquote(path).lstrip("/")
            if rel:
                candidate = (STATIC_DIST_DIR / rel).resolve()
                if candidate.is_relative_to(STATIC_DIST_DIR.resolve()) and candidate.is_file():
                    mime = _STATIC_MIME_TYPES.get(candidate.suffix.lower(), "application/octet-stream")
                    return (HTTPStatus.OK, mime, candidate.read_bytes(), {})
            if "." not in Path(path).name and dist_index.exists():
                return (HTTPStatus.OK, "text/html; charset=utf-8", dist_index.read_bytes(), {})
        return None

    def handle_get(
        self,
        raw_path: str,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str, bytes, dict[str, str]]:
        path = urlparse(raw_path).path

        if path in {"/", "/index.html"}:
            served = self._serve_frontend_path(path)
            if served is not None:
                return served

        if path == "/api/auth/me":
            user = self._current_user(headers)
            return _json_response(
                HTTPStatus.OK,
                {
                    "authenticated": user is not None,
                    "auth_required": self.require_auth,
                    "user": user,
                    "support_contact_email": (os.environ.get("SUPPORT_CONTACT_EMAIL") or "").strip(),
                    "self_signup_enabled": _is_self_signup_enabled(),
                },
            )

        if path == "/api/health":
            if self.require_auth:
                caller = self._current_user(headers)
                if caller is None or caller["role"] != "admin":
                    return _json_response(HTTPStatus.OK, {"ok": True})
            orch_cfg = OrchestratorConfig(health_timeout_seconds=2.5)
            orch_status: dict[str, Any] = {
                "ok": False,
                "base_url": orch_cfg.base_url,
                "api_key_configured": bool(orch_cfg.api_key),
            }
            try:
                health = OrchestratorClient(orch_cfg).health_check()
                orch_status.update(health.model_dump())
            except Exception as exc:
                logger.warning("Health check failed: %s", exc)
                orch_status["error"] = f"Health check failed ({type(exc).__name__})"
            llm_cfg = LLMConfig()
            llm_status = {
                "configured": llm_cfg.configured,
                "model": llm_cfg.model,
                "auto_synthesize": llm_cfg.auto_synthesize,
            }
            return _json_response(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "orchestrator": orch_status,
                    "llm": llm_status,
                    "pipeline": load_app_config().model_dump(),
                },
            )

        if path == "/api/rules":
            _, err = self._require_user(headers)
            if err is not None:
                return err
            rules = sorted(p.name for p in RULES_DIR.glob("*.yaml")) if RULES_DIR.exists() else []
            return _json_response(HTTPStatus.OK, {"rules": rules})

        if path == "/api/admin/overview":
            _, err = self._require_user(headers, admin_only=True)
            if err is not None:
                return err
            overview = self.auth_store.get_admin_overview(self.runs_root)
            overview["sheets"] = self.sheets_sync.get_status()
            overview["email"] = self.email_service.get_status()
            return _json_response(HTTPStatus.OK, overview)

        if path == "/api/admin/users":
            _, err = self._require_user(headers, admin_only=True)
            if err is not None:
                return err
            return _json_response(
                HTTPStatus.OK,
                {
                    "users": self.auth_store.list_users(),
                    "sheets": self.sheets_sync.get_status(),
                    "email": self.email_service.get_status(),
                },
            )

        if path == "/api/admin/runs":
            _, err = self._require_user(headers, admin_only=True)
            if err is not None:
                return err
            return _json_response(HTTPStatus.OK, {"runs": self.auth_store.list_all_runs(self.runs_root)})

        if path == "/api/admin/delivery-queue":
            _, err = self._require_user(headers, admin_only=True)
            if err is not None:
                return err
            return _json_response(
                HTTPStatus.OK,
                {"items": self.auth_store.list_delivery_queue(self.runs_root)},
            )

        if path == "/api/runs":
            _, err = self._require_user(headers, admin_only=True)
            if err is not None:
                return err
            return _json_response(HTTPStatus.OK, {"runs": _list_runs(self.runs_root)})

        if path == "/api/dashboards":
            user, err = self._require_user(headers)
            if err is not None:
                return err
            allowed_ids: set[str] | None = None
            if user is not None and user["role"] != "admin":
                allowed_ids = self.auth_store.get_owned_run_ids(user["user_id"])
            return _json_response(
                HTTPStatus.OK,
                {"dashboards": _list_dashboards(self.runs_root, allowed_run_ids=allowed_ids)},
            )

        if path.startswith("/api/jobs/"):
            user, err = self._require_user(headers)
            if err is not None:
                return err
            job_id = unquote(path[len("/api/jobs/") :]).strip("/")
            job = self.job_manager.get_job(job_id)
            if job is None:
                return _json_response(HTTPStatus.NOT_FOUND, {"error": "Job not found"})
            if user is not None and user["role"] != "admin":
                if job.owner_user_id and job.owner_user_id != user["user_id"]:
                    return _json_response(HTTPStatus.FORBIDDEN, {"error": "Access denied to this job"})
                if not job.owner_user_id and not self.auth_store.is_run_owner(job.run_id, user["user_id"]):
                    return _json_response(HTTPStatus.FORBIDDEN, {"error": "Access denied to this job"})
            return _json_response(HTTPStatus.OK, job.model_dump())

        parts = [unquote(p) for p in path.strip("/").split("/") if p]
        if len(parts) == 5 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "download":
            user, err = self._require_user(headers)
            if err is not None:
                return err
            run_id, filename = parts[2], parts[4]
            if not _RUN_ID_RE.match(run_id) or filename not in _ALLOWED_DOWNLOADS:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id or file"})
            if not self._can_access_run(run_id, user):
                return _json_response(HTTPStatus.FORBIDDEN, {"error": "Access denied to this report"})
            target = (self.runs_root / run_id / filename).resolve()
            if not target.is_relative_to(self.runs_root) or not target.exists():
                return _json_response(HTTPStatus.NOT_FOUND, {"error": "File not found"})
            return (
                HTTPStatus.OK,
                _ALLOWED_DOWNLOADS[filename],
                target.read_bytes(),
                {"Content-Disposition": f'attachment; filename="{filename}"'},
            )

        if len(parts) == 6 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "download" and parts[4] == "workbooks":
            user, err = self._require_user(headers)
            if err is not None:
                return err
            run_id, wb_name = parts[2], parts[5]
            if not _RUN_ID_RE.match(run_id) or wb_name not in _ALLOWED_WORKBOOKS:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id or workbook"})
            if not self._can_access_run(run_id, user):
                return _json_response(HTTPStatus.FORBIDDEN, {"error": "Access denied to this workbook"})
            target = (self.runs_root / run_id / "workbooks" / wb_name).resolve()
            if not target.is_relative_to(self.runs_root) or not target.exists():
                return _json_response(HTTPStatus.NOT_FOUND, {"error": "Workbook not found"})
            return (
                HTTPStatus.OK,
                _XLSX_MIME,
                target.read_bytes(),
                {"Content-Disposition": f'attachment; filename="{wb_name}"'},
            )

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "logo":
            user, err = self._require_user(headers)
            if err is not None:
                return err
            run_id = parts[2]
            if not _RUN_ID_RE.match(run_id):
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id"})
            if not self._can_access_run(run_id, user):
                return _json_response(HTTPStatus.FORBIDDEN, {"error": "Access denied"})
            ctx = RunContext(run_id=run_id, runs_root=self.runs_root)
            if not ctx.run_dir.exists():
                return _json_response(HTTPStatus.NOT_FOUND, {"error": "Run not found"})
            logo_path = ctx.find_retailer_logo()
            if logo_path is None:
                from darkdata_scraper.phase2.logo_extractor import extract_and_cache_retailer_logo

                input_url = ""
                if ctx.dashboard_data_path.exists():
                    dd = _read_json(ctx.dashboard_data_path)
                    if isinstance(dd, dict):
                        input_url = str((dd.get("meta") or {}).get("input_url") or "")
                if not input_url and ctx.run_summary_path.exists():
                    rs = _read_json(ctx.run_summary_path)
                    if isinstance(rs, dict):
                        input_url = str(rs.get("input_url") or "")
                logo_path = extract_and_cache_retailer_logo(
                    ctx,
                    input_url=input_url,
                    allow_network=(self.fixtures_dir is None or "example.com" not in input_url),
                )
            if logo_path is None or not logo_path.exists():
                return _json_response(HTTPStatus.NOT_FOUND, {"error": "Retailer logo not available"})
            mime = _LOGO_MIME_TYPES.get(logo_path.suffix.lower(), "application/octet-stream")
            logo_headers = {
                "Cache-Control": "public, max-age=3600",
                "X-Content-Type-Options": "nosniff",
            }
            if mime == "image/svg+xml":
                logo_headers["Content-Security-Policy"] = "sandbox; default-src 'none'"
            return (HTTPStatus.OK, mime, logo_path.read_bytes(), logo_headers)

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "dashboard-data":
            user, err = self._require_user(headers)
            if err is not None:
                return err
            run_id = parts[2]
            if not _RUN_ID_RE.match(run_id):
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id"})
            if not self._can_access_run(run_id, user):
                return _json_response(HTTPStatus.FORBIDDEN, {"error": "Access denied to this dashboard"})
            ctx = RunContext(run_id=run_id, runs_root=self.runs_root)
            if not ctx.dashboard_data_path.exists():
                return _json_response(HTTPStatus.NOT_FOUND, {"error": "Phase 2 dashboard_data.json not generated yet"})
            data = _read_json(ctx.dashboard_data_path)
            if isinstance(data, dict):
                from darkdata_scraper.phase2.translator import detect_dataset_language

                meta = data.setdefault("meta", {})
                if isinstance(meta, dict):
                    meta.pop("model_used", None)
                    if not meta.get("retailer_logo_url"):
                        meta["retailer_logo_url"] = f"./api/runs/{run_id}/logo"
                    if not meta.get("detected_language"):
                        d_code, d_name = detect_dataset_language(data)
                        meta["detected_language"] = d_code
                        meta["detected_language_name"] = d_name
                    meta["has_english_translation"] = ctx.dashboard_data_en_path.exists()
                from darkdata_scraper.phase2.dashboard_renderer import sanitize_client_payload

                return _json_response(HTTPStatus.OK, sanitize_client_payload(data))
            return (
                HTTPStatus.OK,
                "application/json; charset=utf-8",
                ctx.dashboard_data_path.read_bytes(),
                {},
            )

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "dashboard.html":
            user, err = self._require_user(headers)
            if err is not None:
                return err
            run_id = parts[2]
            if not _RUN_ID_RE.match(run_id):
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id"})
            if not self._can_access_run(run_id, user):
                return _json_response(HTTPStatus.FORBIDDEN, {"error": "Access denied to this dashboard"})
            ctx = RunContext(run_id=run_id, runs_root=self.runs_root)
            if not ctx.dashboard_html_path.exists():
                return _json_response(HTTPStatus.NOT_FOUND, {"error": "Phase 2 dashboard HTML not generated yet"})
            download_name = f"{run_id}_dark_data_dashboard.html"
            if ctx.dashboard_data_path.exists():
                dd = _read_json(ctx.dashboard_data_path)
                if isinstance(dd, dict) and isinstance(dd.get("meta"), dict):
                    meta_dd = dd["meta"]
                    if meta_dd.get("export_filename"):
                        download_name = str(meta_dd["export_filename"])
                    elif meta_dd.get("retailer_name") or meta_dd.get("category_name"):
                        from darkdata_scraper.phase2.dashboard_renderer import build_client_dashboard_filename

                        download_name = build_client_dashboard_filename(
                            str(meta_dd.get("retailer_name") or ""),
                            str(meta_dd.get("category_name") or ""),
                        )
            extra_headers = (
                {"Content-Disposition": f'attachment; filename="{download_name}"'}
                if "download=1" in (urlparse(raw_path).query or "")
                else {}
            )
            return (
                HTTPStatus.OK,
                "text/html; charset=utf-8",
                ctx.dashboard_html_path.read_bytes(),
                extra_headers,
            )

        if len(parts) == 3 and parts[0] == "api" and parts[1] == "runs":
            user, err = self._require_user(headers)
            if err is not None:
                return err
            if not self._can_access_run(parts[2], user):
                return _json_response(HTTPStatus.FORBIDDEN, {"error": "Access denied to this run"})
            detail = _load_run_detail(self.runs_root, parts[2])
            if detail is None:
                return _json_response(HTTPStatus.NOT_FOUND, {"error": "Run not found"})
            return _json_response(HTTPStatus.OK, detail)

        served = self._serve_frontend_path(path)
        if served is not None:
            return served

        return _json_response(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

    def handle_post(
        self,
        raw_path: str,
        raw_body: bytes,
        headers: dict[str, str] | None = None,
        client_ip: str = "local",
    ) -> tuple[int, str, bytes, dict[str, str]]:
        path = urlparse(raw_path).path
        parts = [unquote(p) for p in path.strip("/").split("/") if p]

        try:
            body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            if not isinstance(body, dict):
                raise ValueError("JSON body must be an object")
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

        if path == "/api/auth/login":
            uid = str(body.get("user_id") or "").strip()
            pw = str(body.get("password") or "")
            resolved_ip = _extract_client_ip(headers, client_ip)
            if self._is_login_rate_limited(resolved_ip, uid):
                return _json_response(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    {
                        "error": "Too many failed login attempts. Please wait a few minutes and try again.",
                        "code": "RATE_LIMITED",
                    },
                )
            res = self.auth_store.authenticate(uid, pw)
            if res is None:
                self._record_login_failure(resolved_ip, uid)
                return _json_response(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "Invalid User ID or password."},
                )
            self._clear_login_failures(resolved_ip, uid)
            user_dict, token = res
            is_https = _is_https_request(headers, self.email_service.config.portal_public_url)
            return _json_response(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "user": user_dict,
                    "support_contact_email": (os.environ.get("SUPPORT_CONTACT_EMAIL") or "").strip(),
                },
                extra_headers={"Set-Cookie": _session_cookie_header(token, secure=is_https)},
            )

        if path == "/api/auth/logout":
            token = _extract_session_token(headers)
            self.auth_store.logout_session(token)
            is_https = _is_https_request(headers, self.email_service.config.portal_public_url)
            return _json_response(
                HTTPStatus.OK,
                {"ok": True},
                extra_headers={"Set-Cookie": _session_cookie_header("", max_age=0, secure=is_https)},
            )

        if path == "/api/auth/signup":
            if not _is_self_signup_enabled():
                return _json_response(
                    HTTPStatus.FORBIDDEN,
                    {"error": "Self-service sign-up is currently disabled.", "code": "SIGNUP_DISABLED"},
                )
            honeypot = str(body.get("website_confirm") or "").strip()
            submitted_email = str(body.get("email") or "").strip()
            if honeypot:
                return _json_response(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "email": submitted_email,
                        "message": "Thank you for signing up. You will receive an email containing your login details shortly.",
                    },
                )
            resolved_ip = _extract_client_ip(headers, client_ip)
            if not self._check_signup_rate_limit(resolved_ip):
                return _json_response(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    {
                        "error": "Too many sign-up attempts from this network. Please try again later.",
                        "code": "RATE_LIMITED",
                    },
                )
            if not _EMAIL_RE.match(submitted_email):
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Please enter a valid official email address."},
                )
            if _is_personal_email_domain(submitted_email):
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {
                        "error": (
                            "Please use your official company email address. "
                            "Personal email providers like Gmail or Yahoo aren't accepted."
                        ),
                        "code": "PERSONAL_EMAIL_NOT_ALLOWED",
                    },
                )

            if self.auth_store.find_user_by_email(submitted_email) is not None:
                return _json_response(
                    HTTPStatus.CONFLICT,
                    {
                        "error": "An account with this email already exists. Please sign in or contact our team if you need your login details.",
                        "code": "EMAIL_EXISTS",
                    },
                )

            try:
                user_dict, plain_pw = self.auth_store.create_user(
                    company_website="",
                    email=submitted_email,
                    full_name=str(body.get("full_name") or "").strip(),
                    special_access=False,
                    source="self_signup",
                    sheet_sync_pending=True,
                )
            except ValueError as exc:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

            portal_url = _resolve_portal_url(headers, self.email_service.config.portal_public_url)

            def _complete_signup_delivery() -> None:
                email_label: str | None = None
                if self.email_service.configured:
                    _, _, email_label = self._send_credentials_email_and_record(
                        user_id=user_dict["user_id"],
                        to_email=submitted_email,
                        plain_password=plain_pw,
                        portal_url=portal_url,
                        full_name=user_dict.get("full_name") or "",
                    )
                self.sheets_sync.push_user_to_sheet(
                    user_dict,
                    plain_password=plain_pw,
                    email_sent_label=email_label,
                )

            self._submit_background(_complete_signup_delivery)
            return _json_response(
                HTTPStatus.CREATED,
                {
                    "ok": True,
                    "email": submitted_email,
                    "message": (
                        f"Thank you for signing up. You will receive an email at {submitted_email} "
                        "containing your login details shortly."
                    ),
                },
            )

        if path == "/api/admin/users":
            _, err = self._require_user(headers, admin_only=True)
            if err is not None:
                return err
            admin_email = str(body.get("email") or "").strip()
            admin_uid = str(body.get("user_id") or "").strip() or None
            if not admin_email and not admin_uid:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Please enter a valid email address."},
                )
            if admin_email and not _EMAIL_RE.match(admin_email):
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Please enter a valid email address."},
                )
            try:
                user_dict, plain_pw = self.auth_store.create_user(
                    user_id=admin_uid,
                    company_website=str(body.get("company_website") or ""),
                    email=admin_email,
                    full_name=str(body.get("full_name") or ""),
                    password=str(body.get("password") or "").strip() or None,
                    special_access=bool(body.get("special_access", False)),
                    source="admin_portal",
                )
            except ValueError as exc:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

            want_email = bool(body.get("send_email", False))
            email_sent = False
            email_err: str | None = None
            email_label: str | None = None
            if want_email:
                portal_url = _resolve_portal_url(headers, self.email_service.config.portal_public_url)
                email_sent, email_err, email_label = self._send_credentials_email_and_record(
                    user_id=user_dict["user_id"],
                    to_email=admin_email,
                    plain_password=plain_pw,
                    portal_url=portal_url,
                    full_name=user_dict.get("full_name") or "",
                )

            synced, sync_err = self.sheets_sync.push_user_to_sheet(
                user_dict,
                plain_password=plain_pw,
                email_sent_label=email_label,
            )
            refreshed = self.auth_store.get_user(user_dict["user_id"]) or user_dict
            return _json_response(
                HTTPStatus.CREATED,
                {
                    "ok": True,
                    "user": refreshed,
                    "generated_password": plain_pw,
                    "sheet_synced": synced,
                    "sheet_error": sync_err,
                    "email_sent": email_sent,
                    "email_error": email_err,
                },
            )

        if len(parts) == 5 and parts[0] == "api" and parts[1] == "admin" and parts[2] == "users":
            _, err = self._require_user(headers, admin_only=True)
            if err is not None:
                return err
            target_uid, action = parts[3], parts[4]
            if action == "update":
                try:
                    updated = self.auth_store.update_user(
                        target_uid,
                        special_access=body.get("special_access") if "special_access" in body else None,
                        is_active=body.get("is_active") if "is_active" in body else None,
                        company_website=body.get("company_website") if "company_website" in body else None,
                        email=body.get("email") if "email" in body else None,
                        full_name=body.get("full_name") if "full_name" in body else None,
                    )
                except KeyError as exc:
                    return _json_response(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                except ValueError as exc:
                    return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                synced, sync_err = self.sheets_sync.push_user_to_sheet(updated)
                refreshed = self.auth_store.get_user(target_uid) or updated
                return _json_response(
                    HTTPStatus.OK,
                    {"ok": True, "user": refreshed, "sheet_synced": synced, "sheet_error": sync_err},
                )
            if action == "grant-run":
                try:
                    updated = self.auth_store.grant_extra_run(target_uid, extra=int(body.get("extra") or 1))
                except KeyError as exc:
                    return _json_response(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return _json_response(HTTPStatus.OK, {"ok": True, "user": updated})
            if action == "reset-password":
                try:
                    updated, plain_pw = self.auth_store.reset_password(
                        target_uid, new_password=body.get("password")
                    )
                except KeyError as exc:
                    return _json_response(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                except ValueError as exc:
                    return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                want_email = bool(body.get("send_email", False))
                email_sent = False
                email_err: str | None = None
                email_label: str | None = None
                if want_email:
                    portal_url = _resolve_portal_url(headers, self.email_service.config.portal_public_url)
                    email_sent, email_err, email_label = self._send_credentials_email_and_record(
                        user_id=updated["user_id"],
                        to_email=updated.get("email") or "",
                        plain_password=plain_pw,
                        portal_url=portal_url,
                        full_name=updated.get("full_name") or "",
                    )
                synced, sync_err = self.sheets_sync.push_user_to_sheet(
                    updated,
                    plain_password=plain_pw,
                    email_sent_label=email_label,
                )
                refreshed = self.auth_store.get_user(target_uid) or updated
                return _json_response(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "user": refreshed,
                        "generated_password": plain_pw,
                        "sheet_synced": synced,
                        "sheet_error": sync_err,
                        "email_sent": email_sent,
                        "email_error": email_err,
                    },
                )
            if action == "send-email":
                existing = self.auth_store.get_user(target_uid)
                if existing is None:
                    return _json_response(HTTPStatus.NOT_FOUND, {"error": f"User not found: {target_uid}"})
                if not (existing.get("email") or "").strip():
                    return _json_response(HTTPStatus.BAD_REQUEST, {"error": "This user has no email address on file."})

                explicit_pw = str(body.get("password") or "").strip()
                portal_url = _resolve_portal_url(headers, self.email_service.config.portal_public_url)
                if explicit_pw:
                    password_was_reset = False
                    pw_to_send = explicit_pw
                    fresh_pw: str | None = None
                    email_sent, email_err, email_label = self._send_credentials_email_and_record(
                        user_id=existing["user_id"],
                        to_email=existing["email"],
                        plain_password=pw_to_send,
                        portal_url=portal_url,
                        full_name=existing.get("full_name") or "",
                    )
                    if email_label is not None:
                        synced, sync_err = self.sheets_sync.update_email_sent_status(
                            existing.get("sheet_row_index"),
                            email_label,
                        )
                    else:
                        synced, sync_err = False, None
                else:
                    password_was_reset = True
                    updated_u, fresh_pw = self.auth_store.reset_password(target_uid)
                    pw_to_send = fresh_pw
                    email_sent, email_err, email_label = self._send_credentials_email_and_record(
                        user_id=updated_u["user_id"],
                        to_email=updated_u["email"],
                        plain_password=pw_to_send,
                        portal_url=portal_url,
                        full_name=updated_u.get("full_name") or "",
                    )
                    synced, sync_err = self.sheets_sync.push_user_to_sheet(
                        updated_u,
                        plain_password=pw_to_send,
                        email_sent_label=email_label,
                    )

                refreshed = self.auth_store.get_user(target_uid) or existing
                return _json_response(
                    HTTPStatus.OK,
                    {
                        "ok": email_sent,
                        "user": refreshed,
                        "generated_password": fresh_pw,
                        "password_was_reset": password_was_reset,
                        "email_sent": email_sent,
                        "email_error": email_err,
                        "sheet_synced": synced,
                        "sheet_error": sync_err,
                    },
                )
            if action == "delete":
                delete_runs = bool(body.get("delete_runs", False))
                existing_user = self.auth_store.get_user(target_uid)
                if existing_user is None:
                    return _json_response(HTTPStatus.NOT_FOUND, {"error": f"User not found: {target_uid}"})
                if delete_runs:
                    for owned_rid in self.auth_store.get_owned_run_ids(existing_user["user_id"]):
                        self.job_manager.purge_run(owned_rid)
                try:
                    del_res = self.auth_store.delete_user(
                        target_uid,
                        delete_runs=delete_runs,
                        runs_root=self.runs_root,
                    )
                except KeyError as exc:
                    return _json_response(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                except ValueError as exc:
                    return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                sheet_synced, sheet_error = self.sheets_sync.mark_user_deleted(
                    del_res.get("sheet_row_index")
                )
                return _json_response(
                    HTTPStatus.OK,
                    {
                        **del_res,
                        "sheet_synced": sheet_synced,
                        "sheet_error": sheet_error,
                    },
                )

        if path == "/api/admin/email/test":
            _, err = self._require_user(headers, admin_only=True)
            if err is not None:
                return err
            to_email = str(body.get("to_email") or "").strip()
            if not _EMAIL_RE.match(to_email):
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "Please enter a valid recipient email address."},
                )
            portal_url = _resolve_portal_url(headers, self.email_service.config.portal_public_url)
            sent, send_err = self.email_service.send_test_email(
                to_email=to_email,
                portal_url=portal_url,
            )
            status_code = HTTPStatus.OK if sent else HTTPStatus.BAD_REQUEST
            return _json_response(
                status_code,
                {"ok": sent, "to_email": to_email, "error": send_err},
            )

        if len(parts) == 5 and parts[0] == "api" and parts[1] == "admin" and parts[2] == "runs" and parts[4] == "stop":
            _, err = self._require_user(headers, admin_only=True)
            if err is not None:
                return err
            run_id = parts[3]
            if not _RUN_ID_RE.match(run_id):
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id"})
            try:
                stop_res = self.job_manager.cancel_run(run_id)
            except KeyError as exc:
                return _json_response(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            return _json_response(HTTPStatus.OK, stop_res)

        if len(parts) == 5 and parts[0] == "api" and parts[1] == "admin" and parts[2] == "runs" and parts[4] == "delete":
            _, err = self._require_user(headers, admin_only=True)
            if err is not None:
                return err
            run_id = parts[3]
            if not _RUN_ID_RE.match(run_id):
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id"})
            self.job_manager.purge_run(run_id)
            try:
                del_res = self.auth_store.delete_run(run_id, self.runs_root)
            except KeyError as exc:
                return _json_response(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            except ValueError as exc:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return _json_response(HTTPStatus.OK, del_res)

        if len(parts) == 5 and parts[0] == "api" and parts[1] == "admin" and parts[2] == "delivery-queue" and parts[4] == "status":
            _, err = self._require_user(headers, admin_only=True)
            if err is not None:
                return err
            run_id = parts[3]
            if not _RUN_ID_RE.match(run_id):
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id"})
            try:
                item = self.auth_store.update_delivery_status(
                    run_id,
                    str(body.get("delivery_status") or "").strip(),  # type: ignore[arg-type]
                    admin_notes=body.get("admin_notes") if "admin_notes" in body else None,
                )
            except KeyError as exc:
                return _json_response(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            except ValueError as exc:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return _json_response(HTTPStatus.OK, {"ok": True, "item": item})

        if path == "/api/admin/sheets/sync":
            _, err = self._require_user(headers, admin_only=True)
            if err is not None:
                return err
            sync_res = self.sheets_sync.sync_once()
            return _json_response(HTTPStatus.OK, sync_res)

        if path == "/api/analyze-url":
            user, err = self._require_user(headers)
            if err is not None:
                return err
            url = str(body.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Please enter a valid http:// or https:// category listing URL."},
                )
            mode_override = body.get("mode")
            if mode_override is not None and mode_override not in {"live", "mock"}:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "mode must be live or mock"})
            url_ok, url_reason = validate_public_http_url(
                url, resolve_dns=(mode_override != "mock"), fail_on_dns_error=False
            )
            if not url_ok:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"error": f"Only public http:// or https:// website URLs are allowed. ({url_reason})"},
                )
            run_id = body.get("run_id") or None
            try:
                job = self.job_manager.start_full_pipeline_job(
                    url=url,
                    run_id=run_id,
                    mode_override=mode_override,
                    owner_user_id=user["user_id"] if user is not None else None,
                )
            except QuotaExceededError as exc:
                return _json_response(
                    HTTPStatus.FORBIDDEN,
                    {"error": str(exc), "code": "RUN_LIMIT_REACHED"},
                )
            except (ValueError, FileNotFoundError) as exc:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return _json_response(HTTPStatus.ACCEPTED, job.model_dump())

        if path == "/api/runs":
            _, err = self._require_user(headers, admin_only=True)
            if err is not None:
                return err
            url = str(body.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "A valid http:// or https:// URL is required."},
                )
            mode = body.get("mode") or "live"
            if mode not in {"live", "mock"}:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "mode must be live or mock"})
            url_ok, url_reason = validate_public_http_url(
                url, resolve_dns=(mode != "mock"), fail_on_dns_error=False
            )
            if not url_ok:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"error": f"Only public http:// or https:// website URLs are allowed. ({url_reason})"},
                )

            rules = str(body.get("rules") or "apparel_outerwear.yaml")
            run_id = body.get("run_id") or None
            concurrency = int(body.get("concurrency") or 2)
            limit = int(body["limit"]) if body.get("limit") else None
            expected_text = body.get("expected_text") or None
            raw_core = body.get("core_product_types")
            if isinstance(raw_core, str):
                core_product_types = [t.strip() for t in raw_core.split(",") if t.strip()]
            elif isinstance(raw_core, list):
                core_product_types = [str(t).strip() for t in raw_core if str(t).strip()]
            else:
                core_product_types = []

            from darkdata_scraper.models import CategoryScope

            raw_excl = body.get("exclude_product_types")
            if isinstance(raw_excl, str):
                exclude_types = [t.strip() for t in raw_excl.split(",") if t.strip()]
            elif isinstance(raw_excl, list):
                exclude_types = [str(t).strip() for t in raw_excl if str(t).strip()]
            else:
                exclude_types = []
            scope_note = str(body.get("category_scope_note") or "").strip()
            cat_scope: CategoryScope | None = None
            raw_scope_obj = body.get("category_scope")
            if isinstance(raw_scope_obj, dict):
                cand = CategoryScope.model_validate(raw_scope_obj)
                if not cand.is_empty():
                    cat_scope = cand
            elif scope_note or exclude_types or core_product_types:
                cand = CategoryScope(
                    scope_note=scope_note,
                    include_types=core_product_types,
                    exclude_types=exclude_types,
                )
                if not cand.is_empty():
                    cat_scope = cand

            try:
                job = self.job_manager.start_job(
                    url=url,
                    mode=mode,
                    rules=rules,
                    run_id=run_id,
                    concurrency=concurrency,
                    limit=limit,
                    expected_text=expected_text,
                    core_product_types=core_product_types,
                    category_scope=cat_scope,
                )
            except (ValueError, FileNotFoundError) as exc:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

            return _json_response(
                HTTPStatus.ACCEPTED,
                {"job_id": job.job_id, "run_id": job.run_id, "status": job.status},
            )

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "extract":
            _, err = self._require_user(headers, admin_only=True)
            if err is not None:
                return err
            run_id = parts[2]
            if not _RUN_ID_RE.match(run_id):
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id"})
            try:
                qa = self.job_manager.rerun_extract(run_id, body.get("rules"))
            except (ValueError, FileNotFoundError) as exc:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return _json_response(HTTPStatus.OK, {"ok": True, "qa_report": qa.model_dump()})

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "synthesize-rules":
            _, err = self._require_user(headers, admin_only=True)
            if err is not None:
                return err
            run_id = parts[2]
            if not _RUN_ID_RE.match(run_id):
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id"})
            try:
                syn, qa = self.job_manager.synthesize_rules(
                    run_id,
                    body.get("rules"),
                    force=bool(body.get("force", True)),
                )
            except (ValueError, FileNotFoundError) as exc:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:
                logger.warning("Rule synthesis failed for %s: %s", run_id, exc)
                return _json_response(HTTPStatus.BAD_GATEWAY, {"error": "Rule synthesis failed."})
            return _json_response(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "synthesis": syn.model_dump(),
                    "qa_report": qa.model_dump() if qa else None,
                },
            )

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "analyze":
            _, err = self._require_user(headers, admin_only=True)
            if err is not None:
                return err
            run_id = parts[2]
            if not _RUN_ID_RE.match(run_id):
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id"})
            search_mode = body.get("search_mode") or "simulated"
            if search_mode not in {"simulated", "live"}:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "search_mode must be simulated or live"})
            gen_wb = bool(body.get("generate_workbooks", True))
            try:
                job = self.job_manager.start_phase2_job(
                    run_id=run_id,
                    search_mode=search_mode,
                    generate_workbooks=gen_wb,
                )
            except (ValueError, FileNotFoundError) as exc:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return _json_response(
                HTTPStatus.ACCEPTED,
                {"job_id": job.job_id, "run_id": job.run_id, "status": job.status},
            )

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "approvals":
            user, err = self._require_user(headers)
            if err is not None:
                return err
            run_id = parts[2]
            if not _RUN_ID_RE.match(run_id):
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id"})
            if not self._can_access_run(run_id, user):
                return _json_response(HTTPStatus.FORBIDDEN, {"error": "Access denied to update this report"})
            ctx = RunContext(run_id=run_id, runs_root=self.runs_root)
            if not ctx.dashboard_data_path.exists():
                return _json_response(HTTPStatus.NOT_FOUND, {"error": "Dashboard data not found for this run"})
            raw_updates = body.get("updates")
            if raw_updates is None and "product_n" in body and "attribute" in body:
                raw_updates = [body]
            if not isinstance(raw_updates, list) or not raw_updates:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "updates must be a non-empty array"})

            from darkdata_scraper.phase2.approval_updater import apply_brand_approvals

            refresh_async = bool(body.get("refresh_workbooks_async", True))
            try:
                updated_dataset = apply_brand_approvals(
                    ctx,
                    raw_updates,
                    refresh_workbooks_async=refresh_async,
                )
            except Exception as exc:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return _json_response(HTTPStatus.OK, updated_dataset.model_dump(by_alias=True))

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "translate":
            user, err = self._require_user(headers)
            if err is not None:
                return err
            run_id = parts[2]
            if not _RUN_ID_RE.match(run_id):
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id"})
            if not self._can_access_run(run_id, user):
                return _json_response(HTTPStatus.FORBIDDEN, {"error": "Access denied to translate this report"})
            ctx = RunContext(run_id=run_id, runs_root=self.runs_root)
            if not ctx.dashboard_data_path.exists():
                return _json_response(HTTPStatus.NOT_FOUND, {"error": "Dashboard data not found for this run"})

            from darkdata_scraper.phase2.translator import load_or_create_english_translation

            try:
                translated_ds = load_or_create_english_translation(ctx)
            except FileNotFoundError as exc:
                return _json_response(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            except RuntimeError as exc:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:
                logger.warning("Translation failed for %s: %s", run_id, exc)
                return _json_response(
                    HTTPStatus.BAD_GATEWAY,
                    {"error": "Translation failed. Please try again or contact support."},
                )

            payload = translated_ds.model_dump(by_alias=True)
            if isinstance(payload.get("meta"), dict) and not payload["meta"].get("retailer_logo_url"):
                payload["meta"]["retailer_logo_url"] = f"./api/runs/{run_id}/logo"
            return _json_response(HTTPStatus.OK, payload)

        return _json_response(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})


def create_server(
    host: str = "127.0.0.1",
    port: int = 8080,
    runs_root: Path | None = None,
    fixtures_dir: Path | None = None,
) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer exposing the Web UI and REST API."""
    resolved_runs = (runs_root or (Path.cwd() / "runs")).resolve()
    resolved_fixtures = fixtures_dir or (
        PACKAGE_ROOT / "tests" / "fixtures"
        if (PACKAGE_ROOT / "tests" / "fixtures").exists()
        else None
    )
    app = WebApp(
        runs_root=resolved_runs,
        fixtures_dir=resolved_fixtures,
        require_auth=True,
        start_sheets_worker=True,
    )

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _req_headers(self) -> dict[str, str]:
            return {k.lower(): v for k, v in self.headers.items()}

        def _write(self, resp: tuple[int, str, bytes, dict[str, str]]) -> None:
            status, content_type, body, extra = resp
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if "Cache-Control" not in extra:
                self.send_header("Cache-Control", "no-store")
            if "X-Content-Type-Options" not in extra:
                self.send_header("X-Content-Type-Options", "nosniff")
            if "X-Frame-Options" not in extra:
                self.send_header("X-Frame-Options", "DENY")
            if "Referrer-Policy" not in extra:
                self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
            if "Permissions-Policy" not in extra:
                self.send_header("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            self._write(app.handle_get(self.path, headers=self._req_headers()))

        def do_POST(self) -> None:  # noqa: N802
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
            except ValueError:
                self._write(_json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length header."}))
                return
            if length < 0 or length > _MAX_POST_BODY_BYTES:
                self._write(
                    _json_response(
                        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                        {"error": "Request body exceeds maximum allowed size (1 MB)."},
                    )
                )
                return
            raw_body = self.rfile.read(length) if length > 0 else b""
            remote_ip = self.client_address[0] if self.client_address else "local"
            self._write(
                app.handle_post(
                    self.path,
                    raw_body,
                    headers=self._req_headers(),
                    client_ip=remote_ip,
                )
            )

    return ThreadingHTTPServer((host, port), Handler)


def run_server(
    host: str = "127.0.0.1",
    port: int = 8080,
    runs_root: Path | None = None,
    fixtures_dir: Path | None = None,
) -> None:
    """Start the local Web UI server and block until interrupted."""
    server = create_server(host=host, port=port, runs_root=runs_root, fixtures_dir=fixtures_dir)
    try:
        server.serve_forever()
    finally:
        server.server_close()
