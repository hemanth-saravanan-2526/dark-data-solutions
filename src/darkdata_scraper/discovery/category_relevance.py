"""Dynamic zero-hardcoding full-catalog category relevance & pollution classifier."""

from __future__ import annotations

import logging
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from darkdata_scraper.config import LLMConfig
from darkdata_scraper.models import CatalogListItem, CategoryPollutionSummary, CategoryScope
from darkdata_scraper.phase2.llm_client import Phase2LLMClient, call_phase2_json

logger = logging.getLogger(__name__)

_PROFILE_SYSTEM_PROMPT = """You are an e-commerce merchandising analyst defining the core product scope for a category listing page.
Given the category URL, Page-1 title/H1/breadcrumbs, and a sample of product titles, identify the PRIMARY product type(s) shoppers came to this category page to buy.

Return ONLY a valid JSON object:
{
  "category_label": "Clean human-readable category name (e.g. 'Lawnmowers', 'Smartwatches', 'Women\\'s Boots')",
  "core_types": ["2 to 6 concise core product type phrases that belong in this category"],
  "non_core_hints": ["Typical accessories, spare parts, consumables, attachments, care products, or unrelated items that often pollute this category listing"]
}

Rules:
- Be strict about distinguishing the main product from accessories, spare parts, consumables, and attachments (e.g. replacement belts, pull cords, recoil starters, engine oil, lawn rollers, lawn sweepers, screen protectors, watch bands, charging cables, polish, socks, care sprays).
- If `agreed_category_scope` is provided, strictly honor its `scope_note`, `include_types`, and `exclude_types` (e.g. if e-MTBs or kids' bikes are excluded, list them in `non_core_hints` and exclude them from `core_types`).
- Stay strictly grounded in the supplied URL, headings, breadcrumbs, and product titles."""

_BATCH_SYSTEM_PROMPT = """You are auditing an e-commerce category listing for category pollution (non-core items).
You receive `category_label`, `core_types`, `non_core_hints`, and a batch of catalog items formatted as `{"r": rank, "t": title}`.

Return ONLY a valid JSON object listing ONLY the items that are CLEARLY NOT a core product of `category_label`:
{
  "non_core": [
    {"r": 12, "type": "Concise 1-3 word non-core type", "reason": "Brief factual reason"}
  ]
}

Rules:
- Return ONLY non-core items (accessories, spare parts, replacement components, consumables, attachments, care products, or unrelated categories). Omit every genuine core product.
- If `agreed_category_scope` is provided, treat every item matching its `exclude_types` or excluded by `scope_note` as non-core, and keep items matching `include_types`.
- Be conservative: if a title is ambiguous, truncated, or could plausibly be a core product (even a different model/variant/brand), DO NOT flag it.
- Keep `type` normalized and plural where natural (e.g. 'Screen protectors', 'Engine oil', 'Drive belts', 'Lawn rollers', 'Replacement parts', 'Watch straps').
- If every item in the batch is a core product, return {"non_core": []}."""

_BATCH_SIZE = 180
_MAX_WORKERS = 4
_UMBRELLA_FILTER_DISABLE_RATIO = 0.85


def _select_sample_titles(items: list[CatalogListItem], limit: int = 25) -> list[str]:
    if not items:
        return []
    titles = [
        (it.title or it.url.rstrip("/").rsplit("/", 1)[-1]).strip()[:120]
        for it in items
    ]
    if len(titles) <= limit:
        return [t for t in titles if t]
    chosen_idx: list[int] = list(range(min(10, len(titles))))
    rem = limit - len(chosen_idx)
    tail_start = len(chosen_idx)
    tail_len = len(titles) - tail_start
    if rem > 0 and tail_len > 0:
        for i in range(rem):
            idx = tail_start + int(i * (tail_len - 1) / max(1, rem - 1)) if rem > 1 else tail_start
            if idx not in chosen_idx:
                chosen_idx.append(idx)
    return [titles[i] for i in chosen_idx if titles[i]]


def _normalize_non_core_type(raw_type: str) -> str:
    cleaned = re.sub(r"\s+", " ", (raw_type or "Non-core item")).strip(" ,;-")
    if not cleaned:
        return "Non-core item"
    if len(cleaned) > 35:
        cleaned = " ".join(cleaned.split()[:3]).strip()
    return cleaned[:1].upper() + cleaned[1:]


