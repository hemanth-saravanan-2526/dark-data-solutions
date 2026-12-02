"""Stdlib ThreadingHTTPServer API & static HTML frontend host for Dark Data Solutions."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from darkdata_scraper.config import (
    PACKAGE_ROOT,
    LLMConfig,
    OrchestratorConfig,
    RunContext,
    load_app_config,
)
from darkdata_scraper.orchestrator.client import OrchestratorClient
from darkdata_scraper.web.job_manager import RULES_DIR, JobManager

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_INDEX_PATH = STATIC_DIR / "index.html"
STATIC_DIST_DIR = STATIC_DIR / "dist"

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


def _list_dashboards(runs_root: Path) -> list[dict[str, Any]]:
    if not runs_root.exists():
        return []
    dirs = [d for d in runs_root.iterdir() if d.is_dir() and _RUN_ID_RE.match(d.name)]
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


def _json_response(status: int, data: Any) -> tuple[int, str, bytes, dict[str, str]]:
    return (
        status,
        "application/json; charset=utf-8",
        json.dumps(data, ensure_ascii=False).encode("utf-8"),
        {},
    )


class WebApp:
    """Transport-agnostic request router for the Scraping Console UI & API."""

    def __init__(self, runs_root: Path, fixtures_dir: Path | None = None) -> None:
        self.runs_root = runs_root.resolve()
        self.fixtures_dir = fixtures_dir
        self.job_manager = JobManager(runs_root=self.runs_root, fixtures_dir=fixtures_dir)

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

    def handle_get(self, raw_path: str) -> tuple[int, str, bytes, dict[str, str]]:
        path = urlparse(raw_path).path

        if path in {"/", "/index.html"}:
            served = self._serve_frontend_path(path)
            if served is not None:
                return served

        if path == "/api/health":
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
                orch_status["error"] = str(exc)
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
            rules = sorted(p.name for p in RULES_DIR.glob("*.yaml")) if RULES_DIR.exists() else []
            return _json_response(HTTPStatus.OK, {"rules": rules})

        if path == "/api/runs":
            return _json_response(HTTPStatus.OK, {"runs": _list_runs(self.runs_root)})

        if path == "/api/dashboards":
            return _json_response(HTTPStatus.OK, {"dashboards": _list_dashboards(self.runs_root)})

        if path.startswith("/api/jobs/"):
            job_id = unquote(path[len("/api/jobs/") :]).strip("/")
            job = self.job_manager.get_job(job_id)
            if job is None:
                return _json_response(HTTPStatus.NOT_FOUND, {"error": "Job not found"})
            return _json_response(HTTPStatus.OK, job.model_dump())

        parts = [unquote(p) for p in path.strip("/").split("/") if p]
        if len(parts) == 5 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "download":
            run_id, filename = parts[2], parts[4]
            if not _RUN_ID_RE.match(run_id) or filename not in _ALLOWED_DOWNLOADS:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id or file"})
            target = (self.runs_root / run_id / filename).resolve()
            if not str(target).startswith(str(self.runs_root)) or not target.exists():
                return _json_response(HTTPStatus.NOT_FOUND, {"error": "File not found"})
            return (
                HTTPStatus.OK,
                _ALLOWED_DOWNLOADS[filename],
                target.read_bytes(),
                {"Content-Disposition": f'attachment; filename="{filename}"'},
            )

        if len(parts) == 6 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "download" and parts[4] == "workbooks":
            run_id, wb_name = parts[2], parts[5]
            if not _RUN_ID_RE.match(run_id) or wb_name not in _ALLOWED_WORKBOOKS:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id or workbook"})
            target = (self.runs_root / run_id / "workbooks" / wb_name).resolve()
            if not str(target).startswith(str(self.runs_root)) or not target.exists():
                return _json_response(HTTPStatus.NOT_FOUND, {"error": "Workbook not found"})
            return (
                HTTPStatus.OK,
                _XLSX_MIME,
                target.read_bytes(),
                {"Content-Disposition": f'attachment; filename="{wb_name}"'},
            )

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "logo":
            run_id = parts[2]
            if not _RUN_ID_RE.match(run_id):
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id"})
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
            return (HTTPStatus.OK, mime, logo_path.read_bytes(), {"Cache-Control": "public, max-age=3600"})

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "dashboard-data":
            run_id = parts[2]
            if not _RUN_ID_RE.match(run_id):
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id"})
            ctx = RunContext(run_id=run_id, runs_root=self.runs_root)
            if not ctx.dashboard_data_path.exists():
                return _json_response(HTTPStatus.NOT_FOUND, {"error": "Phase 2 dashboard_data.json not generated yet"})
            data = _read_json(ctx.dashboard_data_path)
            if isinstance(data, dict):
                meta = data.setdefault("meta", {})
                if isinstance(meta, dict) and not meta.get("retailer_logo_url"):
                    meta["retailer_logo_url"] = f"./api/runs/{run_id}/logo"
                return _json_response(HTTPStatus.OK, data)
            return (
                HTTPStatus.OK,
                "application/json; charset=utf-8",
                ctx.dashboard_data_path.read_bytes(),
                {},
            )

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "dashboard.html":
            run_id = parts[2]
            if not _RUN_ID_RE.match(run_id):
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id"})
            ctx = RunContext(run_id=run_id, runs_root=self.runs_root)
            if not ctx.dashboard_html_path.exists():
                return _json_response(HTTPStatus.NOT_FOUND, {"error": "Phase 2 dashboard HTML not generated yet"})
            extra_headers = (
                {"Content-Disposition": f'attachment; filename="{run_id}_dark_data_dashboard.html"'}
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
            detail = _load_run_detail(self.runs_root, parts[2])
            if detail is None:
                return _json_response(HTTPStatus.NOT_FOUND, {"error": "Run not found"})
            return _json_response(HTTPStatus.OK, detail)

        served = self._serve_frontend_path(path)
        if served is not None:
            return served

        return _json_response(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

    def handle_post(self, raw_path: str, raw_body: bytes) -> tuple[int, str, bytes, dict[str, str]]:
        path = urlparse(raw_path).path
        parts = [unquote(p) for p in path.strip("/").split("/") if p]

        try:
            body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            if not isinstance(body, dict):
                raise ValueError("JSON body must be an object")
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

        if path == "/api/analyze-url":
            url = str(body.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Please enter a valid http:// or https:// category listing URL."},
                )
            mode_override = body.get("mode")
            if mode_override is not None and mode_override not in {"live", "mock"}:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "mode must be live or mock"})
            run_id = body.get("run_id") or None
            try:
                job = self.job_manager.start_full_pipeline_job(
                    url=url,
                    run_id=run_id,
                    mode_override=mode_override,
                )
            except (ValueError, FileNotFoundError) as exc:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return _json_response(HTTPStatus.ACCEPTED, job.model_dump())

        if path == "/api/runs":
            url = str(body.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "A valid http:// or https:// URL is required."},
                )
            mode = body.get("mode") or "live"
            if mode not in {"live", "mock"}:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "mode must be live or mock"})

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
                )
            except (ValueError, FileNotFoundError) as exc:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

            return _json_response(
                HTTPStatus.ACCEPTED,
                {"job_id": job.job_id, "run_id": job.run_id, "status": job.status},
            )

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "extract":
            run_id = parts[2]
            if not _RUN_ID_RE.match(run_id):
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id"})
            try:
                qa = self.job_manager.rerun_extract(run_id, body.get("rules"))
            except (ValueError, FileNotFoundError) as exc:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return _json_response(HTTPStatus.OK, {"ok": True, "qa_report": qa.model_dump()})

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "synthesize-rules":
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
                return _json_response(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
            return _json_response(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "synthesis": syn.model_dump(),
                    "qa_report": qa.model_dump() if qa else None,
                },
            )

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "analyze":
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
            run_id = parts[2]
            if not _RUN_ID_RE.match(run_id):
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Invalid run_id"})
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
    app = WebApp(runs_root=resolved_runs, fixtures_dir=resolved_fixtures)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _write(self, resp: tuple[int, str, bytes, dict[str, str]]) -> None:
            status, content_type, body, extra = resp
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if "Cache-Control" not in extra:
                self.send_header("Cache-Control", "no-store")
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            self._write(app.handle_get(self.path))

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw_body = self.rfile.read(length) if length > 0 else b""
            self._write(app.handle_post(self.path, raw_body))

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
