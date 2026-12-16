"""Headless Chromium infinite-scroll fallback for pure SPA category listings."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Callable

from darkdata_scraper.config import DiscoverySettings
from darkdata_scraper.discovery.pdp_classifier import PdpClassifier, extract_product_id
from darkdata_scraper.models import RejectedUrl

if TYPE_CHECKING:
    from darkdata_scraper.discovery.listing_crawler import OrganicListingItem

_CONSENT_BUTTON_RE = re.compile(
    r"^(?:accept(?:\s+all)?|agree|allow(?:\s+all)?|"
    r"alle\s+akzeptieren|alles\s+akzeptieren|zustimmen|"
    r"aceptar(?:\s+todo)?|tout\s+accepter|accetta\s+tutto|aceitar\s+tudo|ok|got it)$",
    re.I,
)
_LOAD_MORE_BUTTON_RE = re.compile(
    r"\b(?:load\s*more|show\s*more|view\s*more|more\s*products|"
    r"mehr\s*anzeigen|mehr\s*laden|voir\s*plus|"
    r"ver\s*m[aá]s|cargar\s*m[aá]s|mostrar\s*m[aá]s|mostra\s+altro|carregar\s+mais)\b",
    re.I,
)
_SCROLL_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _dismiss_cookie_banner(page: Any) -> None:
    """Best-effort dismissal of common cookie/consent overlays before scrolling."""
    priority_selectors = (
        "#onetrust-accept-btn-handler",
        "[data-testid='uc-accept-all-button']",
        "button[data-testid*='accept' i]",
        "button[id*='accept' i]",
    )
    for selector in priority_selectors:
        try:
            loc = page.locator(selector).first
            if loc.is_visible(timeout=500):
                loc.click(timeout=1000)
                page.wait_for_timeout(400)
                return
        except Exception:
            continue

    try:
        buttons = page.locator("button")
        count = min(buttons.count(), 25)
        for idx in range(count):
            btn = buttons.nth(idx)
            try:
                if not btn.is_visible(timeout=200):
                    continue
                label = re.sub(r"\s+", " ", (btn.inner_text(timeout=300) or "")).strip()
                if _CONSENT_BUTTON_RE.match(label):
                    btn.click(timeout=800)
                    page.wait_for_timeout(400)
                    return
            except Exception:
                continue
    except Exception:
        return


def _try_click_load_more(page: Any) -> bool:
    """Attempt to click a visible 'Load more' / 'Show more' button if present."""
    try:
        candidates = page.locator("button, a[role='button']")
        count = min(candidates.count(), 40)
        for idx in range(count):
            el = candidates.nth(idx)
            try:
                if not el.is_visible(timeout=200):
                    continue
                text = re.sub(r"\s+", " ", (el.inner_text(timeout=300) or "")).strip()
                if text and len(text) <= 45 and _LOAD_MORE_BUTTON_RE.search(text):
                    el.scroll_into_view_if_needed(timeout=1000)
                    el.click(timeout=1500)
                    return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def scroll_collect_listing_items(
    url: str,
    classifier: PdpClassifier,
    settings: DiscoverySettings,
    inferred_patterns: list[Any],
    rejected_out: list[RejectedUrl],
    sponsored_out: list[OrganicListingItem],
    total_expected: int | None = None,
    on_event: Callable[[str], None] | None = None,
) -> tuple[list[OrganicListingItem], int]:
    """
    Open a Type 3 pure infinite-scroll category URL in headless Chromium and
    capture organic PDP items after each scroll increment.
    """
    def _emit(msg: str) -> None:
        if on_event is not None:
            on_event(msg)

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        _emit("Playwright is not installed; skipping headless infinite-scroll fallback.")
        return [], 0

    from darkdata_scraper.discovery.listing_crawler import _extract_page_items

    collected: list[OrganicListingItem] = []
    seen_pids: set[str] = set()
    seen_rejected_keys: set[tuple[str, str]] = {(r.url, r.reason) for r in rejected_out}
    seen_sponsored_pids: set[str] = {
        (sp.product_id or extract_product_id(sp.url)).lower() for sp in sponsored_out
    }

    max_scrolls = max(1, int(settings.infinite_scroll_max_scrolls))
    max_items = max(1, int(settings.infinite_scroll_max_items))
    wait_ms = max(250, int(settings.infinite_scroll_wait_ms))
    steps_done = 0
    stagnant_steps = 0

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled"],
            )
            context = browser.new_context(
                viewport={"width": 1440, "height": 900},
                user_agent=_SCROLL_USER_AGENT,
            )
            page = context.new_page()
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=35000)
                page.wait_for_timeout(2000)
                _dismiss_cookie_banner(page)

                for step in range(1, max_scrolls + 1):
                    steps_done = step
                    html = page.content()
                    step_rejected: list[RejectedUrl] = []
                    step_sponsored: list[OrganicListingItem] = []
                    step_items, _ = _extract_page_items(
                        html,
                        url,
                        step,
                        classifier,
                        settings,
                        step_rejected,
                        inferred_patterns=inferred_patterns,
                        sponsored_out=step_sponsored,
                    )

                    for rej in step_rejected:
                        key = (rej.url, rej.reason)
                        if key not in seen_rejected_keys:
                            seen_rejected_keys.add(key)
                            rejected_out.append(rej)

                    for sp in step_sponsored:
                        sp_pid = (sp.product_id or extract_product_id(sp.url)).strip().lower()
                        if sp_pid not in seen_sponsored_pids:
                            seen_sponsored_pids.add(sp_pid)
                            sponsored_out.append(sp)

                    new_on_step = 0
                    for item in step_items:
                        pid_low = (item.product_id or extract_product_id(item.url)).strip().lower()
                        if pid_low in seen_pids:
                            continue
                        seen_pids.add(pid_low)
                        collected.append(item)
                        new_on_step += 1

                    if step % 10 == 0:
                        _emit(
                            f"Infinite scroll step {step}: {len(collected)} unique products captured so far..."
                        )

                    if len(collected) >= max_items:
                        break
                    if total_expected and total_expected > 0 and len(collected) >= total_expected:
                        break

                    if step > 1 and new_on_step == 0:
                        stagnant_steps += 1
                        if stagnant_steps == 1:
                            if _try_click_load_more(page):
                                page.wait_for_timeout(wait_ms)
                                continue
                            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                            page.wait_for_timeout(wait_ms)
                            continue
                        if stagnant_steps == 2:
                            page.evaluate(
                                """() => {
                                    const h = document.body.scrollHeight;
                                    window.scrollTo(0, Math.max(0, h - Math.round(window.innerHeight * 1.6)));
                                    setTimeout(() => window.scrollTo(0, Math.max(0, h - 400)), 180);
                                }"""
                            )
                            page.wait_for_timeout(wait_ms)
                            continue
                        if stagnant_steps >= 3:
                            break
                    else:
                        stagnant_steps = 0

                    page.evaluate(
                        "window.scrollTo(0, Math.max(0, document.body.scrollHeight - Math.round(window.innerHeight * 1.25)))"
                    )
                    page.wait_for_timeout(wait_ms)
            finally:
                context.close()
                browser.close()
    except Exception as exc:
        _emit(
            f"Infinite-scroll fallback stopped safely after {len(collected)} unique items: {exc}"
        )

    return collected[:max_items], steps_done
