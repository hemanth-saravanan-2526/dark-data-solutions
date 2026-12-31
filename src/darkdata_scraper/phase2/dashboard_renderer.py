"""Renderer producing self-contained React standalone HTML dashboards matching the Web UI."""

from __future__ import annotations

import base64
import html
import json
import logging
import re
import unicodedata
from pathlib import Path
from typing import Any

from darkdata_scraper.config import PACKAGE_ROOT
from darkdata_scraper.phase2.models import DashboardDataset

logger = logging.getLogger(__name__)

STANDALONE_DIR = Path(__file__).resolve().parent / "templates" / "standalone"
STANDALONE_JS_PATH = STANDALONE_DIR / "dashboard.iife.js"
STANDALONE_CSS_PATH = STANDALONE_DIR / "dashboard.css"

_STRIPPED_CLIENT_KEYS = frozenset({"model_used", "llm_model", "schema_notes", "internal_notes"})
_AI_PROSE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bgpt[-_\s]?\d[\w.-]*(?:\s*\+\s*gpt[-_\s]?\d[\w.-]*)?", re.I), "automated analysis"),
    (re.compile(r"\bOpenAI\b", re.I), ""),
    (re.compile(r"\bAI-enriched\b", re.I), "enriched"),
    (re.compile(r"\bAI-powered\b", re.I), "automated"),
    (re.compile(r"\bLLM-generated\b", re.I), "automated"),
    (re.compile(r"\bLLM\b"), "automated"),
)
_AI_VERIFY_RE = re.compile(r"(?:model_used|\bgpt[-_\s]?\d[\w.-]*|\bopenai\b|\bllm\b)", re.I)


def build_client_dashboard_filename(retailer_name: str, category_name: str) -> str:
    """Build client-safe filename: Retailer_Category_dark_data_dashboard.html (#23)."""
    def _slug(val: str, fallback: str) -> str:
        norm = unicodedata.normalize("NFKD", val or "").encode("ascii", "ignore").decode("ascii")
        norm = norm.replace("&", "")
        cleaned = re.sub(r"[^A-Za-z0-9]+", "_", norm).strip("_")
        cleaned = re.sub(r"_+", "_", cleaned)
        return cleaned[:48].strip("_") or fallback

    r_slug = _slug(retailer_name, "Retailer")
    c_slug = _slug(category_name, "Category")
    return f"{r_slug}_{c_slug}_dark_data_dashboard.html"


def sanitize_client_payload(obj: Any) -> Any:
    """Recursively remove internal model keys and stray AI/GPT wording from client payloads (#22)."""
    if isinstance(obj, dict):
        return {
            k: sanitize_client_payload(v)
            for k, v in obj.items()
            if k not in _STRIPPED_CLIENT_KEYS
        }
    if isinstance(obj, list):
        return [sanitize_client_payload(item) for item in obj]
    if isinstance(obj, str):
        s = obj
        for pat, repl in _AI_PROSE_PATTERNS:
            if pat.search(s):
                s = pat.sub(repl, s)
        if s != obj:
            s = re.sub(r"[ \t]{2,}", " ", s).strip()
        return s
    return obj


def verify_client_safe_html(html_text: str) -> list[str]:
    """Return any accidental model_used / GPT / OpenAI / LLM strings found in rendered HTML."""
    return sorted({m.group(0) for m in _AI_VERIFY_RE.finditer(html_text)})

_LOGO_MIME_TYPES = {
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
}


def _file_to_data_uri(path: Path) -> str | None:
    """Encode an image file as a base64 data URI for zero-dependency offline HTML rendering."""
    if not path.exists() or not path.is_file():
        return None
    mime = _LOGO_MIME_TYPES.get(path.suffix.lower())
    if not mime:
        return None
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _find_mobius_logo_data_uri() -> str | None:
    candidates = (
        PACKAGE_ROOT / "src" / "darkdata_scraper" / "web" / "static" / "dist" / "mobius-logo.png",
        PACKAGE_ROOT / "frontend" / "public" / "mobius-logo.png",
    )
    for candidate in candidates:
        uri = _file_to_data_uri(candidate)
        if uri:
            return uri
    return None


def _find_retailer_logo_file(run_dir: Path) -> Path | None:
    for ext in ("png", "svg", "jpg", "jpeg", "webp", "ico"):
        candidate = run_dir / f"retailer_logo.{ext}"
        if candidate.exists() and candidate.is_file():
            return candidate
    return None


