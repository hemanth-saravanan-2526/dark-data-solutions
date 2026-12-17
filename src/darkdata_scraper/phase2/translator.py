"""Dynamic zero-hardcoding language detection and English translation for dashboards."""

from __future__ import annotations

import copy
import re
from typing import Any, Callable

from darkdata_scraper.config import LLMConfig, RunContext
from darkdata_scraper.cost_tracker import RunCostTracker
from darkdata_scraper.phase2.llm_client import Phase2LLMClient, call_phase2_json
from darkdata_scraper.phase2.models import DashboardDataset

_LANGUAGE_NAMES: dict[str, str] = {
    "en": "English",
    "es": "Spanish",
    "de": "German",
    "fr": "French",
    "it": "Italian",
    "pt": "Portuguese",
    "nl": "Dutch",
    "pl": "Polish",
    "sv": "Swedish",
    "da": "Danish",
    "no": "Norwegian",
    "tr": "Turkish",
    "ja": "Japanese",
    "zh": "Chinese",
    "ko": "Korean",
    "ar": "Arabic",
    "ru": "Russian",
    "el": "Greek",
    "non-en": "Non-English",
}

_SCRIPT_DETECTORS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("ja", "Japanese", re.compile(r"[\u3040-\u30ff]")),
    ("ko", "Korean", re.compile(r"[\uac00-\ud7af]")),
    ("zh", "Chinese", re.compile(r"[\u4e00-\u9fff]")),
    ("ar", "Arabic", re.compile(r"[\u0600-\u06ff]")),
    ("ru", "Russian", re.compile(r"[\u0400-\u04ff]")),
    ("el", "Greek", re.compile(r"[\u0370-\u03ff]")),
)

_LATIN_LANG_PATTERNS: tuple[tuple[str, str, re.Pattern[str], re.Pattern[str] | None], ...] = (
    (
        "es",
        "Spanish",
        re.compile(
            r"\b(?:para|con|sin|m[aá]s|menos|entre|desde|hasta|por|del|las|los|una|unos|unas|sobre|tipo|capacidad|ancho|alto|nivel|sistema)\b",
            re.I,
        ),
        re.compile(r"[ñ¿¡áéíóúü]"),
    ),
    (
        "de",
        "German",
        re.compile(
            r"\b(?:f[uü]r|mit|ohne|mehr|weniger|zwischen|seit|bis|auf|aus|und|oder|der|die|das|ein|eine|nicht|gr[oö][sß]e|farbe|breite)\b",
            re.I,
        ),
        re.compile(r"[äöüß]"),
    ),
    (
        "fr",
        "French",
        re.compile(
            r"\b(?:pour|avec|sans|plus|moins|entre|depuis|jusqu|dans|des|les|une|sur|comme|taille|couleur|capacit[eé]|largeur)\b",
            re.I,
        ),
        re.compile(r"[àâçèéêëîïôùûüÿœ]"),
    ),
    (
        "it",
        "Italian",
        re.compile(
            r"\b(?:per|con|senza|pi[uù]|meno|tra|fra|fino|degli|delle|della|dello|una|uno|gli|nel|nella|taglia|colore|larghezza)\b",
            re.I,
        ),
        re.compile(r"[àèéìíîòóùú]"),
    ),
    (
        "pt",
        "Portuguese",
        re.compile(
            r"\b(?:para|com|sem|mais|menos|entre|desde|at[eé]|por|das|dos|uma|uns|umas|como|n[aã]o|tamanho|cor|largura|capacidade)\b",
            re.I,
        ),
        re.compile(r"[ãõçáéíóúâêô]"),
    ),
    (
        "nl",
        "Dutch",
        re.compile(
            r"\b(?:voor|met|zonder|meer|minder|tussen|vanaf|tot|uit|van|het|een|zijn|niet|zoals|maat|kleur|breedte)\b",
            re.I,
        ),
        None,
    ),
)

_EN_STOPWORDS_RE = re.compile(
    r"\b(?:the|for|with|without|and|or|from|under|over|between|size|colour|color|brand|fit|material|width|height)\b",
    re.I,
)

_NON_TRANSLATABLE_RE = re.compile(r"^(?:[\d.,%€$£₹+\-–/:*()×x\s]+|https?://\S+)$", re.I)

