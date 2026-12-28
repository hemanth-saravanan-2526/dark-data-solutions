"""Unit tests for Phase 1 & Phase 2 security hardening controls."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from darkdata_scraper.phase2.logo_extractor import _download_image
from darkdata_scraper.security import sanitize_svg_bytes, validate_public_http_url
from darkdata_scraper.web.auth_store import AuthStore
from darkdata_scraper.web.server import WebApp, _resolve_portal_url, create_server


def test_validate_public_http_url_blocks_ssrf_and_bad_schemes():
    blocked_urls = [
        "http://127.0.0.1/admin",
        "http://localhost:8080/api/health",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
        "http://172.31.26.153:8080/",
        "http://192.168.1.1/",
        "http://[::1]:8080/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http://user:pass@example.com/",
        "",
    ]
    for bad in blocked_urls:
        ok, reason = validate_public_http_url(bad, resolve_dns=False)
        assert not ok, f"Expected SSRF block for {bad}, got ok (reason={reason})"

    ok_pub, _ = validate_public_http_url("https://www.asos.com/women/shoes/boots/", resolve_dns=False)
    assert ok_pub is True


def test_sanitize_svg_bytes_removes_xss_vectors_and_preserves_shapes():
    malicious = (
        b'<svg onload="alert(1)" xmlns="http://www.w3.org/2000/svg">'
        b'<script>fetch("/api/admin/users")</script>'
        b'<foreignObject><div>xss</div></foreignObject>'
        b'<a href="javascript:alert(2)"><rect width="10" height="10" onerror="alert(3)"/></a>'
        b'<path d="M0 0 L10 10" fill="#ff7a00"/>'
        b"</svg>"
    )
    cleaned = sanitize_svg_bytes(malicious)
    assert cleaned is not None
    txt = cleaned.decode("utf-8")
    assert "<script" not in txt.lower()
    assert "foreignobject" not in txt.lower()
    assert "onload=" not in txt.lower()
    assert "onerror=" not in txt.lower()
    assert "javascript:" not in txt.lower()
    assert "M0 0 L10 10" in txt


def test_download_image_blocks_ssrf_and_ssrf_redirects(monkeypatch):
    calls: list[str] = []

    def _fake_get(url: str, **kwargs):
        calls.append(url)
        assert kwargs.get("allow_redirects") is False
        resp = MagicMock()
        resp.status_code = 302
        resp.headers = {"Location": "http://169.254.169.254/latest/meta-data/"}
        resp.content = b""
        return resp

    monkeypatch.setattr("darkdata_scraper.phase2.logo_extractor.requests.get", _fake_get)
    # Direct IMDS URL blocked before requests.get is even called
    assert _download_image("http://169.254.169.254/latest/meta-data/logo.png") is None
    assert calls == []

    # Public URL redirecting to IMDS is blocked on redirect hop
    monkeypatch.setattr(
        "darkdata_scraper.phase2.logo_extractor.validate_public_http_url",
        lambda u, **kw: (not u.startswith("http://169.254."), "blocked"),
    )
    assert _download_image("https://cdn.retailer.example/logo.png") is None
    assert calls == ["https://cdn.retailer.example/logo.png"]


def test_auth_store_requires_admin_password_when_enforced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "")
    with pytest.raises(RuntimeError, match="ADMIN_PASSWORD"):
        AuthStore(db_path=tmp_path / "strict.db", require_admin_password=True)


def test_server_health_redaction_login_rate_limit_cookie_ssrf_and_svg_headers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ADMIN_USERNAME", "rootadmin")
    monkeypatch.setenv("ADMIN_PASSWORD", "StrongSecPass!2026")
    monkeypatch.setenv("PORTAL_PUBLIC_URL", "")
    monkeypatch.delenv("ALLOWED_PORTAL_HOSTS", raising=False)

    app = WebApp(
        runs_root=tmp_path / "runs",
        auth_db_path=tmp_path / "portal.db",
        require_auth=True,
    )

    # 1. Unauthenticated /api/health hides internal IP, model, and config dump
    st_h, _, h_body, _ = app.handle_get("/api/health")
    assert st_h == 200
    h_json = json.loads(h_body)
    assert h_json == {"ok": True}

    # 2. Spoofed X-Forwarded-For from an untrusted remote IP is ignored on signup rate limit
    for idx in range(5):
        st_s, _, _, _ = app.handle_post(
            "/api/auth/signup",
            json.dumps({"email": f"u{idx}@company{idx}.io"}).encode("utf-8"),
            headers={"X-Forwarded-For": f"203.0.113.{idx}"},
            client_ip="198.51.100.7",
        )
        assert st_s == 201
    st_s6, _, _, _ = app.handle_post(
        "/api/auth/signup",
        json.dumps({"email": "u6@company6.io"}).encode("utf-8"),
        headers={"X-Forwarded-For": "203.0.113.99"},
        client_ip="198.51.100.7",
    )
    assert st_s6 == 429

    # 3. _resolve_portal_url never reflects arbitrary Origin/Host headers
    assert _resolve_portal_url({"Origin": "https://evil.example", "Host": "evil.example"}, "") == ""
    assert _resolve_portal_url({"Host": "127.0.0.1:8080"}, "") == "http://127.0.0.1:8080"
    assert _resolve_portal_url({"Origin": "https://evil.example"}, "https://portal.darkdata.co") == "https://portal.darkdata.co"

    # 4. Login brute-force rate limit triggers 429 after 10 failures
    for _ in range(10):
        st_bad, _, _, _ = app.handle_post(
            "/api/auth/login",
            json.dumps({"user_id": "rootadmin", "password": "wrong"}).encode("utf-8"),
            client_ip="198.51.100.42",
        )
        assert st_bad == 401
    st_rl, _, _, _ = app.handle_post(
        "/api/auth/login",
        json.dumps({"user_id": "rootadmin", "password": "wrong"}).encode("utf-8"),
        client_ip="198.51.100.42",
    )
    assert st_rl == 429

    # 5. Successful HTTPS login sets Secure cookie and unlocks full /api/health
    st_ok, _, _, ok_hdrs = app.handle_post(
        "/api/auth/login",
        json.dumps({"user_id": "rootadmin", "password": "StrongSecPass!2026"}).encode("utf-8"),
        headers={"X-Forwarded-Proto": "https"},
        client_ip="198.51.100.50",
    )
    assert st_ok == 200
    assert "Secure" in ok_hdrs["Set-Cookie"]
    cookie_pair = ok_hdrs["Set-Cookie"].split(";", 1)[0]

    # Plain HTTP login omits Secure
    st_http, _, _, http_hdrs = app.handle_post(
        "/api/auth/login",
        json.dumps({"user_id": "rootadmin", "password": "StrongSecPass!2026"}).encode("utf-8"),
        client_ip="198.51.100.51",
    )
    assert st_http == 200
    assert "Secure" not in http_hdrs["Set-Cookie"]

    st_ah, _, ah_body, _ = app.handle_get("/api/health", headers={"Cookie": cookie_pair})
    assert st_ah == 200
    ah_json = json.loads(ah_body)
    assert "orchestrator" in ah_json and "llm" in ah_json

    # 6. /api/analyze-url rejects SSRF targets
    st_ssrf, _, _, _ = app.handle_post(
        "/api/analyze-url",
        json.dumps({"url": "http://169.254.169.254/latest/meta-data/"}).encode("utf-8"),
        headers={"Cookie": cookie_pair},
    )
    assert st_ssrf == 400

    # 7. SVG logo is served with CSP sandbox + nosniff
    svg_run = tmp_path / "runs" / "svg-run-1"
    svg_run.mkdir(parents=True)
    (svg_run / "retailer_logo.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0 L5 5"/></svg>',
        encoding="utf-8",
    )
    st_logo, ctype, _, logo_hdrs = app.handle_get(
        "/api/runs/svg-run-1/logo", headers={"Cookie": cookie_pair}
    )
    assert st_logo == 200
    assert ctype == "image/svg+xml"
    assert logo_hdrs.get("Content-Security-Policy") == "sandbox; default-src 'none'"
    assert logo_hdrs.get("X-Content-Type-Options") == "nosniff"

    app.wait_for_background_tasks(timeout=5.0)
    app.auth_store.close()


def test_http_server_security_headers_and_body_size_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "StrongSecPass!2026")
    server = create_server(host="127.0.0.1", port=0, runs_root=tmp_path / "runs")
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        r = requests.get(f"http://127.0.0.1:{port}/api/health", timeout=5)
        assert r.status_code == 200
        assert r.json() == {"ok": True}
        assert r.headers.get("X-Content-Type-Options") == "nosniff"
        assert r.headers.get("X-Frame-Options") == "DENY"
        assert r.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"

        # Oversized Content-Length rejected cleanly with 413 without buffering payload
        r_big = requests.post(
            f"http://127.0.0.1:{port}/api/auth/login",
            headers={"Content-Length": str(2 * 1024 * 1024), "Content-Type": "application/json"},
            data=b"",
            timeout=5,
        )
        assert r_big.status_code == 413
    finally:
        server.shutdown()
        server.server_close()
