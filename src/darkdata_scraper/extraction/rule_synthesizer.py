"""Layer 2 LLM Rule Synthesizer: generates cached per-domain YAML extraction rules."""

from __future__ import annotations

import gzip
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import requests
import yaml
from bs4 import BeautifulSoup, Comment
from pydantic import BaseModel, Field

from darkdata_scraper.config import (
    DEFAULT_RULES_PATH,
    SITE_RULES_DIR,
    LLMConfig,
    RunContext,
    domain_key_from_url,
    site_rules_path_for_url,
)
from darkdata_scraper.cost_tracker import RunCostTracker
from darkdata_scraper.extraction.pre_extractors import parse_html_page
from darkdata_scraper.extraction.rule_engine import (
    apply_site_kv_rules,
    evaluate_rules,
    load_rules,
)
from darkdata_scraper.extraction.transforms import _TRANSFORMS, transform_parse_float
from darkdata_scraper.models import ExtractionQAReport

_NUMERIC_FIELDS: frozenset[str] = frozenset({"price", "original_price", "rating", "review_count"})

CORE_AUDIT_FIELDS: tuple[str, ...] = (
    "product_name",
    "price",
    "colour",
    "sizes",
    "material_composition",
    "care_instructions",
    "specifications",
    "description",
)

_ALLOWED_SOURCE_TYPES = frozenset(
    {
        "json_ld",
        "meta",
        "css",
        "css_all",
        "css_kv",
        "xpath",
        "spec_table",
        "evidence_regex",
        "pre_extracted",
        "regex",
        "script_json",
    }
)
_KEEP_ATTRS = frozenset(
    {
        "id",
        "class",
        "role",
        "itemprop",
        "name",
        "property",
        "content",
        "title",
        "aria-label",
        "aria-controls",
        "aria-checked",
        "aria-pressed",
        "alt",
        "href",
        "src",
    }
)
_KEEP_DATA_ATTRS = frozenset(
    {"data-testid", "data-test-id", "data-color", "data-colour", "data-price", "data-sku"}
)


class SynthesisResult(BaseModel):
    """Result returned by per-domain LLM rule synthesis."""

    status: str
    domain: str
    site_rules_path: str | None = None
    model: str
    target_fields: list[str] = Field(default_factory=list)
    before_filled: int = 0
    after_filled: int = 0
    notes: str | None = None
    error: str | None = None


def detect_extraction_gaps(
    qa_report: ExtractionQAReport,
    threshold_pct: float = 50.0,
) -> list[str]:
    """Return ordered list of missing required fields and low-fill core fields."""
    gaps: list[str] = []
    for missing_list in qa_report.missing_required_by_url.values():
        for fname in missing_list:
            if fname not in gaps:
                gaps.append(fname)
    for fname in CORE_AUDIT_FIELDS:
        rate = qa_report.field_fill_rates_pct.get(fname)
        if rate is not None and rate < threshold_pct and fname not in gaps:
            gaps.append(fname)
    return gaps


def should_synthesize(qa_report: ExtractionQAReport, threshold_pct: float = 50.0) -> bool:
    """Decide whether a run has enough deterministic extraction gaps to invoke LLM rule synthesis."""
    if qa_report.total_pages == 0:
        return False
    if qa_report.pages_with_missing_required > 0:
        return True
    specs_rate = qa_report.field_fill_rates_pct.get("specifications")
    if specs_rate is not None and specs_rate < threshold_pct:
        return True
    low_core = sum(
        1
        for f in CORE_AUDIT_FIELDS
        if qa_report.field_fill_rates_pct.get(f, 100.0) < threshold_pct
    )
    return low_core >= 2


