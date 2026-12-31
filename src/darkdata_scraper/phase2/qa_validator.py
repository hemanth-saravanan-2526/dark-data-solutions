"""Deterministic pre-export QA validator, schema-note filter, deduplicator, and count reconciler."""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from darkdata_scraper.phase2.models import (
    AuditedProduct,
    BrandApprovalItem,
    DashboardDataset,
)

# Item #18: Strictly keep internal schema / taxonomy / allowed-value notes out of client issues.
SCHEMA_NOTE_RE = re.compile(
    r"(?:"
    r"\ballowed[\s_-]+values?\b|"
    r"\ballowed\s+(?:list|options?|set)\b|"
    r"\bsupplied\s+(?:values?|schema|taxonomy|list|options?|attributes?|categories?)\b|"
    r"\btaxonomy\b|"
    r"\bcanonical\s+(?:values?|list|schema|taxonomy)\b|"
    r"\b(?:decision_attrs|filter_attrs|audit\s+schema|schema\s+(?:gap|limit|mismatch|note|definition|issue))\b|"
    r"\bSIFY\b"
    r")",
    re.I,
)

_POLLUTION_BULLET_RE = re.compile(
    r"(?:"
    r"\bpollution\b|"
    r"\bnon[\s-]?core\b|"
    r"\boff[\s-]?category\b|"
    r"\bnot\s+(?:a\s+)?core\b|"
    r"\bwrong\s+category\b|"
    r"\b(?:accessories|spare\s+parts|replacement\s+parts|parts)\b.{0,45}\b(?:listed|listing|catalog|catalogue|category)\b"
    r")",
    re.I,
)

_STOPWORDS = frozenset(
    {
        "the", "a", "an", "of", "in", "on", "to", "for", "and", "or", "is", "are", "was", "were",
        "be", "been", "with", "that", "this", "from", "across", "by", "at", "as", "into", "not",
        "no", "it", "its", "their", "they", "only", "more", "than", "also", "have", "has",
    }
)

_MOJIBAKE_TOKENS = ("Ã", "â€", "Â")
_AI_LEAK_RE = re.compile(r"(?:model_used|\bgpt[-_\s]?\d[\w.-]*|\bopenai\b|\bllm\b)", re.I)


def is_internal_schema_note(text: str | None) -> bool:
    """Return True if a note describes internal audit schema/taxonomy rather than a retailer-site issue."""
    if not text or not text.strip():
        return False
    return bool(SCHEMA_NOTE_RE.search(text))


def filter_retailer_only_issues(
    listing_issues: list[str],
    products: list[AuditedProduct],
    key_findings: list[str],
    extra_schema_notes: list[str] | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """
    Remove internal schema/taxonomy notes from client-facing listing_issues, product.issues,
    and key_findings, collecting them into internal_notes for backend logging.
    """
    internal_notes: list[str] = []
    seen_notes: set[str] = set()

    def _stash(note: str) -> None:
        cleaned = re.sub(r"\s+", " ", (note or "").strip())
        if cleaned and cleaned.lower() not in seen_notes:
            seen_notes.add(cleaned.lower())
            internal_notes.append(cleaned)

    for note in extra_schema_notes or []:
        _stash(note)

    clean_listing: list[str] = []
    for li in listing_issues:
        if is_internal_schema_note(li):
            _stash(li)
        else:
            clean_listing.append(li)

    for p in products:
        kept_issues: list[str] = []
        for iss in p.issues:
            if is_internal_schema_note(iss):
                _stash(f"[Product #{p.n}] {iss}")
            else:
                kept_issues.append(iss)
        p.issues = kept_issues

    clean_findings: list[str] = []
    for kf in key_findings:
        if is_internal_schema_note(kf):
            _stash(f"[Finding] {kf}")
        else:
            clean_findings.append(kf)

    return clean_listing, clean_findings, internal_notes


def _content_tokens(text: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r"[a-z0-9]+", (text or "").lower())
        if len(tok) >= 3 and tok not in _STOPWORDS
    }


def _is_pollution_bullet(bullet: str, category_pollution: dict[str, Any] | None) -> bool:
    if _POLLUTION_BULLET_RE.search(bullet):
        return True
    if category_pollution:
        nc = str(category_pollution.get("non_core_count") or "")
        tot = str(category_pollution.get("total_catalog_items") or "")
        if nc and tot and f"{nc} of {tot}" in bullet:
            return True
    return False


