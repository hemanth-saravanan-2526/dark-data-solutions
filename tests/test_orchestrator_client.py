"""Tests for OrchestratorClient using HTTP mocks (zero live network calls)."""

import base64
import json

import pytest
import responses

from darkdata_scraper.config import FallbackUnblockerConfig, OrchestratorConfig
from darkdata_scraper.orchestrator.client import OrchestratorClient
from darkdata_scraper.orchestrator.fallback import clear_all_run_states


@pytest.fixture(autouse=True)
def _isolate_fallback_env(monkeypatch):
    monkeypatch.setenv("FALLBACK_PROVIDER", "none")
    clear_all_run_states()
    yield
    clear_all_run_states()


@responses.activate
def test_health_check_reads_dynamic_limits():
    responses.add(
        responses.GET,
        "http://orch.test:8050/v1/health",
        json={
            "ok": True,
            "running": 1,
            "max_running": 10,
            "url_time_limit_s": 90.0,
            "client_timeout_s": 250,
            "api_key_required": False,
        },
        status=200,
    )
    client = OrchestratorClient(OrchestratorConfig(base_url="http://orch.test:8050"))
    health = client.health_check()
    assert health.ok is True
    assert health.max_running == 10
    assert health.client_timeout_s == 250.0


@responses.activate
def test_fetch_url_decodes_base64_and_omits_analyzer():
    raw_html = "<html><title>Test Coat €99</title></html>"
    b64_html = base64.b64encode(raw_html.encode("utf-8")).decode("ascii")

    responses.add(
        responses.POST,
        "http://orch.test:8050/v1/fetch",
        json={
            "service": "playwright",
            "status": "success",
            "status_code": 200,
            "tat_ms": 1200.5,
            "fetched_ip": "1.2.3.4",
            "final_url": "https://example.com/products/coat",
            "content_encoding": "base64",
            "content_length": len(raw_html),
            "truncated": True,
            "content": b64_html,
        },
        headers={
            "X-Agent-Result": "success",
            "X-Agent-Strategy": "playwright+proxy",
            "X-Agent-Attempts": "2",
        },
        status=200,
    )

    client = OrchestratorClient(OrchestratorConfig(base_url="http://orch.test:8050"))
    res = client.fetch_url(
        "https://example.com/products/coat",
        run_id="test-run-1",
        expected_text="Test Coat",
    )

    sent_payload = json.loads(responses.calls[0].request.body)
    assert sent_payload == {
        "url": "https://example.com/products/coat",
        "run_id": "test-run-1",
        "expected_text": "Test Coat",
    }
    assert "analyzer" not in sent_payload
    assert res.ok is True
    assert res.html_content == raw_html
    assert res.strategy == "playwright+proxy"
    assert res.attempts == 2
    assert res.truncated is True


@responses.activate
def test_http_200_with_captcha_header_is_rejected():
    responses.add(
        responses.POST,
        "http://orch.test:8050/v1/fetch",
        json={"status_code": 200, "content": "<html>Please solve CAPTCHA</html>"},
        headers={"X-Agent-Result": "captcha", "X-Agent-Strategy": "nodriver", "X-Agent-Attempts": "4"},
        status=200,
    )
    client = OrchestratorClient(OrchestratorConfig(base_url="http://orch.test:8050"))
    res = client.fetch_url("https://example.com/p/1", run_id="r1")
    assert res.ok is False
    assert res.agent_result == "captcha"
    assert res.html_content is None
    assert res.permanent_failure is False


@responses.activate
def test_not_found_is_marked_permanent():
    responses.add(
        responses.POST,
        "http://orch.test:8050/v1/fetch",
        json={"status_code": 404, "error": "404 Not Found"},
        headers={"X-Agent-Result": "not_found", "X-Agent-Attempts": "1"},
        status=200,
    )
    client = OrchestratorClient(OrchestratorConfig(base_url="http://orch.test:8050"))
    res = client.fetch_url("https://example.com/p/missing", run_id="r1")
    assert res.ok is False
    assert res.permanent_failure is True


@responses.activate
def test_sends_x_api_key_and_handles_401_unauthorized():
    responses.add(
        responses.POST,
        "http://orch.test:8050/v1/fetch",
        json={"error": "Unauthorized"},
        status=401,
    )
    client = OrchestratorClient(
        OrchestratorConfig(base_url="http://orch.test:8050", api_key="secret-test-key")
    )
    res = client.fetch_url("https://example.com/p/1", run_id="r1")
    assert responses.calls[0].request.headers.get("X-API-Key") == "secret-test-key"
    assert res.ok is False
    assert res.agent_result == "unauthorized"
    assert res.permanent_failure is True
    assert res.http_status == 401


@responses.activate
def test_http_200_with_body_status_error_and_empty_content_is_rejected():
    """Mirrors Lookfantastic's contradictory Orchestrator payload ('not fetched (success)')."""
    responses.add(
        responses.POST,
        "http://orch.test:8050/v1/fetch",
        json={
            "service": None,
            "status": "error",
            "url": "https://www.lookfantastic.com/c/serums/",
            "error": "not fetched (success)",
        },
        headers={
            "X-Agent-Result": "success",
            "X-Agent-Strategy": "requests",
            "X-Agent-Attempts": "1",
        },
        status=200,
    )
    client = OrchestratorClient(
        OrchestratorConfig(
            base_url="http://orch.test:8050",
            fallback=FallbackUnblockerConfig(provider="none"),
        )
    )
    res = client.fetch_url("https://www.lookfantastic.com/c/serums/", run_id="r-lf")
    assert res.ok is False
    assert res.html_content is None
    assert res.error == "not fetched (success)"