def render_dashboard_html(
    dataset: DashboardDataset,
    output_path: Path,
    *,
    en_dataset: DashboardDataset | None = None,
) -> Path:
    """Inject validated DashboardDataset JSON and assets into the self-contained React bundle."""
    if not STANDALONE_JS_PATH.exists() or not STANDALONE_CSS_PATH.exists():
        raise FileNotFoundError(
            "Standalone React dashboard bundle not found in "
            f"{STANDALONE_DIR}. Run `npm --prefix frontend run build` first."
        )

    payload_dict = sanitize_client_payload(dataset.model_dump(by_alias=True))
    retailer_logo_file = _find_retailer_logo_file(output_path.parent)
    if retailer_logo_file is not None:
        retailer_uri = _file_to_data_uri(retailer_logo_file)
        if retailer_uri and isinstance(payload_dict.get("meta"), dict):
            payload_dict["meta"]["retailer_logo_url"] = retailer_uri
    if isinstance(payload_dict.get("meta"), dict) and not payload_dict["meta"].get("export_filename"):
        payload_dict["meta"]["export_filename"] = build_client_dashboard_filename(
            dataset.meta.retailer_name, dataset.meta.category_name
        )

    # Escape "</" sequences so embedded HTML/text inside JSON/JS cannot terminate script/style tags early
    safe_json = json.dumps(payload_dict, ensure_ascii=False).replace("</", "<\\/")

    resolved_en = en_dataset
    if resolved_en is None:
        sibling_en = output_path.parent / "dashboard_data_en.json"
        if sibling_en.exists():
            try:
                resolved_en = DashboardDataset.model_validate_json(sibling_en.read_text(encoding="utf-8"))
            except Exception:
                resolved_en = None
    if resolved_en is not None:
        en_dict = sanitize_client_payload(resolved_en.model_dump(by_alias=True))
        if retailer_logo_file is not None and isinstance(en_dict.get("meta"), dict):
            retailer_uri = _file_to_data_uri(retailer_logo_file)
            if retailer_uri:
                en_dict["meta"]["retailer_logo_url"] = retailer_uri
        safe_en_json = json.dumps(en_dict, ensure_ascii=False).replace("</", "<\\/")
    else:
        safe_en_json = "null"

    mobius_uri = _find_mobius_logo_data_uri() or ""
    mobius_uri_json = json.dumps(mobius_uri, ensure_ascii=False).replace("</", "<\\/")

    css_text = STANDALONE_CSS_PATH.read_text(encoding="utf-8").replace("</style", "<\\/style")
    js_text = STANDALONE_JS_PATH.read_text(encoding="utf-8").replace("</script", "<\\/script")

    title_str = html.escape(
        f"{dataset.meta.retailer_name} {dataset.meta.category_name} · Dark Data Solution".strip()
    )
    favicon_tag = (
        f'    <link rel="icon" type="image/png" href="{mobius_uri}" />\n'
        if mobius_uri
        else ""
    )

    rendered = f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>{title_str}</title>
{favicon_tag}    <link rel="preconnect" href="https://fonts.googleapis.com" />
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
    <link
      href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=Playfair+Display:ital,wght@0,500;0,600;0,700;1,500&family=Plus+Jakarta+Sans:wght@400;500;600;700&display=swap"
      rel="stylesheet"
    />
    <style>
{css_text}
    </style>
  </head>
  <body class="bg-white text-black antialiased selection:bg-[#fff7f2] selection:text-[#d36500]">
    <div id="root"></div>
    <script>
      const DASHBOARD_DATA = {safe_json};
      window.DASHBOARD_DATA = DASHBOARD_DATA;
      window.DASHBOARD_DATA_EN = {safe_en_json};
      window.__MOBIUS_LOGO_DATA_URI__ = {mobius_uri_json};
    </script>
    <script>
{js_text}
    </script>
  </body>
</html>
"""
    leaks = verify_client_safe_html(rendered)
    if leaks:
        logger.warning("Client-safe HTML check flagged potential internal tokens: %s", leaks)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(rendered, encoding="utf-8")
    # Also persist Retailer_Category_dark_data_dashboard.html copy (#23)
    client_filename = build_client_dashboard_filename(
        dataset.meta.retailer_name, dataset.meta.category_name
    )
    if client_filename and client_filename != output_path.name:
        try:
            (output_path.parent / client_filename).write_text(rendered, encoding="utf-8")
        except OSError:
            pass
    return output_path