def deduplicate_key_findings(
    key_findings: list[str],
    *,
    canonical_pollution_bullet: str | None = None,
    category_pollution: dict[str, Any] | None = None,
    max_items: int = 7,
) -> list[str]:
    """Ensure every key finding makes a distinct point and major pollution appears exactly once."""
    cleaned_candidates: list[str] = []
    for kf in key_findings:
        s = re.sub(r"\s+", " ", (kf or "")).strip()
        if not s:
            continue
        if canonical_pollution_bullet and _is_pollution_bullet(s, category_pollution):
            continue
        cleaned_candidates.append(s)

    kept: list[str] = []
    kept_tokens: list[set[str]] = []
    if canonical_pollution_bullet:
        kept.append(canonical_pollution_bullet)
        kept_tokens.append(_content_tokens(canonical_pollution_bullet))

    for cand in cleaned_candidates:
        c_toks = _content_tokens(cand)
        is_dup = False
        for prev_txt, prev_toks in zip(kept, kept_tokens):
            if cand.lower() == prev_txt.lower():
                is_dup = True
                break
            if c_toks and prev_toks:
                inter = len(c_toks & prev_toks)
                union = len(c_toks | prev_toks)
                if union > 0 and (inter / union) >= 0.55:
                    is_dup = True
                    break
        if not is_dup:
            kept.append(cand)
            kept_tokens.append(c_toks)
        if len(kept) >= max_items:
            break

    return kept


def reconcile_key_finding_counts(
    key_findings: list[str],
    products: list[AuditedProduct],
    listing_issues: list[str],
    approval_queue: list[BrandApprovalItem],
) -> tuple[list[str], list[dict[str, Any]]]:
    """Verify and auto-reconcile numeric claims in key_findings against actual exported lists."""
    n_listing = len(listing_issues)
    n_products_with_issues = sum(1 for p in products if p.issues)
    n_total_product_issues = sum(len(p.issues) for p in products)
    n_approval = len(approval_queue)

    checks: list[dict[str, Any]] = []
    out: list[str] = []

    for bullet in key_findings:
        updated = bullet

        # 1. "<N> listing issue(s)" vs len(listing_issues)
        m_li = re.search(r"\b(\d+)\s+(listing\s+issues?)\b", updated, re.I)
        if m_li:
            claimed = int(m_li.group(1))
            if claimed != n_listing:
                checks.append(
                    {
                        "check": "listing_issues_count",
                        "claimed": claimed,
                        "actual": n_listing,
                        "action": "dropped" if n_listing == 0 else "reconciled",
                    }
                )
                if n_listing == 0:
                    continue
                noun = "listing issue" if n_listing == 1 else "listing issues"
                updated = re.sub(
                    r"\b\d+\s+listing\s+issues?\b",
                    f"{n_listing} {noun}",
                    updated,
                    count=1,
                    flags=re.I,
                )
            else:
                checks.append({"check": "listing_issues_count", "claimed": claimed, "actual": n_listing, "action": "ok"})

        # 2. "<N> sampled products have/with ... issue/contradiction"
        m_pi = re.search(
            r"\b(\d+)(\s+(?:sampled\s+)?products?\s+(?:have|with|show|contain|flagged\s+for)\s+[^.;]{0,30}(?:issue|contradiction|conflict|error)s?)\b",
            updated,
            re.I,
        )
        if m_pi:
            claimed = int(m_pi.group(1))
            if claimed != n_products_with_issues:
                checks.append(
                    {
                        "check": "products_with_issues_count",
                        "claimed": claimed,
                        "actual": n_products_with_issues,
                        "action": "reconciled",
                    }
                )
                updated = updated[: m_pi.start(1)] + str(n_products_with_issues) + updated[m_pi.end(1) :]
            else:
                checks.append(
                    {
                        "check": "products_with_issues_count",
                        "claimed": claimed,
                        "actual": n_products_with_issues,
                        "action": "ok",
                    }
                )

        # 3. "<N> product-level contradictions/issues were flagged/found"
        m_ti = re.search(
            r"\b(\d+)(\s+(?:product(?:-level)?\s+)?(?:data\s+)?(?:contradictions?|issues?)\s+(?:were\s+|are\s+)?(?:flagged|found|identified|recorded))\b",
            updated,
            re.I,
        )
        if m_ti:
            claimed = int(m_ti.group(1))
            if claimed != n_total_product_issues:
                checks.append(
                    {
                        "check": "total_product_issues_count",
                        "claimed": claimed,
                        "actual": n_total_product_issues,
                        "action": "reconciled",
                    }
                )
                updated = updated[: m_ti.start(1)] + str(n_total_product_issues) + updated[m_ti.end(1) :]
            else:
                checks.append(
                    {
                        "check": "total_product_issues_count",
                        "claimed": claimed,
                        "actual": n_total_product_issues,
                        "action": "ok",
                    }
                )

        # 4. "<N> items/attributes/gaps queued for brand approval/review"
        m_ap = re.search(
            r"\b(\d+)(\s+(?:items?|attributes?|gaps?|cells?)\s+(?:in\s+the\s+|queued\s+for\s+|need(?:ing)?\s+)(?:brand\s+)?(?:approval|review))\b",
            updated,
            re.I,
        )
        if m_ap:
            claimed = int(m_ap.group(1))
            if claimed != n_approval:
                checks.append(
                    {
                        "check": "approval_queue_count",
                        "claimed": claimed,
                        "actual": n_approval,
                        "action": "reconciled",
                    }
                )
                updated = updated[: m_ap.start(1)] + str(n_approval) + updated[m_ap.end(1) :]
            else:
                checks.append(
                    {
                        "check": "approval_queue_count",
                        "claimed": claimed,
                        "actual": n_approval,
                        "action": "ok",
                    }
                )

        # 5. Clarify partial parenthetical examples (e.g. "9 issues (A, B, C)" -> "9 issues (e.g., A, B, C)")
        def _clarify_examples(match: re.Match[str]) -> str:
            claimed_n = int(match.group(1))
            noun_phrase = match.group(2)
            inner = match.group(3).strip()
            low_inner = inner.lower()
            if (
                low_inner.startswith(("e.g", "including", "such as", "for example"))
                or " of " in low_inner
                or "%" in inner
            ):
                return match.group(0)
            items = [x.strip() for x in inner.split(",") if x.strip()]
            if 2 <= len(items) < claimed_n:
                checks.append(
                    {
                        "check": "parenthetical_examples_clarified",
                        "claimed": claimed_n,
                        "listed_examples": len(items),
                        "action": "prefixed_eg",
                    }
                )
                return f"{claimed_n} {noun_phrase} (e.g., {inner})"
            return match.group(0)

        updated = re.sub(
            r"\b(\d+)\s+([a-z][a-z\s-]{2,28})\s*\(([^()]{5,120})\)",
            _clarify_examples,
            updated,
            flags=re.I,
        )
        out.append(updated)

    return out, checks