def prune_html_for_llm(html_content: str, max_dom_chars: int = 28000) -> dict[str, Any]:
    """Compress a raw PDP HTML snapshot into compact DOM + structured script summaries."""
    soup = BeautifulSoup(html_content, "lxml")

    json_ld_snippets: list[str] = []
    for sc in soup.find_all("script", type=re.compile(r"ld\+json", re.I)):
        txt = re.sub(r"\s+", " ", (sc.string or sc.get_text() or "")).strip()
        if txt:
            json_ld_snippets.append(txt[:2000])

    _detail_key_re = re.compile(
        r'"(?:sizeAndFit|size_and_fit|careInfo|care_info|careInstructions|aboutMe|about_me|'
        r'materialComposition|materials|composition|measurements|productType|fitInfo)"\s*:',
        re.I,
    )
    data_scripts: list[dict[str, str]] = []
    for sc in soup.find_all("script"):
        if sc.get("type") and "ld+json" in str(sc.get("type")).lower():
            continue
        raw = (sc.string or sc.get_text() or "").strip()
        if not raw or len(raw) < 20:
            continue
        sid = str(sc.get("id") or "")
        low = raw[:1500].lower()
        has_detail_keys = bool(_detail_key_re.search(raw))
        if sid or has_detail_keys or any(tok in low for tok in ('"sku"', '"price"', '"offers"', '"sizes"', '"color"')):
            snippet = re.sub(r"\s+", " ", raw)[:3000]
            # Preserve embedded product-detail windows even when a script is > 3,000 chars long
            if has_detail_keys and len(raw) > 3000:
                extra_windows: list[str] = []
                last_end = 0
                for dm in _detail_key_re.finditer(raw):
                    if dm.start() < last_end:
                        continue
                    w_start = max(0, dm.start() - 250)
                    w_end = min(len(raw), dm.end() + 900)
                    last_end = w_end
                    extra_windows.append(re.sub(r"\s+", " ", raw[w_start:w_end]))
                    if sum(len(w) for w in extra_windows) >= 4000:
                        break
                if extra_windows:
                    snippet = snippet[:1500] + " ... " + " | ".join(extra_windows)[:4000]
            data_scripts.append(
                {
                    "id": sid,
                    "snippet": snippet,
                }
            )
        if len(data_scripts) >= 4:
            break

    # Strip non-content noise before serializing DOM structure
    for tag in soup.find_all(["script", "style", "svg", "noscript", "iframe", "header", "nav", "footer"]):
        tag.decompose()
    for comment in soup.find_all(string=lambda t: isinstance(t, Comment)):
        comment.extract()

    for tag in soup.find_all(True):
        attrs = dict(tag.attrs)
        cleaned_attrs: dict[str, Any] = {}
        for k, v in attrs.items():
            kl = k.lower()
            if kl in _KEEP_ATTRS or kl in _KEEP_DATA_ATTRS:
                cleaned_attrs[k] = v
        tag.attrs = cleaned_attrs

    body = soup.body or soup
    dom_str = re.sub(r"\s+", " ", str(body)).strip()
    if len(dom_str) > max_dom_chars:
        dom_str = dom_str[:max_dom_chars] + " ...[TRUNCATED]"

    return {
        "json_ld_snippets": "\n".join(json_ld_snippets)[:4000],
        "data_scripts": data_scripts,
        "dom_html": dom_str,
    }


def _strip_json_fences(raw_text: str) -> str:
    txt = raw_text.strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json|yaml)?\s*", "", txt, flags=re.I)
        txt = re.sub(r"\s*```$", "", txt)
    return txt.strip()