_TRANSLATE_SYSTEM_PROMPT = """You are translating an e-commerce Dark Data Solution dashboard payload into natural, concise English.
You receive a JSON object mapping short IDs ("s0", "s1", ...) to source strings from a product catalog audit.

Rules:
1. Return ONLY a JSON object: {"translations": {"s0": "...", "s1": "...", ...}} containing EVERY key present in the input batch.
2. Translate non-English category names, attribute labels, attribute values, product descriptions/specs, shopper search queries, missed reasons, key findings, and evidence snippets into clear, idiomatic retail English.
3. Preserve brand names, SKU/model numbers (e.g. "KGN36VLED", "3KFD855BI"), numbers, and standard measurement units (cm, L, dB(A), W, kg).
4. If an input string is already in English, keep it in natural English cleanly without losing meaning.
5. Keep translations concise so KPI cards, tiles, and badges fit neatly in the UI."""


def _collect_language_sample_text(dataset_dict: dict[str, Any]) -> str:
    parts: list[str] = []
    meta = dataset_dict.get("meta") or {}
    schema = dataset_dict.get("schema") or {}
    if meta.get("category_name"):
        parts.append(str(meta["category_name"]))
    for spec in (schema.get("decision_attrs") or []) + (schema.get("filter_attrs") or []):
        if isinstance(spec, dict):
            if spec.get("label") or spec.get("name"):
                parts.append(str(spec.get("label") or spec.get("name")))
            for av in (spec.get("allowed_values") or [])[:4]:
                parts.append(str(av))
    for p in (dataset_dict.get("products") or [])[:8]:
        if isinstance(p, dict):
            if p.get("name"):
                parts.append(str(p["name"]))
            if p.get("subtype"):
                parts.append(str(p["subtype"]))
    for q in (dataset_dict.get("queries") or [])[:5]:
        if isinstance(q, dict) and q.get("q"):
            parts.append(str(q["q"]))
    return " ".join(parts)


def detect_dataset_language(dataset_dict: dict[str, Any]) -> tuple[str, str]:
    """Detect the primary catalog language of a dashboard dataset dynamically."""
    meta = dataset_dict.get("meta") or {}
    explicit = str(meta.get("detected_language") or "").strip().lower()
    if explicit:
        code = explicit.split("-", 1)[0] if explicit != "non-en" else "non-en"
        explicit_name = str(meta.get("detected_language_name") or "").strip()
        return code, explicit_name or _LANGUAGE_NAMES.get(code, code.upper())

    sample = _collect_language_sample_text(dataset_dict)
    if not sample.strip():
        return "en", "English"

    for code, name, pat in _SCRIPT_DETECTORS:
        if len(pat.findall(sample)) >= 4:
            return code, name

    en_hits = len(_EN_STOPWORDS_RE.findall(sample))
    best_code = "en"
    best_name = "English"
    best_score = 0
    for code, name, word_pat, diacritic_pat in _LATIN_LANG_PATTERNS:
        word_hits = len(word_pat.findall(sample))
        accent_hits = len(diacritic_pat.findall(sample)) if diacritic_pat is not None else 0
        score = word_hits * 2 + accent_hits
        if word_hits >= 2 and score > best_score and score > en_hits:
            best_score = score
            best_code = code
            best_name = name

    if best_code != "en":
        return best_code, best_name

    # Fallback if many non-ASCII European diacritics exist even without matching above wordlists
    non_ascii_letters = re.findall(r"[^\x00-\x7f]", re.sub(r"[€£₹°®™©·–—’‘“”]", "", sample))
    if len(non_ascii_letters) >= 8:
        return "non-en", "Non-English"

    return "en", "English"


