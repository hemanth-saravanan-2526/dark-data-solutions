"""Tests for Tier-2 Bright Data Web Unlocker fallback (Proxy & Direct API modes)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests
import responses

from darkdata_scraper.config import (
    FallbackUnblockerConfig,
    OrchestratorConfig,
    RunContext,
    SiteProfile,
)
from darkdata_scraper.discovery.link_extractor import discover_pdp_links
from darkdata_scraper.discovery.page_fetcher import OrchestratorListingFetcher, PageResponse
from darkdata_scraper.models import FetchResult, OrchestratorHealth
from darkdata_scraper.orchestrator.batch_runner import run_batch_fetch
from darkdata_scraper.orchestrator.client import OrchestratorClient
from darkdata_scraper.orchestrator.fallback import (
    BrightDataUnlockerClient,
    clear_all_run_states,
    infer_country_from_url,
    is_soft_blocked_html,
    register_fallback_logger,
    write_fallback_summary,
)


@pytest.fixture(autouse=True)
def _clean_fallback_state(monkeypatch):
    monkeypatch.setenv("FALLBACK_PROVIDER", "none")
    clear_all_run_states()
    yield
    clear_all_run_states()


def test_config_effective_mode_auto_prefers_proxy_over_api(monkeypatch):
    monkeypatch.setenv("FALLBACK_PROVIDER", "brightdata")
    monkeypatch.setenv("BRIGHTDATA_MODE", "auto")
    monkeypatch.setenv("BRIGHTDATA_USERNAME", "brd-customer-c123-zone-web_unlocker1")
    monkeypatch.setenv("BRIGHTDATA_PASSWORD", "supersecret")
    monkeypatch.setenv("BRIGHTDATA_API_KEY", "bearer-tok")
    monkeypatch.setenv("FALLBACK_MAX_REQUESTS_PER_RUN", "120")
    monkeypatch.setenv("FALLBACK_MAX_LISTING_PAGES", "15")
    cfg = FallbackUnblockerConfig()
    assert cfg.effective_mode == "proxy"
    assert cfg.configured is True
    assert cfg.max_requests_per_run == 120
    assert cfg.max_listing_pages == 15

    # API-only when username/password are blank (set empty so load_local_env() won't reload .env)
    monkeypatch.setenv("BRIGHTDATA_USERNAME", "")
    monkeypatch.setenv("BRIGHTDATA_PASSWORD", "")
    cfg_api = FallbackUnblockerConfig()
    assert cfg_api.effective_mode == "api"
    assert cfg_api.configured is True

    # Disabled when FALLBACK_PROVIDER=none
    monkeypatch.setenv("FALLBACK_PROVIDER", "none")
    cfg_off = FallbackUnblockerConfig()
    assert cfg_off.effective_mode is None
    assert cfg_off.configured is False


def test_infer_country_from_url():
    assert infer_country_from_url("https://www.lookfantastic.co.uk/serums/") == "gb"
    assert infer_country_from_url("https://www.coolblue.de/en/coffee/") == "de"
    assert infer_country_from_url("https://www.elcorteingles.es/electro/") == "es"
    assert infer_country_from_url("https://www.sephora.fr/parfum/") == "fr"
    assert infer_country_from_url("https://www.bol.nl/boeken/") == "nl"
    assert infer_country_from_url("https://www.simons.ca/en/coats/") == "ca"
    assert infer_country_from_url("https://www.asos.com/en-gb/boots/") == "gb"
    assert infer_country_from_url("https://www.dsw.com/category/womens/shoes/boots", default="us") == "us"


def test_is_soft_blocked_html_catches_waf_and_dsw_js_shell_without_false_positive():
    assert is_soft_blocked_html("<html><body>ok</body></html>", 403)[0] is True
    assert is_soft_blocked_html("<html><body>ok</body></html>", 405)[0] is True
    assert is_soft_blocked_html("<html><head><title>Human Verification</title></head></html>", 200)[0] is True
    assert is_soft_blocked_html("<html><head><title>Just a moment...</title></head></html>", 200)[0] is True

    dsw_shell = (
        "<html><head><title>Shoes | DSW</title></head>"
        "<body><app-root></app-root>"
        "<noscript>We're sorry—please enable JavaScript to access DSW.com.</noscript>"
        "</body></html>"
    )
    blocked, reason = is_soft_blocked_html(dsw_shell, 200)
    assert blocked is True and reason == "js_required_empty_shell"

    # Real product page that happens to include a <noscript> enable-JavaScript note MUST pass
    real_page = (
        "<html><head><title>Chelsea Boot | Store</title></head><body>"
        "<noscript>Please enable JavaScript for the best experience.</noscript>"
        + "<a href='/p/1'>Boot 1</a><a href='/p/2'>Boot 2</a><a href='/p/3'>Boot 3</a>"
        + "<p>" + ("Full grain waterproof leather boot with durable outsole. " * 20) + "</p>"
        + "</body></html>"
    )
    assert is_soft_blocked_html(real_page, 200) == (False, None)


def test_brightdata_proxy_mode_country_retry_and_secret_redaction():
    cfg = FallbackUnblockerConfig(
        provider="brightdata",
        mode="proxy",
        username="brd-customer-c999-zone-web_unlocker1",
        password="my-ultra-secret-password",
        proxy_host="brd.superproxy.io",
        proxy_port=33335,
        retries=1,
        retry_backoff_seconds=0.0,
    )
    session = MagicMock(spec=requests.Session)
    r_502 = MagicMock(status_code=502, text="Bad Gateway", url="https://www.lookfantastic.co.uk/serums/")
    r_200 = MagicMock(
        status_code=200,
        text="<html><head><title>Serums</title></head><body><main><a href='/p/1'>Serum</a></main></body></html>",
        url="https://www.lookfantastic.co.uk/serums/",
    )
    session.get.side_effect = [r_502, r_200]

    client = BrightDataUnlockerClient(cfg, session=session, sleep_fn=lambda _: None)
    res = client.fetch_url("https://www.lookfantastic.co.uk/serums/", run_id="r-proxy")
    assert res.ok is True
    assert res.service == "brightdata_web_unlocker"
    assert res.strategy == "tier2_fallback:brightdata_proxy"
    assert res.attempts == 2
    assert session.get.call_count == 2
    sent_proxy = session.get.call_args.kwargs["proxies"]["https"]
    assert "brd-customer-c999-zone-web_unlocker1-country-gb:" in sent_proxy
    assert "@brd.superproxy.io:33335" in sent_proxy
    assert session.get.call_args.kwargs["verify"] is False

    # Password must be redacted from connection errors
    session.get.side_effect = requests.ConnectionError(
        "Failed via http://brd-user:my-ultra-secret-password@brd.superproxy.io:33335"
    )
    res_err = client.fetch_url("https://www.lookfantastic.co.uk/serums/", run_id="r-proxy")
    assert res_err.ok is False
    assert "my-ultra-secret-password" not in (res_err.error or "")
    assert "***:***" in (res_err.error or "")

    # 404 is permanent failure, 407 is unauthorized
    session.get.side_effect = [
        MagicMock(status_code=404, text="Not found", url="https://example.com/gone"),
        MagicMock(status_code=407, text="Proxy Auth Required", url="https://example.com/"),
    ]
    r_404 = client.fetch_url("https://example.com/gone", run_id="r-proxy")
    assert r_404.ok is False and r_404.agent_result == "not_found" and r_404.permanent_failure is True
    r_407 = client.fetch_url("https://example.com/", run_id="r-proxy")
    assert r_407.ok is False and r_407.agent_result == "unauthorized" and r_407.permanent_failure is True


@responses.activate
def test_brightdata_direct_api_mode_parses_json_body():
    responses.add(
        responses.POST,
        "https://ub.api.brightdata.com/request",
        json={
            "status_code": 200,
            "body": "<html><title>Bloomingdales</title><body><a href='/shop/product/1'>Sweater</a></body></html>",
        },
        status=200,
    )
    cfg = FallbackUnblockerConfig(
        provider="brightdata",
        mode="api",
        api_key="bd-test-bearer",
        zone="web_unlocker1",
        endpoint="https://ub.api.brightdata.com/request",
    )
    client = BrightDataUnlockerClient(cfg)
    res = client.fetch_url("https://www.bloomingdales.com/shop/sweaters", run_id="r-api")
    assert res.ok is True
    assert res.strategy == "tier2_fallback:brightdata_api"
    assert res.service == "brightdata_web_unlocker"
    assert "Sweater" in (res.html_content or "")
    assert responses.calls[0].request.headers["Authorization"] == "Bearer bd-test-bearer"
    sent = json.loads(responses.calls[0].request.body)
    assert sent["zone"] == "web_unlocker1"
    assert sent["country"] == "us"


@responses.activate
def test_sticky_escalation_shared_across_stage_clients_and_respects_404_and_cap(tmp_path: Path):
    class _FakeTier2:
        provider_name = "brightdata"

        def __init__(self):
            self.calls: list[str] = []

        def fetch_url(self, url: str, run_id: str, country: str | None = None) -> FetchResult:
            self.calls.append(url)
            return FetchResult(
                url=url,
                ok=True,
                agent_result="success",
                strategy="tier2_fallback:brightdata_proxy",
                service="brightdata_web_unlocker",
                http_status=200,
                upstream_status_code=200,
                final_url=url,
                html_content="<html><body><h1>Real Product</h1></body></html>",
                content_length=44,
            )

    # Tier 1 returns 404 for dead link, then Lookfantastic 'not fetched (success)' for category
    responses.add(
        responses.POST,
        "http://orch.test:8050/v1/fetch",
        json={"status_code": 404, "error": "Not found"},
        headers={"X-Agent-Result": "not_found"},
        status=200,
    )
    responses.add(
        responses.POST,
        "http://orch.test:8050/v1/fetch",
        json={"service": None, "status": "error", "error": "not fetched (success)"},
        headers={"X-Agent-Result": "success"},
        status=200,
    )

    cfg = OrchestratorConfig(
        base_url="http://orch.test:8050",
        fallback=FallbackUnblockerConfig(
            provider="brightdata",
            mode="proxy",
            username="u",
            password="p",
            max_requests_per_run=2,
        ),
    )
    fake_t2 = _FakeTier2()
    # Simulate 3 distinct OrchestratorClient instances used by Stage 1 (-discover), Stage 2 (main), Stage 5 (-search)
    c_disc = OrchestratorClient(cfg, fallback_client=fake_t2)
    c_main = OrchestratorClient(cfg, fallback_client=fake_t2)
    c_search = OrchestratorClient(cfg, fallback_client=fake_t2)

    # 1) Genuine 404 NEVER escalates to Tier 2
    r_dead = c_disc.fetch_url("https://www.lookfantastic.com/p/dead", run_id="run-1-discover")
    assert r_dead.ok is False and r_dead.permanent_failure is True
    assert len(fake_t2.calls) == 0

    # 2) Lookfantastic contradictory 200 error escalates and marks domain sticky for run-1
    r_cat = c_disc.fetch_url("https://www.lookfantastic.com/c/serums/", run_id="run-1-discover")
    assert r_cat.ok is True and r_cat.service == "brightdata_web_unlocker"
    assert len(fake_t2.calls) == 1
    assert len(responses.calls) == 2  # only the 404 + initial category call hit Tier 1

    # 3) Main stage client skips Tier 1 completely and goes straight to Tier 2!
    r_pdp = c_main.fetch_url("https://www.lookfantastic.com/p/serum-1", run_id="run-1")
    assert r_pdp.ok is True and r_pdp.strategy == "tier2_fallback:brightdata_proxy"
    assert len(responses.calls) == 2  # ZERO additional Tier-1 calls
    assert len(fake_t2.calls) == 2

    # 4) Search stage hits per-run cap (max_requests_per_run=2)
    r_cap = c_search.fetch_url("https://www.lookfantastic.com/search?q=serum", run_id="run-1-search")
    assert r_cap.ok is False and r_cap.agent_result == "tier2_cap_exceeded"
    assert len(fake_t2.calls) == 2

    # 5) Write summary telemetry
    run_ctx = RunContext(run_id="run-1", runs_root=tmp_path)
    out_path = write_fallback_summary(run_ctx)
    assert out_path is not None and out_path.exists()
    summary = json.loads(out_path.read_text(encoding="utf-8"))
    assert summary["tier1_attempts"] == 2
    assert summary["tier1_success"] == 0
    assert summary["tier1_failures"] == 2
    assert summary["tier2_provider"] == "brightdata"
    assert summary["tier2_escalated_domains"] == ["lookfantastic.com"]
    assert summary["tier2_attempts"] == 2
    assert summary["tier2_success"] == 2
    assert summary["tier2_cap_skips"] == 1
    assert summary["tier2_accuracy_pct"] == 100.0


def test_tier2_page1_zero_pdp_escalation_and_page_jump_keeps_full_catalog_items(tmp_path: Path):
    base_url = "https://www.dsw.example.com/category/womens/shoes/boots"

    def _grid_page(pnum: int) -> str:
        cards = "".join(
            f'<article data-product-id="{pnum}00{i}"><a href="/product/boot-{pnum}-{i}/{pnum}00{i}">'
            f'<img src="b.jpg"/><h2>Boot {pnum}-{i}</h2><span>$99.00</span></a></article>'
            for i in range(1, 11)
        )
        return (
            f"<html><body><h1>Women's Boots</h1><span>120 results</span>"
            f"<main>{cards}</main>"
            f'<a rel="next" href="{base_url}?page={pnum + 1}">Next</a></body></html>'
        )

    class _ZeroThenRealClient:
        def __init__(self):
            self.config = OrchestratorConfig(
                fallback=FallbackUnblockerConfig(
                    provider="brightdata",
                    mode="proxy",
                    username="u",
                    password="p",
                    enable_page_jump=True,
                    max_listing_pages=15,
                )
            )
            self.escalated = False
            self.calls: list[str] = []

        def force_escalate_domain(self, url: str, run_id: str) -> bool:
            self.escalated = True
            return True

        def fetch_url(self, url: str, run_id: str, expected_text: str | None = None) -> FetchResult:
            self.calls.append(url)
            if not self.escalated:
                return FetchResult(
                    url=url,
                    ok=True,
                    agent_result="success",
                    strategy="requests",
                    service="requests",
                    http_status=200,
                    upstream_status_code=200,
                    final_url=url,
                    html_content="<html><body><div id='empty'></div></body></html>",
                )
            import re
            m = re.search(r"[?&]page=(\d+)", url)
            pnum = int(m.group(1)) if m else 1
            return FetchResult(
                url=url,
                ok=True,
                agent_result="success",
                strategy="tier2_fallback:brightdata_proxy",
                service="brightdata_web_unlocker",
                http_status=200,
                upstream_status_code=200,
                final_url=url,
                html_content=_grid_page(pnum),
            )

    client = _ZeroThenRealClient()
    fetcher = OrchestratorListingFetcher(client, run_id="dsw-jump-test")
    profile = SiteProfile()
    profile.discovery.full_list_capture = True
    profile.discovery.page_jump_threshold = 100
    profile.discovery.sample_size = 5
    profile.discovery.best_seller_count = 2
    profile.discovery.long_tail_count = 3
    profile.discovery.enforce_page_load_check = False

    run_ctx = RunContext(run_id="dsw-jump-test", runs_root=tmp_path)
    res = discover_pdp_links(base_url, run_ctx, fetcher, profile)
    assert client.escalated is True
    assert res.traversal_mode == "page_jump"
    assert res.total_products_detected == 120
    assert res.sampled_count == 5
    assert run_ctx.category_full_list_path.exists()
    assert run_ctx.sampling_audit_path.exists()


def test_batch_runner_continues_when_tier1_health_down_and_fallback_configured(tmp_path: Path):
    class _HealthDownClient:
        fallback_configured = True
        config = OrchestratorConfig(
            concurrency=2,
            fallback=FallbackUnblockerConfig(provider="brightdata", mode="proxy", username="u", password="p"),
        )

        def health_check(self) -> OrchestratorHealth:
            raise requests.ConnectionError("Tier 1 down")

        def fetch_url(self, url: str, run_id: str, expected_text: str | None = None) -> FetchResult:
            return FetchResult(
                url=url,
                ok=True,
                agent_result="success",
                strategy="tier2_fallback:brightdata_proxy",
                service="brightdata_web_unlocker",
                http_status=200,
                upstream_status_code=200,
                final_url=url,
                html_content="<html><body>OK</body></html>",
                content_length=22,
            )

    run_ctx = RunContext(run_id="batch-t2-down", runs_root=tmp_path)
    summary = run_batch_fetch(
        ["https://www.dsw.com/product/boot-1"],
        run_ctx,
        _HealthDownClient(),
        OrchestratorConfig(concurrency=2),
    )
    assert summary.succeeded == 1
    assert summary.retryable_failed == 0


@responses.activate
def test_backend_only_fallback_logger_captures_escalation_retry_success_and_summary(tmp_path: Path):
    logged: list[tuple[str, str]] = []
    run_id = "log-sink-run"
    register_fallback_logger(run_id, lambda msg, level="info": logged.append((level, msg)))

    responses.add(
        responses.POST,
        "http://orch.test:8050/v1/fetch",
        json={"status": "error", "error": "not fetched (success)"},
        headers={"X-Agent-Result": "success"},
        status=200,
    )

    fb_cfg = FallbackUnblockerConfig(
        provider="brightdata",
        mode="proxy",
        username="brd-customer-c1-zone-web_unlocker1",
        password="top-secret-password-xyz",
        retries=1,
        retry_backoff_seconds=0.0,
    )
    session = MagicMock(spec=requests.Session)
    session.get.side_effect = [
        requests.ReadTimeout("Read timed out. (read timeout=65.0)"),
        MagicMock(
            status_code=200,
            text="<html><title>Pergolas</title><body><a href='/p/1'>Pergola</a></body></html>",
            url="https://www.manomano.co.uk/pergolas-1828",
        ),
    ]
    bd_client = BrightDataUnlockerClient(fb_cfg, session=session, sleep_fn=lambda _: None)
    orch = OrchestratorClient(
        OrchestratorConfig(base_url="http://orch.test:8050", fallback=fb_cfg),
        fallback_client=bd_client,
    )

    res = orch.fetch_url("https://www.manomano.co.uk/pergolas-1828", run_id=f"{run_id}-discover")
    assert res.ok is True
    write_fallback_summary(RunContext(run_id=run_id, runs_root=tmp_path))

    joined = "\n".join(msg for _, msg in logged)
    assert "escalating run to Tier 2" in joined
    assert "Bright Data (proxy, country=gb) fetching" in joined
    assert "attempt 1/2 failed" in joined
    assert "retrying" in joined
    assert "succeeded on manomano.co.uk" in joined
    assert "Tier 2 summary (brightdata/proxy): 1/1 succeeded (100.0%)" in joined
    assert "top-secret-password-xyz" not in joined