def validate_and_sanitize_override(
    raw_payload: dict[str, Any],
    sample_soups: list[BeautifulSoup],
) -> dict[str, Any]:
    """Filter synthesized rule payload to safe source types and syntactically valid selectors/regexes."""
    clean_kv_rules: list[dict[str, str]] = []
    for item in raw_payload.get("spec_kv_rules") or []:
        if not isinstance(item, dict):
            continue
        cont = str(item.get("container") or "").strip()
        k_sel = str(item.get("key_selector") or "").strip()
        v_sel = str(item.get("value_selector") or "").strip()
        if not (cont and k_sel and v_sel):
            continue
        try:
            if sample_soups:
                sample_soups[0].select(cont)
                sample_soups[0].select(k_sel)
                sample_soups[0].select(v_sel)
        except Exception:
            continue
        clean_kv_rules.append(
            {"container": cont, "key_selector": k_sel, "value_selector": v_sel}
        )

    clean_fields: dict[str, Any] = {}
    raw_fields = raw_payload.get("fields") or {}
    if isinstance(raw_fields, dict):
        for fname, fspec in raw_fields.items():
            if not isinstance(fspec, dict) or not fname.strip():
                continue
            valid_sources: list[dict[str, Any]] = []
            for src in fspec.get("sources") or []:
                if not isinstance(src, dict):
                    continue
                stype = str(src.get("type") or "").strip()
                if stype not in _ALLOWED_SOURCE_TYPES:
                    continue
                if fname.strip() == "specifications" and stype not in {"css_kv", "pre_extracted", "script_json"}:
                    continue
                if stype in {"css", "css_all"}:
                    sel = str(src.get("selector") or "").strip()
                    if not sel:
                        continue
                    try:
                        if sample_soups:
                            sample_soups[0].select(sel)
                    except Exception:
                        continue
                if stype == "css_kv":
                    try:
                        if sample_soups:
                            sample_soups[0].select(str(src.get("container") or ""))
                            sample_soups[0].select(str(src.get("key_selector") or ""))
                            sample_soups[0].select(str(src.get("value_selector") or ""))
                    except Exception:
                        continue
                if stype == "xpath":
                    expr = str(src.get("expr") or "").strip()
                    if not expr:
                        continue
                    # Reject brittle product-specific literal text predicates like contains(text(), "Treat with")
                    if re.search(
                        r"contains\s*\([^)]*(?:text\(\)|normalize-space\(\s*(?:text\(\)|\.)?\s*\))",
                        expr,
                        re.I,
                    ):
                        continue
                if stype in {"regex", "evidence_regex", "script_json"}:
                    pats = list(src.get("patterns") or [])
                    if src.get("pattern"):
                        pats.append(src["pattern"])
                    if src.get("regex"):
                        pats.append(src["regex"])
                    bad_re = False
                    for p in pats:
                        try:
                            re.compile(str(p))
                        except re.error:
                            bad_re = True
                            break
                    if bad_re:
                        continue
                valid_sources.append(dict(src))

            if not valid_sources:
                continue

            entry: dict[str, Any] = {"sources": valid_sources}
            field_key = fname.strip()
            raw_transforms = fspec.get("transforms")
            if isinstance(raw_transforms, list):
                safe_t = [
                    str(t)
                    for t in raw_transforms
                    if str(t) in _TRANSFORMS or str(t).startswith("regex:")
                ]
            else:
                safe_t = []

            if field_key in _NUMERIC_FIELDS:
                fixed_t: list[str] = []
                for t in safe_t:
                    mapped = "parse_float" if t == "parse_currency" else t
                    if mapped not in fixed_t:
                        fixed_t.append(mapped)
                if field_key in {"price", "original_price"} and "parse_float" not in fixed_t:
                    fixed_t.append("parse_float")
                safe_t = fixed_t
            elif field_key == "currency":
                safe_t = [t for t in safe_t if t != "parse_float"]

            if safe_t:
                entry["transforms"] = safe_t
            if "required" in fspec:
                entry["required"] = bool(fspec["required"])
            clean_fields[field_key] = entry

    return {
        "spec_kv_rules": clean_kv_rules,
        "fields": clean_fields,
        "notes": str(raw_payload.get("notes") or "").strip(),
    }