class _StringCollector:
    """Deduplicating string collector that maps unique source strings to compact IDs."""

    def __init__(self) -> None:
        self._text_to_id: dict[str, str] = {}
        self.id_to_text: dict[str, str] = {}

    def register(self, value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        cleaned = value.strip()
        if not cleaned or _NON_TRANSLATABLE_RE.fullmatch(cleaned):
            return None
        existing = self._text_to_id.get(cleaned)
        if existing is not None:
            return existing
        sid = f"s{len(self.id_to_text)}"
        self._text_to_id[cleaned] = sid
        self.id_to_text[sid] = cleaned
        return sid

    def lookup(self, value: Any, translations: dict[str, str]) -> Any:
        if not isinstance(value, str):
            return value
        cleaned = value.strip()
        sid = self._text_to_id.get(cleaned)
        if sid is None:
            return value
        translated = translations.get(sid)
        return translated.strip() if isinstance(translated, str) and translated.strip() else value


def _walk_dataset_strings(
    payload: dict[str, Any],
    collector: _StringCollector,
    translations: dict[str, str] | None = None,
) -> None:
    """Collect or apply translations across all human-readable fields while keeping dict keys canonical."""

    def _xform(val: Any) -> Any:
        if translations is None:
            collector.register(val)
            return val
        return collector.lookup(val, translations)

    def _xform_list(items: list[Any]) -> list[Any]:
        return [_xform(item) for item in items]

    meta = payload.get("meta")
    if isinstance(meta, dict):
        meta["category_name"] = _xform(meta.get("category_name"))

    schema = payload.get("schema")
    if isinstance(schema, dict):
        schema["category_name"] = _xform(schema.get("category_name"))
        for group_key in ("filter_attrs", "decision_attrs"):
            for spec in schema.get(group_key) or []:
                if not isinstance(spec, dict):
                    continue
                # Preserve spec['name'] as canonical lookup key; translate display label/values/note
                spec["label"] = _xform(spec.get("label") or spec.get("name"))
                if spec.get("applicability_note"):
                    spec["applicability_note"] = _xform(spec["applicability_note"])
                if isinstance(spec.get("allowed_values"), list):
                    spec["allowed_values"] = _xform_list(spec["allowed_values"])

    for prod in payload.get("products") or []:
        if not isinstance(prod, dict):
            continue
        for fld in ("name", "subtype", "retailer_type", "col", "description"):
            if prod.get(fld):
                prod[fld] = _xform(prod[fld])
        for list_fld in ("bullets", "kv_pairs", "issues"):
            if isinstance(prod.get(list_fld), list):
                prod[list_fld] = _xform_list(prod[list_fld])
        if isinstance(prod.get("fixes"), list):
            for fix_pair in prod["fixes"]:
                if isinstance(fix_pair, list) and len(fix_pair) >= 2:
                    fix_pair[1] = _xform(fix_pair[1])
        today_map = prod.get("today")
        if isinstance(today_map, dict):
            for tstate in today_map.values():
                if isinstance(tstate, dict) and tstate.get("ev"):
                    tstate["ev"] = _xform(tstate["ev"])
        after_map = prod.get("after")
        if isinstance(after_map, dict):
            for astate in after_map.values():
                if not isinstance(astate, dict):
                    continue
                for afld in ("v", "ev", "src"):
                    if astate.get(afld):
                        astate[afld] = _xform(astate[afld])
        for sref in prod.get("sr") or []:
            if isinstance(sref, dict):
                if sref.get("q"):
                    sref["q"] = _xform(sref["q"])
                if sref.get("attr"):
                    sref["attr"] = _xform(sref["attr"])

    for q in payload.get("queries") or []:
        if not isinstance(q, dict):
            continue
        for qfld in ("q", "attr", "reason"):
            if q.get(qfld):
                q[qfld] = _xform(q[qfld])
        for row in q.get("rows") or []:
            if isinstance(row, dict):
                if row.get("product_name"):
                    row["product_name"] = _xform(row["product_name"])
                if row.get("why"):
                    row["why"] = _xform(row["why"])

    for top_list in ("key_findings", "listing_issues"):
        if isinstance(payload.get(top_list), list):
            payload[top_list] = _xform_list(payload[top_list])

    for bq in payload.get("brand_approval_queue") or []:
        if not isinstance(bq, dict):
            continue
        for bfld in ("product_name", "current_page_evidence", "reason"):
            if bq.get(bfld):
                bq[bfld] = _xform(bq[bfld])

    comp = payload.get("competitor_benchmark")
    if isinstance(comp, dict):
        if comp.get("category_label"):
            comp["category_label"] = _xform(comp["category_label"])
        if comp.get("market"):
            comp["market"] = _xform(comp["market"])

    sm = payload.get("summary_metrics")
    if isinstance(sm, dict):
        for sub in sm.get("per_subtype") or []:
            if isinstance(sub, dict):
                if sub.get("name"):
                    sub["name"] = _xform(sub["name"])
                if isinstance(sub.get("main_gaps"), list):
                    sub["main_gaps"] = _xform_list(sub["main_gaps"])


def _chunk_string_items(
    id_to_text: dict[str, str],
    *,
    max_items: int = 80,
    max_chars: int = 10_000,
) -> list[dict[str, str]]:
    batches: list[dict[str, str]] = []
    cur_batch: dict[str, str] = {}
    cur_chars = 0
    for sid, txt in id_to_text.items():
        if cur_batch and (len(cur_batch) >= max_items or cur_chars + len(txt) > max_chars):
            batches.append(cur_batch)
            cur_batch = {}
            cur_chars = 0
        cur_batch[sid] = txt
        cur_chars += len(txt)
    if cur_batch:
        batches.append(cur_batch)
    return batches


def translate_dashboard_dataset_to_english(
    dataset: DashboardDataset,
    llm_client: Phase2LLMClient,
    on_event: Callable[[str], None] | None = None,
) -> DashboardDataset:
    """Translate all user-facing non-English strings in a DashboardDataset to English."""
    payload = copy.deepcopy(dataset.model_dump(by_alias=True))
    collector = _StringCollector()
    _walk_dataset_strings(payload, collector, translations=None)

    all_translations: dict[str, str] = {}
    batches = _chunk_string_items(collector.id_to_text)
    for idx, batch in enumerate(batches, start=1):
        if on_event:
            on_event(
                f"Translating dashboard content to English (batch {idx}/{len(batches)}, {len(batch)} unique phrases)..."
            )
        resp = call_phase2_json(
            llm_client,
            _TRANSLATE_SYSTEM_PROMPT,
            {"strings": batch},
            step_key="impact_report",
            operation="translate_dashboard_en",
        )
        raw_map = resp.get("translations") if isinstance(resp, dict) else None
        if isinstance(raw_map, dict):
            for k, v in raw_map.items():
                if isinstance(k, str) and isinstance(v, str) and v.strip():
                    all_translations[k] = v.strip()

    _walk_dataset_strings(payload, collector, translations=all_translations)
    meta = payload.setdefault("meta", {})
    if isinstance(meta, dict):
        lang_code, lang_name = detect_dataset_language(payload)
        if not meta.get("detected_language"):
            meta["detected_language"] = lang_code
            meta["detected_language_name"] = lang_name
        meta["has_english_translation"] = True

    return DashboardDataset.model_validate(payload)


def load_or_create_english_translation(
    run_ctx: RunContext,
    dataset: DashboardDataset | None = None,
    *,
    llm_config: LLMConfig | None = None,
    cost_tracker: RunCostTracker | None = None,
    on_event: Callable[[str], None] | None = None,
) -> DashboardDataset:
    """Return cached English translation if available, or translate once via gpt-6-luna and persist."""
    if run_ctx.dashboard_data_en_path.exists():
        cached = DashboardDataset.model_validate_json(
            run_ctx.dashboard_data_en_path.read_text(encoding="utf-8")
        )
        cached.meta.has_english_translation = True
        return cached

    if dataset is None:
        if not run_ctx.dashboard_data_path.exists():
            raise FileNotFoundError(f"dashboard_data.json not found for run {run_ctx.run_id}")
        dataset = DashboardDataset.model_validate_json(
            run_ctx.dashboard_data_path.read_text(encoding="utf-8")
        )

    cfg = llm_config or LLMConfig()
    if not cfg.configured:
        raise RuntimeError("LLM API key is not configured for dashboard translation.")

    tracker = cost_tracker or RunCostTracker(run_ctx)
    llm_client = Phase2LLMClient(cfg, cost_tracker=tracker)
    translated = translate_dashboard_dataset_to_english(dataset, llm_client, on_event=on_event)

    tmp_path = run_ctx.dashboard_data_en_path.with_suffix(".json.tmp")
    tmp_path.write_text(
        translated.model_dump_json(indent=2, by_alias=True),
        encoding="utf-8",
    )
    tmp_path.replace(run_ctx.dashboard_data_en_path)

    # Refresh base meta flag and standalone HTML so offline downloads include window.DASHBOARD_DATA_EN
    try:
        lang_code, lang_name = detect_dataset_language(dataset.model_dump(by_alias=True))
        if not dataset.meta.detected_language:
            dataset.meta.detected_language = lang_code
            dataset.meta.detected_language_name = lang_name
        dataset.meta.has_english_translation = True
        base_tmp = run_ctx.dashboard_data_path.with_suffix(".json.tmp")
        base_tmp.write_text(
            dataset.model_dump_json(indent=2, by_alias=True),
            encoding="utf-8",
        )
        base_tmp.replace(run_ctx.dashboard_data_path)
    except Exception:
        pass

    try:
        from darkdata_scraper.phase2.dashboard_renderer import render_dashboard_html

        if run_ctx.dashboard_html_path.exists():
            render_dashboard_html(dataset, run_ctx.dashboard_html_path, en_dataset=translated)
    except Exception:
        pass

    try:
        tracker.write_reports(run_status="completed", sample_size=len(dataset.products))
    except Exception:
        pass

    return translated
