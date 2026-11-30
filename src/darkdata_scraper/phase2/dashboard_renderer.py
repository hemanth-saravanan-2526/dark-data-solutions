"""Renderer producing standalone, zero-CDN White & Orange HTML dashboards."""

from __future__ import annotations

import json
from pathlib import Path

from darkdata_scraper.phase2.models import DashboardDataset

TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / "dashboard_template.html"


def render_dashboard_html(dataset: DashboardDataset, output_path: Path) -> Path:
    """Inject validated DashboardDataset JSON into the standalone HTML template."""
    if not TEMPLATE_PATH.exists():
        raise FileNotFoundError(f"Dashboard template not found: {TEMPLATE_PATH}")

    template_src = TEMPLATE_PATH.read_text(encoding="utf-8")
    payload_dict = dataset.model_dump(by_alias=True)
    raw_json = json.dumps(payload_dict, ensure_ascii=False)
    # Prevent premature </script> closing inside inline HTML script tags
    safe_json = raw_json.replace("</", "<\\/")

    rendered = template_src.replace("__DASHBOARD_DATA_JSON__", safe_json)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(rendered, encoding="utf-8")
    return output_path