_SYSTEM_PROMPT = """You are a senior web-scraping rule engineer generating declarative extraction overrides for e-commerce Product Detail Pages (PDPs) across ANY retail vertical (apparel, footwear, electronics, beauty, homeware, sporting goods, accessories, etc.).
Return ONLY a valid JSON object (no markdown prose) with this schema:
{
  "notes": "short 1-line summary of the category/DOM/script pattern discovered",
  "spec_kv_rules": [
    {"container": "CSS selector for each spec/attribute row", "key_selector": "CSS relative to container", "value_selector": "CSS relative to container"}
  ],
  "fields": {
    "<field_name>": {
      "sources": [ ...ordered fallback source dicts... ],
      "transforms": ["optional transform names: strip, normalize_whitespace, parse_float, parse_currency, absolute_url, clean_dict, dedupe_list"]
    }
  }
}

Allowed source types ONLY (never emit "custom"):
- {"type": "css", "selector": "...", "attr": "optional attribute name"}
- {"type": "css_all", "selector": "...", "attr": "optional attribute name"} -> list of non-empty texts/attrs
- {"type": "css_kv", "container": "...", "key_selector": "...", "value_selector": "..."} -> dict of key:value specs
- {"type": "script_json", "script_id": "optional id", "regex": "optional regex with capture group 1", "path": "dot.path.to.value"}
- {"type": "json_ld", "path": "Product.brand.name"}
- {"type": "meta", "name": "og:title"}
- {"type": "xpath", "expr": "..."}
- {"type": "regex", "pattern": "..."}
- {"type": "spec_table", "key_contains": ["material", "weight", "dimensions", "fabric"], "join_all": true}
- {"type": "evidence_regex", "patterns": ["..."]}

STRICT FIELD TYPE CONSTRAINTS:
- `specifications` MUST produce a `dict[str, str]` (use `spec_kv_rules` or `css_kv`; NEVER emit `css_all` or `css` returning a list/string for `specifications` — plain bullet lists belong in `description`, or omit `specifications` if only flat bullets exist).
- `sizes`, `available_colours`, `gallery_images` MUST produce a `list[str]` (use `css_all` or `script_json`).
- All other fields (`product_name`, `brand`, `sku`, `retailer_product_type`, `price`, `original_price`, `currency`, `colour`, `rating`, `review_count`, `material_composition`, `care_instructions`, `description`) MUST produce a single scalar value (`css`, `meta`, `json_ld`, `script_json`, `spec_table`, `regex`).
- Numeric transforms rule (CRITICAL): `price`, `original_price`, `rating`, and `review_count` MUST use `parse_float` (which extracts numeric values like `"£48.00"` -> `48.0`). NEVER use `parse_currency` on `price` or `original_price` — `parse_currency` returns ISO currency codes (`"GBP"`, `"USD"`) and belongs ONLY on `currency`.

Capture EVERY product attribute present on this site for its category — not only apparel/fashion fields. Inspect DOM accordions, feature lists, specification tables, variant selectors, and inline JSON payloads (`__NEXT_DATA__`, JSON-LD, product state scripts). Prefer clean semantic selectors over fragile hashed CSS classes, and NEVER emit brittle product-specific literal text XPaths like `contains(text(), "Treat with")` that only match one item."""


class OpenAIRuleSynthesizer:
    """OpenAI Chat Completions client generating site-specific YAML rule overrides."""

    def __init__(
        self,
        config: LLMConfig | None = None,
        cost_tracker: RunCostTracker | None = None,
    ) -> None:
        self.config = config or LLMConfig()
        self.cost_tracker = cost_tracker

    def synthesize(
        self,
        *,
        domain: str,
        target_fields: list[str],
        sample_url: str,
        pruned_sample: dict[str, Any],
        current_extracted: dict[str, Any],
    ) -> dict[str, Any]:
        if not self.config.configured:
            raise RuntimeError("OPENAI_API_KEY is not configured in environment or .env")

        user_prompt = json.dumps(
            {
                "domain": domain,
                "sample_url": sample_url,
                "target_fields_to_fix": target_fields,
                "currently_extracted_fields": current_extracted,
                "json_ld_snippets": pruned_sample.get("json_ld_snippets", ""),
                "data_scripts": pruned_sample.get("data_scripts", []),
                "pruned_dom_html": pruned_sample.get("dom_html", ""),
            },
            ensure_ascii=False,
        )

        endpoint = f"{self.config.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }
        brain_model = self.config.effective_brain_model
        payload: dict[str, Any] = {
            "model": brain_model,
            "reasoning_effort": self.config.reasoning_effort,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        }

        t0 = time.perf_counter()
        resp = requests.post(
            endpoint,
            headers=headers,
            json=payload,
            timeout=self.config.timeout_seconds,
        )
        # Some OpenAI-compatible gateways reject reasoning_effort; retry cleanly without it on 400
        if resp.status_code == 400 and "reasoning_effort" in resp.text:
            payload.pop("reasoning_effort", None)
            resp = requests.post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=self.config.timeout_seconds,
            )

        if resp.status_code >= 400:
            raise RuntimeError(
                f"OpenAI API error {resp.status_code} ({brain_model}): {resp.text[:300]}"
            )

        data = resp.json()
        if self.cost_tracker is not None:
            self.cost_tracker.record_call(
                step_key="deep_page_read",
                operation="rule_synthesis",
                model_requested=brain_model,
                model_response=str(data.get("model") or brain_model),
                raw_usage=data.get("usage"),
                latency_ms=int((time.perf_counter() - t0) * 1000),
            )
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("OpenAI response contained no choices")
        content = ((choices[0].get("message") or {}).get("content")) or ""
        cleaned = _strip_json_fences(content)
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Model returned invalid JSON rule payload: {exc}") from exc
        if not isinstance(parsed, dict):
            raise RuntimeError("Model rule payload must be a JSON object")
        return parsed