def analyze_catalog_category_relevance(
    *,
    input_url: str,
    page1_h1: str | None,
    page1_title: str | None,
    page1_breadcrumbs: list[str] | None,
    catalog_items: list[CatalogListItem],
    llm_config: LLMConfig | None,
    cost_tracker: Any = None,
    threshold_pct: float = 10.0,
    on_event: Callable[[str], None] | None = None,
    llm_client: Phase2LLMClient | None = None,
    category_scope: CategoryScope | None = None,
) -> tuple[dict[int, tuple[str, str]], list[str], CategoryPollutionSummary] | None:
    """
    Dynamically identify core product types and flag non-core items across the full catalog.

    Returns (non_core_by_rank, core_types, CategoryPollutionSummary), or None if skipped/unavailable.
    """
    if len(catalog_items) < 5:
        return None
    if llm_client is None:
        if llm_config is None or not llm_config.configured:
            return None
        client = Phase2LLMClient(llm_config, cost_tracker=cost_tracker)
    else:
        client = llm_client

    def _emit(msg: str) -> None:
        if on_event is not None:
            on_event(msg)

    scope_payload: dict[str, Any] | None = None
    if category_scope is not None and not category_scope.is_empty():
        scope_payload = {
            "scope_note": (category_scope.scope_note or "").strip(),
            "include_types": [t.strip() for t in category_scope.include_types if t and t.strip()],
            "exclude_types": [t.strip() for t in category_scope.exclude_types if t and t.strip()],
        }

    try:
        profile_req: dict[str, Any] = {
            "input_url": input_url,
            "page1_h1": page1_h1 or "",
            "page1_title": page1_title or "",
            "page1_breadcrumbs": (page1_breadcrumbs or [])[:8],
            "sample_titles": _select_sample_titles(catalog_items, limit=25),
        }
        if scope_payload is not None:
            profile_req["agreed_category_scope"] = scope_payload
        profile_resp = call_phase2_json(
            client,
            _PROFILE_SYSTEM_PROMPT,
            profile_req,
            step_key="smart_sampling",
            operation="category_core_profile",
        )
        category_label = str(profile_resp.get("category_label") or page1_h1 or page1_title or "Category").strip()
        core_types = [
            str(x).strip() for x in (profile_resp.get("core_types") or []) if str(x).strip()
        ][:8]
        non_core_hints = [
            str(x).strip() for x in (profile_resp.get("non_core_hints") or []) if str(x).strip()
        ][:12]
        if not core_types:
            return None

        by_rank: dict[int, CatalogListItem] = {it.rank: it for it in catalog_items}
        batches: list[list[dict[str, Any]]] = []
        for start in range(0, len(catalog_items), _BATCH_SIZE):
            chunk = catalog_items[start : start + _BATCH_SIZE]
            batches.append(
                [
                    {
                        "r": it.rank,
                        "t": (it.title or it.url.rstrip("/").rsplit("/", 1)[-1]).strip()[:110],
                    }
                    for it in chunk
                ]
            )

        def _classify_batch(idx_batch: tuple[int, list[dict[str, Any]]]) -> list[dict[str, Any]]:
            b_idx, items_payload = idx_batch
            batch_req: dict[str, Any] = {
                "category_label": category_label,
                "core_types": core_types,
                "non_core_hints": non_core_hints,
                "items": items_payload,
            }
            if scope_payload is not None:
                batch_req["agreed_category_scope"] = scope_payload
            resp = call_phase2_json(
                client,
                _BATCH_SYSTEM_PROMPT,
                batch_req,
                step_key="smart_sampling",
                operation=f"catalog_relevance_batch_{b_idx}",
            )
            raw_nc = resp.get("non_core")
            return raw_nc if isinstance(raw_nc, list) else []

        non_core_by_rank: dict[int, tuple[str, str]] = {}
        if len(batches) == 1:
            batch_outputs = [_classify_batch((1, batches[0]))]
        else:
            with ThreadPoolExecutor(max_workers=min(_MAX_WORKERS, len(batches))) as pool:
                batch_outputs = list(
                    pool.map(_classify_batch, [(i + 1, b) for i, b in enumerate(batches)])
                )

        for rows in batch_outputs:
            for entry in rows:
                if not isinstance(entry, dict) or entry.get("r") is None:
                    continue
                try:
                    rk = int(entry["r"])
                except (TypeError, ValueError):
                    continue
                if rk not in by_rank or rk in non_core_by_rank:
                    continue
                nc_type = _normalize_non_core_type(str(entry.get("type") or "Non-core item"))
                nc_reason = str(entry.get("reason") or f"Not a core {category_label} product").strip()[:160]
                non_core_by_rank[rk] = (nc_type, nc_reason)

        total = len(catalog_items)
        non_core_count = len(non_core_by_rank)
        pollution_pct = round((non_core_count / total) * 100.0, 1) if total > 0 else 0.0

        type_counts: Counter[str] = Counter(nc_t for nc_t, _ in non_core_by_rank.values())
        top_types = [
            {"type": t_name, "count": cnt}
            for t_name, cnt in type_counts.most_common(6)
        ]

        examples: list[dict[str, Any]] = []
        for rk in sorted(non_core_by_rank.keys())[:8]:
            it = by_rank[rk]
            nc_t, nc_r = non_core_by_rank[rk]
            examples.append(
                {
                    "rank": rk,
                    "title": it.title or it.url,
                    "type": nc_t,
                    "reason": nc_r,
                    "url": it.url,
                }
            )

        # Safety valve: avoid starving the sample on broad multi-category umbrella hubs.
        filtering_applied = not (total > 0 and (non_core_count / total) > _UMBRELLA_FILTER_DISABLE_RATIO)
        if not filtering_applied:
            _emit(
                f"Category relevance safety valve: {non_core_count}/{total} ({pollution_pct}%) flagged non-core; "
                "keeping candidates for sampling."
            )

        summary = CategoryPollutionSummary(
            category_label=category_label,
            core_types=core_types,
            total_catalog_items=total,
            non_core_count=non_core_count,
            pollution_pct=pollution_pct,
            threshold_pct=threshold_pct,
            is_major_finding=(pollution_pct >= threshold_pct and non_core_count >= 2),
            filtering_applied=filtering_applied,
            top_non_core_types=top_types,
            examples=examples,
        )
        return (non_core_by_rank if filtering_applied else {}), core_types, summary
    except Exception as exc:
        logger.warning("Category relevance analysis skipped safely: %s", exc)
        return None
