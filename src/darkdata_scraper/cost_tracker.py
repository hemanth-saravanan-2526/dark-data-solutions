"""Backend-only per-run LLM token usage tracking and GPT-5.6 Luna cost reporting."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field

from darkdata_scraper.config import RunContext

PIPELINE_STEPS: tuple[dict[str, Any], ...] = (
    {
        "step_number": 1,
        "step_key": "smart_sampling",
        "step_name": "Smart Sampling",
        "notes": "Deterministic category crawl & stratified sampling (no LLM calls).",
    },
    {
        "step_number": 2,
        "step_key": "deep_page_read",
        "step_name": "Deep Page Read",
        "notes": "PDP HTML fetch & per-run LLM extraction rule synthesis.",
    },
    {
        "step_number": 3,
        "step_key": "dark_data_detection",
        "step_name": "Dark Data Detection",
        "notes": "Category schema & filter gap discovery.",
    },
    {
        "step_number": 4,
        "step_key": "enrichment",
        "step_name": "Enrichment",
        "notes": "Batched product audit (today dark data) + grounded attribute enrichment.",
    },
    {
        "step_number": 5,
        "step_key": "search_stress_test",
        "step_name": "Search Stress Test",
        "notes": "Shopper search query generation & live top-10 result grading.",
    },
    {
        "step_number": 6,
        "step_key": "impact_report",
        "step_name": "Impact Report",
        "notes": "Executive key findings synthesis & deterministic report exports.",
    },
)

_STEP_BY_KEY: dict[str, dict[str, Any]] = {
    entry["step_key"]: entry for entry in PIPELINE_STEPS
}


class ModelPricing(BaseModel):
    """Token pricing rates for GPT-5.6 Luna (USD per 1M tokens)."""

    model_name: str = "gpt-5.6-luna"
    currency: str = "USD"
    input_per_1m_usd: float = 0.20
    cached_input_per_1m_usd: float = 0.02
    cache_write_multiplier: float = 1.25  # $0.25 / 1M uncached base
    output_per_1m_usd: float = 1.20
    long_context_threshold_tokens: int = 272_000
    long_context_input_multiplier: float = 2.0
    long_context_output_multiplier: float = 1.5

    @property
    def cache_write_per_1m_usd(self) -> float:
        return round(self.input_per_1m_usd * self.cache_write_multiplier, 8)


class TokenUsage(BaseModel):
    """Normalized token usage extracted from a single OpenAI API response."""

    prompt_tokens: int = 0
    uncached_input_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    usage_missing: bool = False


class CallCostBreakdown(BaseModel):
    """Itemized USD cost breakdown for a single LLM call."""

    long_context_tier: bool = False
    effective_input_per_1m_usd: float = 0.0
    effective_cached_input_per_1m_usd: float = 0.0
    effective_cache_write_per_1m_usd: float = 0.0
    effective_output_per_1m_usd: float = 0.0
    input_cost_usd: float = 0.0
    cached_input_cost_usd: float = 0.0
    cache_write_cost_usd: float = 0.0
    output_cost_usd: float = 0.0
    total_cost_usd: float = 0.0


class LLMUsageEvent(BaseModel):
    """One recorded LLM request + computed cost stored in llm_usage_events.jsonl."""

    ts: str
    run_id: str
    step_number: int
    step_key: str
    step_name: str
    operation: str
    model_requested: str
    model_response: str | None = None
    status: str = "ok"
    latency_ms: int = 0
    error: str | None = None
    prompt_tokens: int = 0
    uncached_input_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    usage_missing: bool = False
    long_context_tier: bool = False
    input_cost_usd: float = 0.0
    cached_input_cost_usd: float = 0.0
    cache_write_cost_usd: float = 0.0
    output_cost_usd: float = 0.0
    total_cost_usd: float = 0.0


class OperationCostBreakdown(BaseModel):
    """Cost & token rollup for one named operation within a step."""

    operation: str
    llm_calls: int = 0
    prompt_tokens: int = 0
    uncached_input_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    input_cost_usd: float = 0.0
    cached_input_cost_usd: float = 0.0
    cache_write_cost_usd: float = 0.0
    output_cost_usd: float = 0.0
    total_cost_usd: float = 0.0
    latency_ms: int = 0


class StepCostSummary(BaseModel):
    """Aggregated cost & token summary for one of the 6 pipeline steps."""

    step_number: int
    step_key: str
    step_name: str
    notes: str = ""
    llm_calls: int = 0
    prompt_tokens: int = 0
    uncached_input_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    input_cost_usd: float = 0.0
    cached_input_cost_usd: float = 0.0
    cache_write_cost_usd: float = 0.0
    output_cost_usd: float = 0.0
    total_cost_usd: float = 0.0
    share_of_total_cost_pct: float = 0.0
    long_context_calls: int = 0
    usage_missing_calls: int = 0
    latency_ms: int = 0
    operations: list[OperationCostBreakdown] = Field(default_factory=list)


class RunCostTotals(BaseModel):
    """Total LLM calls, tokens, and USD costs for the entire run."""

    total_llm_calls: int = 0
    prompt_tokens: int = 0
    uncached_input_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    input_cost_usd: float = 0.0
    cached_input_cost_usd: float = 0.0
    cache_write_cost_usd: float = 0.0
    output_cost_usd: float = 0.0
    total_cost_usd: float = 0.0
    avg_cost_per_call_usd: float = 0.0
    avg_cost_per_product_usd: float = 0.0
    long_context_calls: int = 0
    usage_missing_calls: int = 0
    total_latency_ms: int = 0


class RunCostReport(BaseModel):
    """Complete backend cost report for a single run."""

    run_id: str
    generated_at: str
    run_status: str = "completed"
    sample_size: int | None = None
    pricing: ModelPricing = Field(default_factory=ModelPricing)
    steps: list[StepCostSummary] = Field(default_factory=list)
    totals: RunCostTotals = Field(default_factory=RunCostTotals)
    calls: list[LLMUsageEvent] = Field(default_factory=list)


def _as_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def extract_token_usage(raw_usage: dict[str, Any] | None) -> TokenUsage:
    """Normalize OpenAI Chat Completions or Responses API usage dicts safely."""
    if not isinstance(raw_usage, dict) or not raw_usage:
        return TokenUsage(usage_missing=True)

    prompt_tokens = _as_int(
        raw_usage.get("prompt_tokens")
        if raw_usage.get("prompt_tokens") is not None
        else raw_usage.get("input_tokens")
    )
    completion_tokens = _as_int(
        raw_usage.get("completion_tokens")
        if raw_usage.get("completion_tokens") is not None
        else raw_usage.get("output_tokens")
    )

    prompt_details = (
        raw_usage.get("prompt_tokens_details")
        if isinstance(raw_usage.get("prompt_tokens_details"), dict)
        else raw_usage.get("input_tokens_details")
        if isinstance(raw_usage.get("input_tokens_details"), dict)
        else {}
    )
    completion_details = (
        raw_usage.get("completion_tokens_details")
        if isinstance(raw_usage.get("completion_tokens_details"), dict)
        else raw_usage.get("output_tokens_details")
        if isinstance(raw_usage.get("output_tokens_details"), dict)
        else {}
    )

    raw_cached = _as_int(
        prompt_details.get("cached_tokens")
        if prompt_details.get("cached_tokens") is not None
        else raw_usage.get("cached_input_tokens")
    )
    raw_cache_write = _as_int(
        prompt_details.get("cache_creation_tokens")
        if prompt_details.get("cache_creation_tokens") is not None
        else prompt_details.get("cache_write_tokens")
        if prompt_details.get("cache_write_tokens") is not None
        else raw_usage.get("cache_creation_input_tokens")
    )
    reasoning_tokens = _as_int(completion_details.get("reasoning_tokens"))

    cached_input_tokens = max(0, min(raw_cached, prompt_tokens))
    cache_write_tokens = max(0, min(raw_cache_write, max(0, prompt_tokens - cached_input_tokens)))
    uncached_input_tokens = max(0, prompt_tokens - cached_input_tokens - cache_write_tokens)

    raw_total = _as_int(raw_usage.get("total_tokens"))
    total_tokens = raw_total if raw_total > 0 else (prompt_tokens + completion_tokens)

    return TokenUsage(
        prompt_tokens=prompt_tokens,
        uncached_input_tokens=uncached_input_tokens,
        cached_input_tokens=cached_input_tokens,
        cache_write_tokens=cache_write_tokens,
        completion_tokens=completion_tokens,
        reasoning_tokens=reasoning_tokens,
        total_tokens=total_tokens,
        usage_missing=False,
    )


def calculate_call_cost(
    usage: TokenUsage,
    pricing: ModelPricing | None = None,
) -> CallCostBreakdown:
    """Compute itemized USD cost for one LLM request using GPT-5.6 Luna pricing rules."""
    cfg = pricing or ModelPricing()
    long_context_tier = usage.prompt_tokens > cfg.long_context_threshold_tokens
    in_mult = cfg.long_context_input_multiplier if long_context_tier else 1.0
    out_mult = cfg.long_context_output_multiplier if long_context_tier else 1.0

    eff_input = round(cfg.input_per_1m_usd * in_mult, 8)
    eff_cached = round(cfg.cached_input_per_1m_usd * in_mult, 8)
    eff_cache_write = round(cfg.cache_write_per_1m_usd * in_mult, 8)
    eff_output = round(cfg.output_per_1m_usd * out_mult, 8)

    input_cost = round((usage.uncached_input_tokens / 1_000_000.0) * eff_input, 8)
    cached_cost = round((usage.cached_input_tokens / 1_000_000.0) * eff_cached, 8)
    cache_write_cost = round((usage.cache_write_tokens / 1_000_000.0) * eff_cache_write, 8)
    # OpenAI completion_tokens already includes reasoning_tokens; never double-bill.
    output_cost = round((usage.completion_tokens / 1_000_000.0) * eff_output, 8)
    total_cost = round(input_cost + cached_cost + cache_write_cost + output_cost, 8)

    return CallCostBreakdown(
        long_context_tier=long_context_tier,
        effective_input_per_1m_usd=eff_input,
        effective_cached_input_per_1m_usd=eff_cached,
        effective_cache_write_per_1m_usd=eff_cache_write,
        effective_output_per_1m_usd=eff_output,
        input_cost_usd=input_cost,
        cached_input_cost_usd=cached_cost,
        cache_write_cost_usd=cache_write_cost,
        output_cost_usd=output_cost,
        total_cost_usd=total_cost,
    )


class RunCostTracker:
    """Thread-safe per-run LLM cost ledger and 6-step report generator."""

    def __init__(
        self,
        run_ctx: RunContext,
        pricing: ModelPricing | None = None,
    ) -> None:
        self.run_ctx = run_ctx
        self.pricing = pricing or ModelPricing()
        self._lock = threading.Lock()

    def record_call(
        self,
        *,
        step_key: str,
        operation: str,
        model_requested: str,
        model_response: str | None = None,
        raw_usage: dict[str, Any] | None = None,
        latency_ms: int = 0,
        status: str = "ok",
        error: str | None = None,
    ) -> LLMUsageEvent:
        """Compute cost for a completed LLM call and append it to llm_usage_events.jsonl."""
        step_meta = _STEP_BY_KEY.get(step_key)
        step_number = int(step_meta["step_number"]) if step_meta else 0
        step_name = str(step_meta["step_name"]) if step_meta else step_key

        usage = extract_token_usage(raw_usage)
        cost = calculate_call_cost(usage, self.pricing)

        event = LLMUsageEvent(
            ts=datetime.now(timezone.utc).isoformat(),
            run_id=self.run_ctx.run_id,
            step_number=step_number,
            step_key=step_key,
            step_name=step_name,
            operation=operation,
            model_requested=model_requested,
            model_response=model_response,
            status=status,
            latency_ms=max(0, int(latency_ms)),
            error=error,
            prompt_tokens=usage.prompt_tokens,
            uncached_input_tokens=usage.uncached_input_tokens,
            cached_input_tokens=usage.cached_input_tokens,
            cache_write_tokens=usage.cache_write_tokens,
            completion_tokens=usage.completion_tokens,
            reasoning_tokens=usage.reasoning_tokens,
            total_tokens=usage.total_tokens,
            usage_missing=usage.usage_missing,
            long_context_tier=cost.long_context_tier,
            input_cost_usd=cost.input_cost_usd,
            cached_input_cost_usd=cost.cached_input_cost_usd,
            cache_write_cost_usd=cost.cache_write_cost_usd,
            output_cost_usd=cost.output_cost_usd,
            total_cost_usd=cost.total_cost_usd,
        )

        with self._lock:
            self.run_ctx.run_dir.mkdir(parents=True, exist_ok=True)
            with self.run_ctx.llm_usage_events_path.open("a", encoding="utf-8") as fh:
                fh.write(event.model_dump_json() + "\n")

        return event

    def load_events(self) -> list[LLMUsageEvent]:
        """Load all logged LLM usage events from disk in chronological order."""
        path = self.run_ctx.llm_usage_events_path
        if not path.exists():
            return []
        events: list[LLMUsageEvent] = []
        for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                events.append(LLMUsageEvent.model_validate_json(line))
            except Exception:
                continue
        return events

    def _infer_sample_size(self) -> int | None:
        if self.run_ctx.extracted_jsonl_path.exists():
            cnt = sum(
                1
                for ln in self.run_ctx.extracted_jsonl_path.read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()
                if ln.strip()
            )
            if cnt > 0:
                return cnt
        if self.run_ctx.sampled_meta_path.exists():
            cnt = sum(
                1
                for ln in self.run_ctx.sampled_meta_path.read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()
                if ln.strip()
            )
            if cnt > 0:
                return cnt
        return None

    def build_report(
        self,
        *,
        run_status: str = "completed",
        sample_size: int | None = None,
    ) -> RunCostReport:
        """Aggregate all logged LLM usage events into a 6-step + total run report."""
        events = self.load_events()
        resolved_sample_size = (
            sample_size if sample_size is not None else self._infer_sample_size()
        )

        events_by_step: dict[str, list[LLMUsageEvent]] = {
            entry["step_key"]: [] for entry in PIPELINE_STEPS
        }
        for ev in events:
            if ev.step_key in events_by_step:
                events_by_step[ev.step_key].append(ev)

        total_cost_sum = sum(ev.total_cost_usd for ev in events)
        steps: list[StepCostSummary] = []

        for meta in PIPELINE_STEPS:
            s_key = str(meta["step_key"])
            step_events = events_by_step.get(s_key, [])

            op_buckets: dict[str, list[LLMUsageEvent]] = {}
            for ev in step_events:
                op_buckets.setdefault(ev.operation, []).append(ev)

            operations: list[OperationCostBreakdown] = []
            for op_name, op_evs in op_buckets.items():
                op_in = round(sum(e.input_cost_usd for e in op_evs), 8)
                op_cached = round(sum(e.cached_input_cost_usd for e in op_evs), 8)
                op_cw = round(sum(e.cache_write_cost_usd for e in op_evs), 8)
                op_out = round(sum(e.output_cost_usd for e in op_evs), 8)
                operations.append(
                    OperationCostBreakdown(
                        operation=op_name,
                        llm_calls=len(op_evs),
                        prompt_tokens=sum(e.prompt_tokens for e in op_evs),
                        uncached_input_tokens=sum(e.uncached_input_tokens for e in op_evs),
                        cached_input_tokens=sum(e.cached_input_tokens for e in op_evs),
                        cache_write_tokens=sum(e.cache_write_tokens for e in op_evs),
                        completion_tokens=sum(e.completion_tokens for e in op_evs),
                        reasoning_tokens=sum(e.reasoning_tokens for e in op_evs),
                        total_tokens=sum(e.total_tokens for e in op_evs),
                        input_cost_usd=op_in,
                        cached_input_cost_usd=op_cached,
                        cache_write_cost_usd=op_cw,
                        output_cost_usd=op_out,
                        total_cost_usd=round(op_in + op_cached + op_cw + op_out, 8),
                        latency_ms=sum(e.latency_ms for e in op_evs),
                    )
                )

            s_in = round(sum(e.input_cost_usd for e in step_events), 8)
            s_cached = round(sum(e.cached_input_cost_usd for e in step_events), 8)
            s_cw = round(sum(e.cache_write_cost_usd for e in step_events), 8)
            s_out = round(sum(e.output_cost_usd for e in step_events), 8)
            s_total = round(s_in + s_cached + s_cw + s_out, 8)
            share_pct = (
                round((s_total / total_cost_sum) * 100.0, 2)
                if total_cost_sum > 0
                else 0.0
            )

            steps.append(
                StepCostSummary(
                    step_number=int(meta["step_number"]),
                    step_key=s_key,
                    step_name=str(meta["step_name"]),
                    notes=str(meta["notes"]),
                    llm_calls=len(step_events),
                    prompt_tokens=sum(e.prompt_tokens for e in step_events),
                    uncached_input_tokens=sum(e.uncached_input_tokens for e in step_events),
                    cached_input_tokens=sum(e.cached_input_tokens for e in step_events),
                    cache_write_tokens=sum(e.cache_write_tokens for e in step_events),
                    completion_tokens=sum(e.completion_tokens for e in step_events),
                    reasoning_tokens=sum(e.reasoning_tokens for e in step_events),
                    total_tokens=sum(e.total_tokens for e in step_events),
                    input_cost_usd=s_in,
                    cached_input_cost_usd=s_cached,
                    cache_write_cost_usd=s_cw,
                    output_cost_usd=s_out,
                    total_cost_usd=s_total,
                    share_of_total_cost_pct=share_pct,
                    long_context_calls=sum(1 for e in step_events if e.long_context_tier),
                    usage_missing_calls=sum(1 for e in step_events if e.usage_missing),
                    latency_ms=sum(e.latency_ms for e in step_events),
                    operations=operations,
                )
            )

        t_in = round(sum(s.input_cost_usd for s in steps), 8)
        t_cached = round(sum(s.cached_input_cost_usd for s in steps), 8)
        t_cw = round(sum(s.cache_write_cost_usd for s in steps), 8)
        t_out = round(sum(s.output_cost_usd for s in steps), 8)
        t_total = round(t_in + t_cached + t_cw + t_out, 8)
        total_calls = len(events)

        totals = RunCostTotals(
            total_llm_calls=total_calls,
            prompt_tokens=sum(e.prompt_tokens for e in events),
            uncached_input_tokens=sum(e.uncached_input_tokens for e in events),
            cached_input_tokens=sum(e.cached_input_tokens for e in events),
            cache_write_tokens=sum(e.cache_write_tokens for e in events),
            completion_tokens=sum(e.completion_tokens for e in events),
            reasoning_tokens=sum(e.reasoning_tokens for e in events),
            total_tokens=sum(e.total_tokens for e in events),
            input_cost_usd=t_in,
            cached_input_cost_usd=t_cached,
            cache_write_cost_usd=t_cw,
            output_cost_usd=t_out,
            total_cost_usd=t_total,
            avg_cost_per_call_usd=(
                round(t_total / total_calls, 8) if total_calls > 0 else 0.0
            ),
            avg_cost_per_product_usd=(
                round(t_total / resolved_sample_size, 8)
                if resolved_sample_size and resolved_sample_size > 0
                else 0.0
            ),
            long_context_calls=sum(1 for e in events if e.long_context_tier),
            usage_missing_calls=sum(1 for e in events if e.usage_missing),
            total_latency_ms=sum(e.latency_ms for e in events),
        )

        return RunCostReport(
            run_id=self.run_ctx.run_id,
            generated_at=datetime.now(timezone.utc).isoformat(),
            run_status=run_status,
            sample_size=resolved_sample_size,
            pricing=self.pricing,
            steps=steps,
            totals=totals,
            calls=events,
        )

    @staticmethod
    def render_markdown(report: RunCostReport) -> str:
        """Render a human-readable Markdown cost report summarizing all 6 steps and total run cost."""
        p = report.pricing
        t = report.totals
        lines: list[str] = [
            f"# Run LLM Cost Report — `{report.run_id}`",
            "",
            (
                f"- **Model Pricing:** `{p.model_name}` "
                f"(Input: ${p.input_per_1m_usd:.2f}/1M · "
                f"Cached: ${p.cached_input_per_1m_usd:.2f}/1M · "
                f"Cache Write: ${p.cache_write_per_1m_usd:.2f}/1M · "
                f"Output: ${p.output_per_1m_usd:.2f}/1M · "
                f">{p.long_context_threshold_tokens:,} input tier: "
                f"{p.long_context_input_multiplier:g}x in / {p.long_context_output_multiplier:g}x out)"
            ),
            f"- **Run Status:** `{report.run_status}`",
            f"- **Sampled Products:** `{report.sample_size if report.sample_size is not None else 'N/A'}`",
            f"- **Generated At:** `{report.generated_at}`",
            f"- **Total Run LLM Cost:** **${t.total_cost_usd:.6f} USD**",
            "",
            "## 6-Step Cost Breakdown",
            "",
            "| Step | Stage Name | LLM Calls | Uncached Input | Cached Input | Cache Write | Output (incl. Reasoning) | Input Cost | Cached Cost | Cache Write Cost | Output Cost | Step Total (USD) | Share |",
            "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]

        for s in report.steps:
            lines.append(
                f"| {s.step_number} | {s.step_name} | {s.llm_calls} | "
                f"{s.uncached_input_tokens:,} | {s.cached_input_tokens:,} | {s.cache_write_tokens:,} | "
                f"{s.completion_tokens:,} ({s.reasoning_tokens:,} rsn) | "
                f"${s.input_cost_usd:.6f} | ${s.cached_input_cost_usd:.6f} | ${s.cache_write_cost_usd:.6f} | "
                f"${s.output_cost_usd:.6f} | **${s.total_cost_usd:.6f}** | {s.share_of_total_cost_pct:.1f}% |"
            )

        lines.append(
            f"| **Total** | **Full Run** | **{t.total_llm_calls}** | "
            f"**{t.uncached_input_tokens:,}** | **{t.cached_input_tokens:,}** | **{t.cache_write_tokens:,}** | "
            f"**{t.completion_tokens:,} ({t.reasoning_tokens:,} rsn)** | "
            f"**${t.input_cost_usd:.6f}** | **${t.cached_input_cost_usd:.6f}** | **${t.cache_write_cost_usd:.6f}** | "
            f"**${t.output_cost_usd:.6f}** | **${t.total_cost_usd:.6f}** | **100.0%** |"
        )
        lines.extend(
            [
                "",
                f"- **Avg Cost / LLM Call:** ${t.avg_cost_per_call_usd:.6f} USD",
                f"- **Avg Cost / Sampled Product:** ${t.avg_cost_per_product_usd:.6f} USD",
                f"- **Total LLM API Latency:** {t.total_latency_ms:,} ms",
            ]
        )

        if t.long_context_calls > 0 or t.usage_missing_calls > 0:
            lines.extend(["", "## Pricing & Telemetry Notices", ""])
            if t.long_context_calls > 0:
                lines.append(
                    f"- **{t.long_context_calls} request(s)** exceeded {p.long_context_threshold_tokens:,} input tokens and were billed at {p.long_context_input_multiplier:g}x input / {p.long_context_output_multiplier:g}x output rates."
                )
            if t.usage_missing_calls > 0:
                lines.append(
                    f"- **{t.usage_missing_calls} request(s)** did not return an OpenAI `usage` payload and were recorded at $0.000000."
                )

        ops_rows = [
            (s.step_number, s.step_name, op)
            for s in report.steps
            for op in s.operations
        ]
        if ops_rows:
            lines.extend(
                [
                    "",
                    "## Operation-Level Breakdown",
                    "",
                    "| Step | Operation | Calls | Prompt Tokens | Completion Tokens | Total Cost (USD) | Latency |",
                    "|---:|---|---:|---:|---:|---:|---:|",
                ]
            )
            for s_num, _s_name, op in ops_rows:
                lines.append(
                    f"| {s_num} | `{op.operation}` | {op.llm_calls} | "
                    f"{op.prompt_tokens:,} | {op.completion_tokens:,} | "
                    f"${op.total_cost_usd:.6f} | {op.latency_ms:,} ms |"
                )

        lines.append("")
        return "\n".join(lines)

    def write_reports(
        self,
        *,
        run_status: str = "completed",
        sample_size: int | None = None,
    ) -> RunCostReport:
        """Build and persist both cost_report.json and cost_report.md inside the run folder."""
        with self._lock:
            report = self.build_report(run_status=run_status, sample_size=sample_size)
            self.run_ctx.run_dir.mkdir(parents=True, exist_ok=True)
            self.run_ctx.cost_report_json_path.write_text(
                report.model_dump_json(indent=2),
                encoding="utf-8",
            )
            self.run_ctx.cost_report_md_path.write_text(
                self.render_markdown(report),
                encoding="utf-8",
            )
            return report