def run_pre_export_qa_checks(
    dataset: DashboardDataset,
    html_text: str,
    run_id: str,
    *,
    crawl_warnings: list[str] | None = None,
    count_checks: list[dict[str, Any]] | None = None,
    internal_schema_notes_count: int = 0,
) -> dict[str, Any]:
    """Run automated backend pre-export QA checklist across the rendered dashboard."""
    brand_counter: Counter[str] = Counter()
    for p in dataset.products:
        b = (p.brand or "").strip().lower()
        if b:
            brand_counter[b] += 1
    max_brand_count = max(brand_counter.values(), default=0)
    brands_over_cap = {b: c for b, c in brand_counter.items() if c > 3}

    empty_price_count = sum(1 for p in dataset.products if p.price is None or p.price <= 0)
    blank_brand_count = sum(1 for p in dataset.products if not (p.brand or "").strip())
    suffix_leaks = [p.name for p in dataset.products if "|" in (p.name or "")]

    mojibake_hits = [tok for tok in _MOJIBAKE_TOKENS if tok in html_text]
    ai_leaks = sorted({m.group(0) for m in _AI_LEAK_RE.finditer(html_text)})

    today_ymd = datetime.now(timezone.utc).strftime("%Y%m%d")
    m_date = re.search(r"(20\d{6})", run_id or "")
    run_id_date = m_date.group(1) if m_date else ""
    run_id_date_matches_today = (run_id_date == today_ymd) if run_id_date else False

    flagged_queries = [
        {"id": q.id, "q": q.q, "status": q.capture_status, "unconfirmed_pct": q.unconfirmed_pct}
        for q in dataset.queries
        if getattr(q, "capture_status", "ok") != "ok"
    ]

    return {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "run_id": run_id,
        "run_id_date": run_id_date,
        "today_utc": today_ymd,
        "run_id_date_matches_today": run_id_date_matches_today,
        "sample_size": len(dataset.products),
        "blank_brand_count": blank_brand_count,
        "max_brand_count": max_brand_count,
        "brands_over_cap": brands_over_cap,
        "empty_price_count": empty_price_count,
        "title_pipe_suffix_leaks": suffix_leaks,
        "flagged_search_queries": flagged_queries,
        "internal_schema_notes_count": internal_schema_notes_count,
        "listing_issues_count": len(dataset.listing_issues),
        "key_findings_count": len(dataset.key_findings),
        "approval_queue_count": len(dataset.brand_approval_queue),
        "mojibake_clean": len(mojibake_hits) == 0,
        "mojibake_hits": mojibake_hits,
        "client_safe_no_ai_or_model": len(ai_leaks) == 0,
        "ai_leaks": ai_leaks,
        "crawl_warnings": list(crawl_warnings or []),
        "count_checks": list(count_checks or []),
    }