def _read_html_snapshot(path: Path) -> str:
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as gz:
            return gz.read()
    return path.read_text(encoding="utf-8", errors="replace")


def _count_filled_targets(
    pages: list[Any],
    rules: dict[str, Any],
    targets: list[str],
) -> int:
    total = 0
    for page in pages:
        apply_site_kv_rules(page, rules)
        fields, _ = evaluate_rules(page, rules)
        for fname in targets:
            val = page.specifications if fname == "specifications" else fields.get(fname)
            if fname in _NUMERIC_FIELDS:
                if transform_parse_float(val) is not None:
                    total += 1
            elif val is not None and val != "" and val != {} and val != []:
                total += 1
    return total


def synthesize_site_rules_for_run(
    run_ctx: RunContext,
    *,
    base_rules_path: Path | None = None,
    site_rules_dir: Path | None = None,
    output_path: Path | None = None,
    llm_config: LLMConfig | None = None,
    force: bool = False,
    always_run: bool = False,
    on_event: Callable[[str], None] | None = None,
    cost_tracker: RunCostTracker | None = None,
) -> SynthesisResult:
    """
    Synthesize and benchmark a YAML rule override from locally cached HTML snapshots.
    """
    def _emit(msg: str) -> None:
        if on_event is not None:
            on_event(msg)

    cfg = llm_config or LLMConfig()
    if not run_ctx.fetch_manifest_path.exists():
        raise FileNotFoundError(f"Fetch manifest not found: {run_ctx.fetch_manifest_path}")

    samples: list[tuple[str, Path]] = []
    for line in run_ctx.fetch_manifest_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("ok") and rec.get("html_path") and rec.get("url"):
            html_file = run_ctx.run_dir / rec["html_path"]
            if html_file.exists():
                samples.append((rec["url"], html_file))

    brain_model = cfg.effective_brain_model
    if not samples:
        return SynthesisResult(
            status="no_samples",
            domain="unknown-site",
            model=brain_model,
            error="No cached HTML files found in fetch_manifest.jsonl",
        )

    first_url = samples[0][0]
    domain = domain_key_from_url(first_url)
    target_path = output_path or site_rules_path_for_url(first_url, site_rules_dir=site_rules_dir)

    if target_path.exists() and not force:
        return SynthesisResult(
            status="skipped_existing",
            domain=domain,
            site_rules_path=str(target_path),
            model=brain_model,
            notes=f"Reusing existing cached site rules: {target_path.name}",
        )

    if not cfg.configured:
        return SynthesisResult(
            status="skipped_no_api_key",
            domain=domain,
            site_rules_path=str(target_path),
            model=brain_model,
            notes="OPENAI_API_KEY not configured in .env; skipping LLM rule synthesis.",
        )

    base_rules = load_rules(base_rules_path or DEFAULT_RULES_PATH)
    benchmark_samples = samples[:3]
    bench_pages = [
        parse_html_page(u, _read_html_snapshot(p))
        for u, p in benchmark_samples
    ]

    qa_existing: ExtractionQAReport | None = None
    if run_ctx.extraction_qa_path.exists():
        try:
            qa_existing = ExtractionQAReport.model_validate_json(
                run_ctx.extraction_qa_path.read_text(encoding="utf-8")
            )
        except Exception:
            qa_existing = None

    gap_fields = detect_extraction_gaps(qa_existing) if qa_existing else list(CORE_AUDIT_FIELDS)
    if always_run:
        target_fields = list(
            dict.fromkeys(
                list(gap_fields)
                + list(CORE_AUDIT_FIELDS)
                + ["retailer_product_type", "available_colours", "rating", "review_count"]
            )
        )
    else:
        target_fields = gap_fields or list(CORE_AUDIT_FIELDS)

    before_filled = _count_filled_targets(bench_pages, base_rules, target_fields)

    # Pick sample page with fewest filled targets for prompt context
    worst_idx = 0
    worst_count = 10**9
    worst_extracted: dict[str, Any] = {}
    for idx, page in enumerate(bench_pages):
        extracted, _ = evaluate_rules(page, base_rules)
        cnt = sum(
            1
            for f in target_fields
            if (page.specifications if f == "specifications" else extracted.get(f))
            not in (None, "", {}, [])
        )
        if cnt < worst_count:
            worst_count = cnt
            worst_idx = idx
            worst_extracted = {
                f: (page.specifications if f == "specifications" else extracted.get(f))
                for f in target_fields
            }

    worst_url, worst_path = benchmark_samples[worst_idx]
    pruned = prune_html_for_llm(_read_html_snapshot(worst_path))
    _emit(f"Calling {brain_model} once for {domain} to synthesize rules for: {', '.join(target_fields)}")

    tracker = cost_tracker or RunCostTracker(run_ctx)
    synthesizer = OpenAIRuleSynthesizer(cfg, cost_tracker=tracker)
    raw_override = synthesizer.synthesize(
        domain=domain,
        target_fields=target_fields,
        sample_url=worst_url,
        pruned_sample=pruned,
        current_extracted=worst_extracted,
    )
    sanitized = validate_and_sanitize_override(raw_override, [p.soup for p in bench_pages[:1]])

    if not sanitized["fields"] and not sanitized["spec_kv_rules"]:
        return SynthesisResult(
            status="skipped_no_improvement",
            domain=domain,
            model=brain_model,
            target_fields=target_fields,
            before_filled=before_filled,
            after_filled=before_filled,
            notes="Model did not produce any valid rules for this DOM.",
        )

    tmp_override_path = run_ctx.run_dir / "_candidate_site_rules.yaml"
    candidate_doc = {
        "domain": domain,
        "generated_by_model": brain_model,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "notes": sanitized.get("notes") or "",
        "spec_kv_rules": sanitized["spec_kv_rules"],
        "fields": sanitized["fields"],
    }
    tmp_override_path.write_text(
        yaml.safe_dump(candidate_doc, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    try:
        from darkdata_scraper.extraction.content_extractor import build_product_record

        merged_rules = load_rules(base_rules_path or DEFAULT_RULES_PATH, site_override_path=tmp_override_path)
        fresh_pages = [
            parse_html_page(u, _read_html_snapshot(p))
            for u, p in benchmark_samples
        ]
        # Validate every benchmark sample against ProductRecord schema before persisting rules
        for (b_url, b_path), page in zip(benchmark_samples, fresh_pages):
            apply_site_kv_rules(page, merged_rules)
            ext, miss = evaluate_rules(page, merged_rules)
            build_product_record(
                b_url,
                {"html_path": str(b_path), "final_url": b_url},
                page,
                ext,
                miss,
                {},
            )
        fresh_pages_clean = [
            parse_html_page(u, _read_html_snapshot(p))
            for u, p in benchmark_samples
        ]
        after_filled = _count_filled_targets(fresh_pages_clean, merged_rules, target_fields)
    except Exception as exc:
        _emit(f"Synthesized rules for {domain} failed schema validation ({exc}); discarding.")
        return SynthesisResult(
            status="skipped_validation_error",
            domain=domain,
            model=brain_model,
            target_fields=target_fields,
            before_filled=before_filled,
            after_filled=before_filled,
            error=str(exc),
            notes="Synthesized rules failed ProductRecord schema validation.",
        )
    finally:
        if tmp_override_path.exists():
            tmp_override_path.unlink()

    if (after_filled < before_filled) or (after_filled <= before_filled and not (force or always_run)):
        _emit(
            f"Synthesized rules for {domain} did not improve benchmark fill ({before_filled} -> {after_filled}); discarding."
        )
        return SynthesisResult(
            status="skipped_no_improvement",
            domain=domain,
            model=brain_model,
            target_fields=target_fields,
            before_filled=before_filled,
            after_filled=after_filled,
            notes=sanitized.get("notes") or "No measurable improvement over deterministic rules.",
        )

    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(
        yaml.safe_dump(candidate_doc, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    _emit(
        f"Saved cached site rules to {target_path.name} (benchmark targets {before_filled} -> {after_filled})"
    )
    return SynthesisResult(
        status="synthesized",
        domain=domain,
        site_rules_path=str(target_path),
        model=brain_model,
        target_fields=target_fields,
        before_filled=before_filled,
        after_filled=after_filled,
        notes=sanitized.get("notes") or "",
    )
