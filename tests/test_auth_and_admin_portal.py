"""Unit & integration tests for Portal Authentication, 3-Role RBAC/Quota, Admin Portal, and Two-Way Google Sheets Sync."""

from __future__ import annotations

import json
import smtplib
import sqlite3
import time
from http.cookies import SimpleCookie
from pathlib import Path

import pytest
import responses

from darkdata_scraper.config import RunContext
from darkdata_scraper.phase2.models import (
    AttributeSpec,
    CategorySchema,
    DashboardDataset,
    DashboardMeta,
)
from darkdata_scraper.web.auth_store import AuthStore, verify_password
from darkdata_scraper.web.email_service import render_login_credentials_email
from darkdata_scraper.web.server import WebApp


def _extract_cookie_header(resp_headers: dict[str, str]) -> dict[str, str]:
    raw = resp_headers.get("Set-Cookie") or ""
    jar = SimpleCookie()
    jar.load(raw)
    morsel = jar.get("dds_session")
    assert morsel is not None and morsel.value
    return {"Cookie": f"dds_session={morsel.value}"}


def _write_dummy_dashboard(runs_root: Path, run_id: str, retailer: str, domain: str) -> None:
    ctx = RunContext(run_id=run_id, runs_root=runs_root)
    ctx.ensure_dirs()
    schema = CategorySchema(
        retailer_name=retailer,
        domain=domain,
        category_name="Boots",
        filter_attrs=[],
        decision_attrs=[
            AttributeSpec(name="Waterproof", label="Waterproof", group="decision", allowed_values=["Yes", "No"])
        ],
    )
    ds = DashboardDataset(
        meta=DashboardMeta(
            run_id=run_id,
            retailer_name=retailer,
            domain=domain,
            category_name="Boots",
            input_url=f"https://{domain}/boots",
            captured_date="09 Dec 2026",
            sample_size=1,
            total_catalog_products=20,
            search_mode="simulated",
            model_used="gpt-6-luna",
            generated_at="2026-12-09T00:00:00Z",
        ),
        schema=schema,
        products=[],
        queries=[],
        key_findings=["Test finding"],
        summary_metrics={
            "kpi1": {"today_pct": 0, "after_pct": 80, "today_count": 0, "after_count": 1, "denom": 1},
            "kpi2_attr": None,
            "kpi3_attr": None,
            "filters_today_count": 0,
            "filters_after_count": 1,
            "search": {
                "query_count": 0,
                "all": {"M": 0, "N": 0, "W": 0, "total": 0, "match_pct": 0, "not_confirmed_pct": 0, "wrong_pct": 0, "not_matching_pct": 0},
                "short": {},
                "detailed": {},
            },
            "pilot_lift": {"total_pairs": 0, "found_today": 0, "found_after": 0, "by_attr": {}},
            "per_attribute": {},
            "per_subtype": [],
            "issues_total": 0,
        },
    )
    ctx.dashboard_data_path.write_text(ds.model_dump_json(indent=2, by_alias=True), encoding="utf-8")
    ctx.dashboard_html_path.write_text(f"<html><body>{retailer} Dashboard</body></html>", encoding="utf-8")


def test_auth_login_rbac_isolation_and_standard_one_run_quota(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ADMIN_USERNAME", "rootadmin")
    monkeypatch.setenv("ADMIN_PASSWORD", "SecretAdmin!2026")
    monkeypatch.setenv("GOOGLE_APPS_SCRIPT_URL", "")
    monkeypatch.setenv("OPENAI_API_KEY", "")

    runs_root = tmp_path / "runs"
    fixtures = Path(__file__).parent / "fixtures"
    app = WebApp(
        runs_root=runs_root,
        fixtures_dir=fixtures,
        auth_db_path=tmp_path / "data" / "portal.db",
        require_auth=True,
    )

    # 1. Unauthenticated requests blocked with 401
    st, _, _, _ = app.handle_get("/api/dashboards")
    assert st == 401
    st, _, _, _ = app.handle_get("/api/admin/users")
    assert st == 401

    # 2. Invalid login rejected cleanly
    st, _, _, _ = app.handle_post(
        "/api/auth/login",
        json.dumps({"user_id": "rootadmin", "password": "wrong"}).encode("utf-8"),
    )
    assert st == 401

    # 3. Admin login sets HttpOnly cookie & grants access to Admin APIs
    st, _, login_body, resp_headers = app.handle_post(
        "/api/auth/login",
        json.dumps({"user_id": "rootadmin", "password": "SecretAdmin!2026"}).encode("utf-8"),
    )
    assert st == 200
    assert "HttpOnly" in resp_headers["Set-Cookie"]
    assert json.loads(login_body)["user"]["role"] == "admin"
    admin_cookie = _extract_cookie_header(resp_headers)

    # 4. Admin creates Standard user (special_access defaults OFF) & Special Access user
    st, _, std_body, _ = app.handle_post(
        "/api/admin/users",
        json.dumps(
            {
                "user_id": "alice",
                "company_website": "aliceboots.co.uk",
                "email": "alice@aliceboots.co.uk",
                "password": "AlicePass!99",
            }
        ).encode("utf-8"),
        headers=admin_cookie,
    )
    assert st == 201
    std_res = json.loads(std_body)
    assert std_res["user"]["role"] == "standard"
    assert std_res["user"]["special_access"] is False
    assert std_res["user"]["run_limit"] == 1

    # Verify password is stored ONLY as salted PBKDF2 hash in SQLite (never plaintext)
    conn = sqlite3.connect(str(tmp_path / "data" / "portal.db"))
    pw_hash = conn.execute("SELECT password_hash FROM users WHERE user_id = 'alice'").fetchone()[0]
    conn.close()
    assert pw_hash.startswith("pbkdf2_sha256$")
    assert "AlicePass!99" not in pw_hash
    assert verify_password("AlicePass!99", pw_hash)

    st, _, spec_body, _ = app.handle_post(
        "/api/admin/users",
        json.dumps(
            {
                "user_id": "bob",
                "company_website": "https://bobshoes.com",
                "email": "bob@bobshoes.com",
                "password": "BobPass!99",
                "special_access": True,
            }
        ).encode("utf-8"),
        headers=admin_cookie,
    )
    assert st == 201
    assert json.loads(spec_body)["user"]["role"] == "special"

    # 5. Standard user logs in, cannot access Admin endpoints (403), runs 1st analysis -> 2nd analysis blocked (403 RUN_LIMIT_REACHED)
    st, _, _, alice_hdrs = app.handle_post(
        "/api/auth/login",
        json.dumps({"user_id": "alice", "password": "AlicePass!99"}).encode("utf-8"),
    )
    assert st == 200
    alice_cookie = _extract_cookie_header(alice_hdrs)

    st, _, _, _ = app.handle_get("/api/admin/overview", headers=alice_cookie)
    assert st == 403

    # Even if run #1 stops mid-way and goes to Team Delivery Queue, it counts as Alice's 1 run
    def _blocked_discover(*args, **kwargs):
        raise RuntimeError("Proxy gateway HTTP 502 blocked target")

    monkeypatch.setattr("darkdata_scraper.web.job_manager.discover_pdp_links", _blocked_discover)
    st, _, job_body, _ = app.handle_post(
        "/api/analyze-url",
        json.dumps({"url": "https://aliceboots.co.uk/womens-boots", "mode": "mock", "run_id": "alice-run-1"}).encode("utf-8"),
        headers=alice_cookie,
    )
    assert st == 202
    job_id = json.loads(job_body)["job_id"]
    for _ in range(40):
        _, _, jb, _ = app.handle_get(f"/api/jobs/{job_id}", headers=alice_cookie)
        if json.loads(jb)["status"] in {"completed", "failed"}:
            break
        time.sleep(0.05)

    # 2nd run by Standard user MUST be blocked with RUN_LIMIT_REACHED
    st2, _, err_body2, _ = app.handle_post(
        "/api/analyze-url",
        json.dumps({"url": "https://aliceboots.co.uk/mens-boots", "mode": "mock", "run_id": "alice-run-2"}).encode("utf-8"),
        headers=alice_cookie,
    )
    assert st2 == 403
    assert json.loads(err_body2)["code"] == "RUN_LIMIT_REACHED"

    # Admin sees Alice's blocked run inside Team Delivery Queue and can update delivery status
    st, _, q_body, _ = app.handle_get("/api/admin/delivery-queue", headers=admin_cookie)
    assert st == 200
    q_items = json.loads(q_body)["items"]
    assert any(it["run_id"] == "alice-run-1" and it["owner_user_id"] == "alice" for it in q_items)

    st, _, upd_q, _ = app.handle_post(
        "/api/admin/delivery-queue/alice-run-1/status",
        json.dumps({"delivery_status": "delivered"}).encode("utf-8"),
        headers=admin_cookie,
    )
    assert st == 200
    assert json.loads(upd_q)["item"]["delivery_status"] == "delivered"

    # 6. Admin grants Alice +1 run -> Alice can submit 1 more run; then Special Access unlocks unlimited
    st, _, gr_body, _ = app.handle_post("/api/admin/users/alice/grant-run", b"{}", headers=admin_cookie)
    assert st == 200
    assert json.loads(gr_body)["user"]["run_limit"] == 2
    assert json.loads(gr_body)["user"]["can_run"] is True

    # 7. Strict multi-tenant isolation: Bob owns bob-run-1; Alice cannot read Bob's dashboard or job
    _write_dummy_dashboard(runs_root, "bob-run-1", "Bob Shoes", "bobshoes.com")
    app.auth_store.reserve_run_slot(
        owner_user_id="bob",
        run_id="bob-run-1",
        job_id="bob-job-1",
        input_url="https://bobshoes.com/boots",
        domain="bobshoes.com",
        retailer_name="Bob Shoes",
    )
    app.auth_store.update_run_record("bob-run-1", status="completed")

    _write_dummy_dashboard(runs_root, "legacy-admin-run", "Legacy Store", "legacy.example")

    _, _, _, bob_hdrs = app.handle_post(
        "/api/auth/login",
        json.dumps({"user_id": "bob", "password": "BobPass!99"}).encode("utf-8"),
    )
    bob_cookie = _extract_cookie_header(bob_hdrs)

    # Bob sees ONLY bob-run-1
    _, _, bob_db, _ = app.handle_get("/api/dashboards", headers=bob_cookie)
    assert [d["run_id"] for d in json.loads(bob_db)["dashboards"]] == ["bob-run-1"]

    # Alice sees 0 dashboards and gets 403 on Bob's & Admin's dashboards
    _, _, alice_db, _ = app.handle_get("/api/dashboards", headers=alice_cookie)
    assert json.loads(alice_db)["dashboards"] == []
    st_f1, _, _, _ = app.handle_get("/api/runs/bob-run-1/dashboard-data", headers=alice_cookie)
    assert st_f1 == 403
    st_f2, _, _, _ = app.handle_get("/api/runs/legacy-admin-run/dashboard-data", headers=alice_cookie)
    assert st_f2 == 403

    # Admin sees ALL dashboards (both bob-run-1 and legacy-admin-run)
    _, _, adm_db, _ = app.handle_get("/api/dashboards", headers=admin_cookie)
    adm_ids = {d["run_id"] for d in json.loads(adm_db)["dashboards"]}
    assert {"bob-run-1", "legacy-admin-run"}.issubset(adm_ids)

    # Logout invalidates cookie immediately
    st_lo, _, _, lo_hdrs = app.handle_post("/api/auth/logout", b"{}", headers=bob_cookie)
    assert st_lo == 200
    assert "Max-Age=0" in lo_hdrs["Set-Cookie"]
    st_after, _, _, _ = app.handle_get("/api/dashboards", headers=bob_cookie)
    assert st_after == 401


@responses.activate
def test_two_way_google_sheets_sync_admin_push_and_form_auto_provision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    bridge_url = "https://script.google.com/macros/s/test-bridge/exec"
    monkeypatch.setenv("ADMIN_USERNAME", "rootadmin")
    monkeypatch.setenv("ADMIN_PASSWORD", "SecretAdmin!2026")
    monkeypatch.setenv("GOOGLE_APPS_SCRIPT_URL", bridge_url)
    monkeypatch.setenv("GOOGLE_APPS_SCRIPT_SECRET", "bridge-secret-123")
    monkeypatch.setenv("GOOGLE_SHEET_TAB_NAME", "Users")

    # Mock Apps Script Web App backing state
    sheet_rows: list[dict] = [
        {
            "row_index": 2,
            "data": {
                "Timestamp": "2026-12-09T10:00:00Z",
                "Full Name": "Jane Lead",
                "Email": "jane@nordicgear.co.uk",
                "Company Website": "https://www.nordicgear.co.uk",
                "Access Type": "",
                "User ID": "",
                "Password": "",
                "Provisioning Status": "",
                "Source": "Landing Form",
                "Email Sent": "",
            },
        }
    ]

    def _apps_script_handler(request):
        payload = json.loads(request.body.decode("utf-8"))
        assert payload["secret"] == "bridge-secret-123"
        action = payload["action"]
        if action == "append":
            next_idx = (sheet_rows[-1]["row_index"] + 1) if sheet_rows else 2
            sheet_rows.append({"row_index": next_idx, "data": dict(payload["data"])})
            return (200, {}, json.dumps({"ok": True, "row_index": next_idx}))
        if action == "list":
            return (200, {}, json.dumps({"ok": True, "rows": sheet_rows}))
        if action == "update_row":
            target_idx = int(payload["row_index"])
            for row in sheet_rows:
                if row["row_index"] == target_idx:
                    row["data"].update(payload["data"])
                    return (200, {}, json.dumps({"ok": True, "row_index": target_idx}))
            return (200, {}, json.dumps({"ok": False, "error": "Row not found"}))
        return (200, {}, json.dumps({"ok": False, "error": "Unknown action"}))

    responses.add_callback(
        responses.POST,
        bridge_url,
        callback=_apps_script_handler,
        content_type="application/json",
    )

    runs_root = tmp_path / "runs"
    app = WebApp(
        runs_root=runs_root,
        auth_db_path=tmp_path / "data" / "portal.db",
        require_auth=True,
    )

    # Admin logs in
    _, _, _, adm_hdrs = app.handle_post(
        "/api/auth/login",
        json.dumps({"user_id": "rootadmin", "password": "SecretAdmin!2026"}).encode("utf-8"),
    )
    admin_cookie = _extract_cookie_header(adm_hdrs)

    # 1. Admin creates a new user -> immediately appended to Google Sheet with Status=Ready
    st, _, c_body, _ = app.handle_post(
        "/api/admin/users",
        json.dumps(
            {
                "user_id": "carl",
                "company_website": "carlapparel.com",
                "email": "carl@carlapparel.com",
                "password": "CarlPass!77",
                "special_access": False,
            }
        ).encode("utf-8"),
        headers=admin_cookie,
    )
    assert st == 201
    created = json.loads(c_body)
    assert created["sheet_synced"] is True
    assert created["user"]["sheet_row_index"] == 3
    assert sheet_rows[1]["data"]["User ID"] == "carl"
    assert sheet_rows[1]["data"]["Password"] == "CarlPass!77"
    assert sheet_rows[1]["data"]["Access Type"] == "Standard"
    assert sheet_rows[1]["data"]["Provisioning Status"] == "Ready"

    # 2. Admin triggers Google Sheet sync -> pulls row #2 ("Jane Lead"), auto-provisions Standard user & writes credentials back to Sheet
    st, _, sync_body, _ = app.handle_post("/api/admin/sheets/sync", b"{}", headers=admin_cookie)
    assert st == 200
    sync_res = json.loads(sync_body)
    assert sync_res["ok"] is True
    assert sync_res["imported_users"] == 1

    jane_row = sheet_rows[0]["data"]
    assert jane_row["User ID"] == "jane"
    assert len(jane_row["Password"]) >= 8
    assert jane_row["Access Type"] == "Standard"
    assert jane_row["Provisioning Status"] == "Ready"

    # Auto-provisioned Landing Form user can log in immediately using the credentials written to Sheet!
    st_jl, _, jl_body, _ = app.handle_post(
        "/api/auth/login",
        json.dumps({"user_id": jane_row["User ID"], "password": jane_row["Password"]}).encode("utf-8"),
    )
    assert st_jl == 200
    jl_user = json.loads(jl_body)["user"]
    assert jl_user["role"] == "standard"
    assert jl_user["run_limit"] == 1
    assert jl_user["source"] == "google_sheet"

    # 3. Duplicate email added in Sheet must NOT overwrite Carl; marks Duplicate - Existing User
    sheet_rows.append(
        {
            "row_index": 4,
            "data": {
                "Timestamp": "2026-12-09T10:05:00Z",
                "Full Name": "Carl Dup",
                "Email": "carl@carlapparel.com",
                "Company Website": "carlapparel.com",
                "Access Type": "",
                "User ID": "",
                "Password": "",
                "Provisioning Status": "",
                "Source": "Landing Form",
                "Email Sent": "",
            },
        }
    )
    st, _, sync_body2, _ = app.handle_post("/api/admin/sheets/sync", b"{}", headers=admin_cookie)
    assert st == 200
    sync_res2 = json.loads(sync_body2)
    assert sync_res2["skipped_duplicates"] == 1
    assert sheet_rows[2]["data"]["Provisioning Status"] == "Duplicate - Existing User"

    # 4. Admin toggles Special Access ON for Jane -> immediately updates Access Type='Special' in Sheet row #2
    st, _, u_body, _ = app.handle_post(
        "/api/admin/users/jane/update",
        json.dumps({"special_access": True}).encode("utf-8"),
        headers=admin_cookie,
    )
    assert st == 200
    assert json.loads(u_body)["sheet_synced"] is True
    assert sheet_rows[0]["data"]["Access Type"] == "Special"

    # Suppress unused import warning on AuthStore
    assert callable(AuthStore)


@responses.activate
def test_self_signup_provisions_standard_user_syncs_sheet_and_enforces_safeguards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    bridge_url = "https://script.google.com/macros/s/test-signup-bridge/exec"
    monkeypatch.setenv("ADMIN_USERNAME", "rootadmin")
    monkeypatch.setenv("ADMIN_PASSWORD", "SecretAdmin!2026")
    monkeypatch.setenv("GOOGLE_APPS_SCRIPT_URL", bridge_url)
    monkeypatch.setenv("GOOGLE_APPS_SCRIPT_SECRET", "bridge-secret-xyz")
    monkeypatch.setenv("GOOGLE_SHEET_TAB_NAME", "Users")
    monkeypatch.setenv("ENABLE_SELF_SIGNUP", "true")
    monkeypatch.setenv("EMAIL_PROVIDER", "disabled")

    sheet_rows: list[dict] = []

    def _apps_script_handler(request):
        payload = json.loads(request.body.decode("utf-8"))
        assert payload["secret"] == "bridge-secret-xyz"
        if payload["action"] == "append":
            next_idx = len(sheet_rows) + 2
            sheet_rows.append({"row_index": next_idx, "data": dict(payload["data"])})
            return (200, {}, json.dumps({"ok": True, "row_index": next_idx}))
        return (200, {}, json.dumps({"ok": True, "rows": sheet_rows}))

    responses.add_callback(
        responses.POST,
        bridge_url,
        callback=_apps_script_handler,
        content_type="application/json",
    )

    app = WebApp(
        runs_root=tmp_path / "runs",
        auth_db_path=tmp_path / "data" / "portal.db",
        require_auth=True,
    )

    # 1. /api/auth/me advertises self_signup_enabled=True
    st_me, _, me_body, _ = app.handle_get("/api/auth/me")
    assert st_me == 200
    assert json.loads(me_body)["self_signup_enabled"] is True

    # 2. Validation failures return 400 (invalid email or personal webmail domains)
    st_bad_email, _, _, _ = app.handle_post(
        "/api/auth/signup",
        json.dumps({"email": "not-an-email"}).encode("utf-8"),
        client_ip="10.0.0.1",
    )
    assert st_bad_email == 400

    for personal_addr in ["jane.doe@gmail.com", "shopper@yahoo.co.uk", "test@outlook.com"]:
        st_pers, _, pers_body, _ = app.handle_post(
            "/api/auth/signup",
            json.dumps({"email": personal_addr}).encode("utf-8"),
            client_ip="10.0.0.1",
        )
        assert st_pers == 400
        assert json.loads(pers_body)["code"] == "PERSONAL_EMAIL_NOT_ALLOWED"

    # 3. Honeypot silently returns 200 without creating a user or writing to Sheet
    st_hp, _, hp_body, _ = app.handle_post(
        "/api/auth/signup",
        json.dumps(
            {
                "email": "bot@spam.example",
                "website_confirm": "http://spam-bot.example",
            }
        ).encode("utf-8"),
        client_ip="10.0.0.2",
    )
    assert st_hp == 200
    assert json.loads(hp_body)["ok"] is True
    assert app.auth_store.find_user_by_email("bot@spam.example") is None
    assert len(sheet_rows) == 0

    # 4. Email-only signup provisions Standard (1-run) user, pushes to Sheet with blank Website/Name & Login Sign-Up source
    st_ok, _, ok_body, _ = app.handle_post(
        "/api/auth/signup",
        json.dumps({"email": "sarah.jenkins@nordicboots.co.uk"}).encode("utf-8"),
        client_ip="10.0.0.3",
    )
    assert st_ok == 201
    app.wait_for_background_tasks()
    ok_res = json.loads(ok_body)
    assert ok_res["ok"] is True
    assert ok_res["email"] == "sarah.jenkins@nordicboots.co.uk"
    assert "generated_password" not in ok_res
    assert "password" not in ok_res

    stored = app.auth_store.find_user_by_email("sarah.jenkins@nordicboots.co.uk")
    assert stored is not None
    assert stored["role"] == "standard"
    assert stored["special_access"] is False
    assert stored["run_limit"] == 1
    assert stored["source"] == "self_signup"
    assert stored["company_website"] == ""
    assert stored["full_name"] == ""
    assert stored["sheet_sync_pending"] is False
    assert stored["sheet_row_index"] == 2

    assert len(sheet_rows) == 1
    sheet_row = sheet_rows[0]["data"]
    assert sheet_row["Full Name"] == ""
    assert sheet_row["Email"] == "sarah.jenkins@nordicboots.co.uk"
    assert sheet_row["Company Website"] == ""
    assert sheet_row["Access Type"] == "Standard"
    assert sheet_row["Source"] == "Login Sign-Up"
    assert sheet_row["Provisioning Status"] == "Ready"
    assert sheet_row["Email Sent"] == ""
    assert sheet_row["User ID"] == stored["user_id"]
    assert len(sheet_row["Password"]) >= 8

    # Password pushed to Sheet works cleanly for login
    st_login, _, login_body, _ = app.handle_post(
        "/api/auth/login",
        json.dumps({"user_id": sheet_row["User ID"], "password": sheet_row["Password"]}).encode("utf-8"),
    )
    assert st_login == 200
    assert json.loads(login_body)["user"]["user_id"] == stored["user_id"]

    # 5. Duplicate email returns 409 Conflict
    st_dup, _, dup_body, _ = app.handle_post(
        "/api/auth/signup",
        json.dumps({"email": "SARAH.JENKINS@nordicboots.co.uk"}).encode("utf-8"),
        client_ip="10.0.0.4",
    )
    assert st_dup == 409
    assert json.loads(dup_body)["code"] == "EMAIL_EXISTS"

    # 6. Rate limiting blocks 6th signup attempt from same IP within the window (429)
    for i in range(5):
        st_r, _, _, _ = app.handle_post(
            "/api/auth/signup",
            json.dumps({"email": f"rate{i}@retailer-corp.org"}).encode("utf-8"),
            client_ip="192.168.10.50",
        )
        assert st_r == 201
    app.wait_for_background_tasks()
    st_rl, _, rl_body, _ = app.handle_post(
        "/api/auth/signup",
        json.dumps({"email": "rate_blocked@retailer-corp.org"}).encode("utf-8"),
        client_ip="192.168.10.50",
    )
    assert st_rl == 429
    assert json.loads(rl_body)["code"] == "RATE_LIMITED"

    # 7. Admin Portal email-only user creation (auto-generates user_id & password, keeps company_website blank,
    #    and STILL allows personal email domains with no backend block)
    _, _, _, adm_hdrs = app.handle_post(
        "/api/auth/login",
        json.dumps({"user_id": "rootadmin", "password": "SecretAdmin!2026"}).encode("utf-8"),
    )
    admin_cookie = _extract_cookie_header(adm_hdrs)

    st_adm1, _, adm1_body, _ = app.handle_post(
        "/api/admin/users",
        json.dumps({"email": "alex@retailbrand.com", "special_access": False}).encode("utf-8"),
        headers=admin_cookie,
    )
    assert st_adm1 == 201
    adm1 = json.loads(adm1_body)
    assert adm1["user"]["user_id"] == "alex"
    assert adm1["user"]["company_website"] == ""
    assert len(adm1["generated_password"]) >= 8

    st_adm_pers, _, adm_pers_body, _ = app.handle_post(
        "/api/admin/users",
        json.dumps({"email": "tester@gmail.com", "special_access": False}).encode("utf-8"),
        headers=admin_cookie,
    )
    assert st_adm_pers == 201
    assert json.loads(adm_pers_body)["user"]["email"] == "tester@gmail.com"

    # 8. Disabling ENABLE_SELF_SIGNUP returns 403 and updates /api/auth/me
    monkeypatch.setenv("ENABLE_SELF_SIGNUP", "false")
    _, _, me_disabled_body, _ = app.handle_get("/api/auth/me")
    assert json.loads(me_disabled_body)["self_signup_enabled"] is False
    st_dis, _, _, _ = app.handle_post(
        "/api/auth/signup",
        json.dumps({"email": "disabled@retailer-corp.org"}).encode("utf-8"),
        client_ip="10.0.0.99",
    )
    assert st_dis == 403


@responses.activate
def test_automated_emails_for_signup_admin_create_resend_and_test_endpoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    # 1. Compact email template rendering
    subj, text_body, html_body = render_login_credentials_email(
        user_id="sarah.jenkins",
        password="Xk7M-9pQr-2vTn",
        portal_url="https://darkdata.example.com",
    )
    assert "login details" in subj.lower()
    assert "Hi there," in text_body
    assert "sarah.jenkins" in text_body and "Xk7M-9pQr-2vTn" in text_body
    assert "https://darkdata.example.com" in text_body
    assert "https://darkdata.example.com" in html_body
    assert len(text_body) < 300

    # 2. Legacy SQLite migration adds welcome_email columns without data loss
    legacy_db = tmp_path / "data" / "legacy.db"
    legacy_db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(legacy_db))
    conn.execute(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT UNIQUE NOT NULL,
            user_id_lower TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL,
            full_name TEXT DEFAULT '',
            company_website TEXT DEFAULT '',
            email TEXT DEFAULT '',
            email_lower TEXT DEFAULT '',
            is_active INTEGER DEFAULT 1,
            run_limit INTEGER NULL,
            source TEXT DEFAULT 'admin_portal',
            sheet_row_index INTEGER NULL,
            sheet_sync_pending INTEGER DEFAULT 0,
            pending_sheet_password TEXT NULL,
            created_at TEXT NOT NULL,
            last_login_at TEXT NULL
        )
        """
    )
    conn.commit()
    conn.close()
    migrated_store = AuthStore(db_path=legacy_db)
    assert migrated_store.get_user("admin") is not None
    migrated_store.close()

    # 3. Mock SMTP & Apps Script
    sent_messages: list[dict] = []

    class _FakeSMTPSSL:
        def __init__(self, host, port, timeout=10):
            self.host = host
            self.port = port

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, user, password):
            assert user == "noreply@darkdata.co"
            assert password == "app-secret-pw"

        def send_message(self, msg):
            sent_messages.append(
                {
                    "mode": "ssl",
                    "to": msg["To"],
                    "subject": msg["Subject"],
                    "body": msg.get_body(preferencelist=("plain",)).get_content(),
                }
            )

    class _FakeSMTPStartTLS:
        def __init__(self, host, port, timeout=10):
            self.started_tls = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def ehlo(self):
            return None

        def starttls(self):
            self.started_tls = True

        def login(self, user, password):
            return None

        def send_message(self, msg):
            assert self.started_tls is True
            sent_messages.append(
                {
                    "mode": "starttls",
                    "to": msg["To"],
                    "subject": msg["Subject"],
                    "body": msg.get_body(preferencelist=("plain",)).get_content(),
                }
            )

    monkeypatch.setattr(smtplib, "SMTP_SSL", _FakeSMTPSSL)
    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTPStartTLS)

    bridge_url = "https://script.google.com/macros/s/test-email-bridge/exec"
    monkeypatch.setenv("ADMIN_USERNAME", "rootadmin")
    monkeypatch.setenv("ADMIN_PASSWORD", "SecretAdmin!2026")
    monkeypatch.setenv("GOOGLE_APPS_SCRIPT_URL", bridge_url)
    monkeypatch.setenv("GOOGLE_APPS_SCRIPT_SECRET", "bridge-secret-xyz")
    monkeypatch.setenv("GOOGLE_SHEET_TAB_NAME", "Users")
    monkeypatch.setenv("EMAIL_PROVIDER", "smtp")
    monkeypatch.setenv("PORTAL_PUBLIC_URL", "https://portal.darkdata.co")
    monkeypatch.setenv("SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setenv("SMTP_PORT", "465")
    monkeypatch.setenv("SMTP_USE_SSL", "true")
    monkeypatch.setenv("SMTP_USER", "noreply@darkdata.co")
    monkeypatch.setenv("SMTP_PASSWORD", "app-secret-pw")
    monkeypatch.setenv("SMTP_FROM_EMAIL", "noreply@darkdata.co")

    sheet_rows: list[dict] = []

    def _apps_script_handler(request):
        payload = json.loads(request.body.decode("utf-8"))
        action = payload["action"]
        if action == "append":
            next_idx = len(sheet_rows) + 2
            sheet_rows.append({"row_index": next_idx, "data": dict(payload["data"])})
            return (200, {}, json.dumps({"ok": True, "row_index": next_idx}))
        if action == "update_row":
            target_idx = int(payload["row_index"])
            for row in sheet_rows:
                if row["row_index"] == target_idx:
                    row["data"].update(payload["data"])
                    return (200, {}, json.dumps({"ok": True, "row_index": target_idx}))
            return (200, {}, json.dumps({"ok": False, "error": "Row not found"}))
        return (200, {}, json.dumps({"ok": True, "rows": sheet_rows}))

    responses.add_callback(
        responses.POST,
        bridge_url,
        callback=_apps_script_handler,
        content_type="application/json",
    )

    app = WebApp(
        runs_root=tmp_path / "runs",
        auth_db_path=tmp_path / "data" / "portal.db",
        require_auth=True,
    )

    # Admin login & verify email status exposed on overview/users
    _, _, _, adm_hdrs = app.handle_post(
        "/api/auth/login",
        json.dumps({"user_id": "rootadmin", "password": "SecretAdmin!2026"}).encode("utf-8"),
    )
    admin_cookie = _extract_cookie_header(adm_hdrs)

    st_ov, _, ov_body, _ = app.handle_get("/api/admin/overview", headers=admin_cookie)
    assert st_ov == 200
    assert json.loads(ov_body)["email"]["configured"] is True

    # 4. Self-signup sends email FIRST in background & stamps Email Sent on Sheet append
    st_su, _, _su_body, _ = app.handle_post(
        "/api/auth/signup",
        json.dumps({"email": "elena@nordicstyle.co.uk"}).encode("utf-8"),
        client_ip="10.0.1.10",
    )
    assert st_su == 201
    app.wait_for_background_tasks()

    assert len(sent_messages) == 1
    assert sent_messages[0]["to"] == "elena@nordicstyle.co.uk"
    assert "https://portal.darkdata.co" in sent_messages[0]["body"]
    assert len(sheet_rows) == 1
    assert sheet_rows[0]["data"]["Email Sent"].startswith("Sent · ")
    elena_db = app.auth_store.find_user_by_email("elena@nordicstyle.co.uk")
    assert elena_db is not None and elena_db["welcome_email_sent_at"] is not None

    # 5. Admin creates user with send_email=True -> immediately emailed & stamped
    st_ac, _, ac_body, _ = app.handle_post(
        "/api/admin/users",
        json.dumps({"email": "marcus@footwear.io", "special_access": False, "send_email": True}).encode("utf-8"),
        headers=admin_cookie,
    )
    assert st_ac == 201
    ac_res = json.loads(ac_body)
    assert ac_res["email_sent"] is True
    assert ac_res["email_error"] is None
    assert sent_messages[-1]["to"] == "marcus@footwear.io"
    assert ac_res["generated_password"] in sent_messages[-1]["body"]
    assert sheet_rows[1]["data"]["Email Sent"].startswith("Sent · ")

    # 6. Admin creates user with send_email=False, then triggers /send-email with explicit password (no PW reset!)
    st_ac2, _, ac2_body, _ = app.handle_post(
        "/api/admin/users",
        json.dumps({"email": "nina@footwear.io", "special_access": True, "send_email": False}).encode("utf-8"),
        headers=admin_cookie,
    )
    assert st_ac2 == 201
    ac2_res = json.loads(ac2_body)
    assert ac2_res["email_sent"] is False
    nina_uid = ac2_res["user"]["user_id"]
    nina_pw = ac2_res["generated_password"]

    st_se1, _, se1_body, _ = app.handle_post(
        f"/api/admin/users/{nina_uid}/send-email",
        json.dumps({"password": nina_pw}).encode("utf-8"),
        headers=admin_cookie,
    )
    assert st_se1 == 200
    se1_res = json.loads(se1_body)
    assert se1_res["email_sent"] is True
    assert se1_res["password_was_reset"] is False
    assert nina_pw in sent_messages[-1]["body"]
    assert sheet_rows[2]["data"]["Email Sent"].startswith("Sent · ")

    # 7. Calling /send-email without password generates a fresh password and emails it
    st_se2, _, se2_body, _ = app.handle_post(
        f"/api/admin/users/{nina_uid}/send-email",
        b"{}",
        headers=admin_cookie,
    )
    assert st_se2 == 200
    se2_res = json.loads(se2_body)
    assert se2_res["email_sent"] is True
    assert se2_res["password_was_reset"] is True
    assert se2_res["generated_password"] != nina_pw
    assert se2_res["generated_password"] in sent_messages[-1]["body"]

    # 8. Test email endpoint works over STARTTLS (port 587) too
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USE_SSL", "false")
    app_starttls = WebApp(
        runs_root=tmp_path / "runs",
        auth_db_path=tmp_path / "data" / "portal.db",
        require_auth=True,
    )
    st_te, _, te_body, _ = app_starttls.handle_post(
        "/api/admin/email/test",
        json.dumps({"to_email": "ops@mobius.com"}).encode("utf-8"),
        headers=admin_cookie,
    )
    assert st_te == 200
    assert json.loads(te_body)["ok"] is True
    assert sent_messages[-1]["mode"] == "starttls"
    assert sent_messages[-1]["to"] == "ops@mobius.com"


def test_admin_can_stop_ongoing_and_stale_runs_without_delivery_queue_pollution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    import threading
    import darkdata_scraper.web.job_manager as jm_mod

    monkeypatch.setenv("ADMIN_USERNAME", "rootadmin")
    monkeypatch.setenv("ADMIN_PASSWORD", "SecretAdmin!2026")
    monkeypatch.setenv("GOOGLE_APPS_SCRIPT_URL", "")
    monkeypatch.setenv("EMAIL_PROVIDER", "disabled")
    monkeypatch.setenv("OPENAI_API_KEY", "")

    app = WebApp(
        runs_root=tmp_path / "runs",
        fixtures_dir=Path(__file__).parent / "fixtures",
        auth_db_path=tmp_path / "data" / "portal.db",
        require_auth=True,
    )

    _, _, _, adm_hdrs = app.handle_post(
        "/api/auth/login",
        json.dumps({"user_id": "rootadmin", "password": "SecretAdmin!2026"}).encode("utf-8"),
    )
    admin_cookie = _extract_cookie_header(adm_hdrs)

    # Create Standard (1-run) user
    st_u, _, u_body, _ = app.handle_post(
        "/api/admin/users",
        json.dumps({"email": "sam@retailco.com", "special_access": False}).encode("utf-8"),
        headers=admin_cookie,
    )
    assert st_u == 201
    sam = json.loads(u_body)
    _, _, _, sam_hdrs = app.handle_post(
        "/api/auth/login",
        json.dumps({"user_id": sam["user"]["user_id"], "password": sam["generated_password"]}).encode("utf-8"),
    )
    sam_cookie = _extract_cookie_header(sam_hdrs)

    # Gate worker mid-discovery so we can deterministically cancel an active running job
    entered_discover = threading.Event()
    release_discover = threading.Event()

    def _blocking_discover(*args, **kwargs):
        on_event = kwargs.get("on_event")
        entered_discover.set()
        release_discover.wait(timeout=5.0)
        if on_event:
            on_event("checking cancellation gate")
        raise AssertionError("Worker should have aborted via JobCancelledError before continuing")

    monkeypatch.setattr(jm_mod, "discover_pdp_links", _blocking_discover)

    st_start, _, start_body, _ = app.handle_post(
        "/api/analyze-url",
        json.dumps({"url": "https://example.com/boots", "mode": "mock"}).encode("utf-8"),
        headers=sam_cookie,
    )
    assert st_start == 202
    started = json.loads(start_body)
    run_id = started["run_id"]
    job_id = started["job_id"]

    assert entered_discover.wait(timeout=3.0)

    # Non-admin user cannot stop runs
    st_forbid, _, _, _ = app.handle_post(
        f"/api/admin/runs/{run_id}/stop",
        b"{}",
        headers=sam_cookie,
    )
    assert st_forbid == 403

    # Admin stops the active run
    st_stop, _, stop_body, _ = app.handle_post(
        f"/api/admin/runs/{run_id}/stop",
        b"{}",
        headers=admin_cookie,
    )
    assert st_stop == 200
    stop_res = json.loads(stop_body)
    assert stop_res["ok"] is True
    assert stop_res["status"] == "cancelled"
    assert stop_res["was_active"] is True

    # Release worker so it hits _check_cancelled -> JobCancelledError
    release_discover.set()
    deadline = time.time() + 3.0
    job_snap = app.job_manager.get_job(job_id)
    while job_snap is not None and time.time() < deadline:
        if job_snap.status == "cancelled":
            break
        time.sleep(0.05)
        job_snap = app.job_manager.get_job(job_id)

    assert job_snap is not None
    assert job_snap.status == "cancelled"
    assert job_snap.team_followup is False

    # Delivery queue must NOT contain admin-stopped runs, and Standard user's 1-run quota is restored
    assert app.auth_store.list_delivery_queue(tmp_path / "runs") == []
    rec = app.auth_store.get_run_record(run_id)
    assert rec is not None and rec["status"] == "cancelled"
    refreshed_sam = app.auth_store.get_user(sam["user"]["user_id"])
    assert refreshed_sam is not None
    assert refreshed_sam["runs_used"] == 0
    assert refreshed_sam["can_run"] is True

    # Stale DB run (e.g., orphaned from before a server restart) can also be marked stopped
    ok_res, _ = app.auth_store.reserve_run_slot(
        owner_user_id=sam["user"]["user_id"],
        run_id="stale-orphan-run",
        job_id="stalejob",
        input_url="https://example.com/coats",
        domain="example.com",
        retailer_name="Example",
    )
    assert ok_res is True
    app.auth_store.update_run_record("stale-orphan-run", status="running")

    st_stale, _, stale_body, _ = app.handle_post(
        "/api/admin/runs/stale-orphan-run/stop",
        b"{}",
        headers=admin_cookie,
    )
    assert st_stale == 200
    stale_res = json.loads(stale_body)
    assert stale_res["status"] == "cancelled"
    assert stale_res["was_active"] is False
    assert app.auth_store.get_run_record("stale-orphan-run")["status"] == "cancelled"

    # Unknown run_id returns 404
    st_missing, _, _, _ = app.handle_post(
        "/api/admin/runs/nonexistent-run-id/stop",
        b"{}",
        headers=admin_cookie,
    )
    assert st_missing == 404


@responses.activate
def test_admin_delete_run_and_delete_user_full_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    import threading
    import darkdata_scraper.web.job_manager as jm_mod

    bridge_url = "https://script.google.com/macros/s/test-delete-bridge/exec"
    monkeypatch.setenv("ADMIN_USERNAME", "rootadmin")
    monkeypatch.setenv("ADMIN_PASSWORD", "SecretAdmin!2026")
    monkeypatch.setenv("GOOGLE_APPS_SCRIPT_URL", bridge_url)
    monkeypatch.setenv("GOOGLE_APPS_SCRIPT_SECRET", "bridge-secret-del")
    monkeypatch.setenv("GOOGLE_SHEET_TAB_NAME", "Users")
    monkeypatch.setenv("EMAIL_PROVIDER", "disabled")
    monkeypatch.setenv("OPENAI_API_KEY", "")

    sheet_rows: list[dict] = []

    def _apps_script_handler(request):
        payload = json.loads(request.body.decode("utf-8"))
        action = payload["action"]
        if action == "append":
            next_idx = len(sheet_rows) + 2
            sheet_rows.append({"row_index": next_idx, "data": dict(payload["data"])})
            return (200, {}, json.dumps({"ok": True, "row_index": next_idx}))
        if action == "update_row":
            target_idx = int(payload["row_index"])
            for row in sheet_rows:
                if row["row_index"] == target_idx:
                    row["data"].update(payload["data"])
                    return (200, {}, json.dumps({"ok": True, "row_index": target_idx}))
            return (200, {}, json.dumps({"ok": False, "error": "Row not found"}))
        return (200, {}, json.dumps({"ok": True, "rows": sheet_rows}))

    responses.add_callback(
        responses.POST,
        bridge_url,
        callback=_apps_script_handler,
        content_type="application/json",
    )

    runs_root = tmp_path / "runs"
    app = WebApp(
        runs_root=runs_root,
        fixtures_dir=Path(__file__).parent / "fixtures",
        auth_db_path=tmp_path / "data" / "portal.db",
        require_auth=True,
    )

    _, _, _, adm_hdrs = app.handle_post(
        "/api/auth/login",
        json.dumps({"user_id": "rootadmin", "password": "SecretAdmin!2026"}).encode("utf-8"),
    )
    admin_cookie = _extract_cookie_header(adm_hdrs)

    # Create two users synced to sheet
    _, _, u1_body, _ = app.handle_post(
        "/api/admin/users",
        json.dumps({"email": "alice@brandone.com", "special_access": True}).encode("utf-8"),
        headers=admin_cookie,
    )
    u1 = json.loads(u1_body)["user"]
    u1_pw = json.loads(u1_body)["generated_password"]

    _, _, u2_body, _ = app.handle_post(
        "/api/admin/users",
        json.dumps({"email": "bob@brandtwo.com", "special_access": True}).encode("utf-8"),
        headers=admin_cookie,
    )
    u2 = json.loads(u2_body)["user"]
    u2_pw = json.loads(u2_body)["generated_password"]

    _, _, _, u1_hdrs = app.handle_post(
        "/api/auth/login",
        json.dumps({"user_id": u1["user_id"], "password": u1_pw}).encode("utf-8"),
    )
    u1_cookie = _extract_cookie_header(u1_hdrs)

    _, _, _, u2_hdrs = app.handle_post(
        "/api/auth/login",
        json.dumps({"user_id": u2["user_id"], "password": u2_pw}).encode("utf-8"),
    )
    u2_cookie = _extract_cookie_header(u2_hdrs)

    # 1. Create a disk run + delivery queue entry + legacy JSONL record for Alice
    run_a = "run-alice-1"
    app.auth_store.reserve_run_slot(
        owner_user_id=u1["user_id"],
        run_id=run_a,
        job_id="j1",
        input_url="https://brandone.com/boots",
        domain="brandone.com",
        retailer_name="BrandOne",
    )
    app.auth_store.update_run_record(run_a, status="assisted_followup")
    app.auth_store.record_delivery_queue_item(
        run_id=run_a,
        job_id="j1",
        owner_user_id=u1["user_id"],
        input_url="https://brandone.com/boots",
        domain="brandone.com",
        retailer_name="BrandOne",
        stopped_at_stage="discover",
        internal_reason="blocked",
    )
    (runs_root / run_a).mkdir(parents=True, exist_ok=True)
    (runs_root / run_a / "dashboard_data.json").write_text('{"meta":{"retailer_name":"BrandOne"}}', encoding="utf-8")
    (runs_root / "manual_followup_requests.jsonl").write_text(
        json.dumps({"run_id": run_a, "retailer_name": "BrandOne"}) + "\n"
        + json.dumps({"run_id": "keep-other-run", "retailer_name": "Other"}) + "\n",
        encoding="utf-8",
    )

    # Non-admin cannot delete a run
    st_forb, _, _, _ = app.handle_post(f"/api/admin/runs/{run_a}/delete", b"{}", headers=u1_cookie)
    assert st_forb == 403

    # Admin deletes run_a -> cleared from DB, disk, delivery_queue, and manual_followup_requests.jsonl
    st_del_r, _, del_r_body, _ = app.handle_post(f"/api/admin/runs/{run_a}/delete", b"{}", headers=admin_cookie)
    assert st_del_r == 200
    assert json.loads(del_r_body)["deleted_from_disk"] is True
    assert not (runs_root / run_a).exists()
    assert app.auth_store.get_run_record(run_a) is None
    assert all(r["run_id"] != run_a for r in app.auth_store.list_all_runs(runs_root))
    assert all(q["run_id"] != run_a for q in app.auth_store.list_delivery_queue(runs_root))
    jsonl_left = (runs_root / "manual_followup_requests.jsonl").read_text(encoding="utf-8")
    assert run_a not in jsonl_left and "keep-other-run" in jsonl_left

    # 2. Legacy disk-only run can also be deleted
    legacy_id = "legacy-disk-only-2026"
    (runs_root / legacy_id).mkdir(parents=True, exist_ok=True)
    (runs_root / legacy_id / "dashboard_data.json").write_text('{"meta":{"retailer_name":"Legacy"}}', encoding="utf-8")
    st_leg, _, _, _ = app.handle_post(f"/api/admin/runs/{legacy_id}/delete", b"{}", headers=admin_cookie)
    assert st_leg == 200
    assert not (runs_root / legacy_id).exists()

    # 3. Active running job can be deleted directly (stops thread & keeps dir gone)
    entered = threading.Event()
    release = threading.Event()

    def _slow_discover(*args, **kwargs):
        entered.set()
        release.wait(timeout=4.0)
        if kwargs.get("on_event"):
            kwargs["on_event"]("abort gate")
        raise AssertionError("Should have cancelled")

    monkeypatch.setattr(jm_mod, "discover_pdp_links", _slow_discover)
    _, _, live_body, _ = app.handle_post(
        "/api/analyze-url",
        json.dumps({"url": "https://brandone.com/coats", "mode": "mock"}).encode("utf-8"),
        headers=u1_cookie,
    )
    live_rid = json.loads(live_body)["run_id"]
    assert entered.wait(timeout=3.0)
    st_del_live, _, _, _ = app.handle_post(f"/api/admin/runs/{live_rid}/delete", b"{}", headers=admin_cookie)
    assert st_del_live == 200
    release.set()
    time.sleep(0.25)
    assert not (runs_root / live_rid).exists()
    assert app.auth_store.get_run_record(live_rid) is None

    # 4. Cannot delete admin user
    st_adm_del, _, _, _ = app.handle_post("/api/admin/users/rootadmin/delete", b"{}", headers=admin_cookie)
    assert st_adm_del == 400

    # 5. Delete Alice with delete_runs=False -> revokes session, keeps her remaining run archived, marks sheet Deleted
    app.auth_store.reserve_run_slot(
        owner_user_id=u1["user_id"],
        run_id="alice-keep-run",
        job_id="j2",
        input_url="https://brandone.com/bags",
        domain="brandone.com",
        retailer_name="BrandOne",
    )
    (runs_root / "alice-keep-run").mkdir(parents=True, exist_ok=True)
    st_du1, _, du1_body, _ = app.handle_post(
        f"/api/admin/users/{u1['user_id']}/delete",
        json.dumps({"delete_runs": False}).encode("utf-8"),
        headers=admin_cookie,
    )
    assert st_du1 == 200
    du1_res = json.loads(du1_body)
    assert du1_res["deleted_runs_count"] == 0
    assert du1_res["sheet_synced"] is True
    assert sheet_rows[0]["data"]["Provisioning Status"] == "Deleted"
    assert app.auth_store.get_user(u1["user_id"]) is None
    _, _, me_u1_after, _ = app.handle_get("/api/auth/me", headers=u1_cookie)
    assert json.loads(me_u1_after)["authenticated"] is False
    kept_rec = app.auth_store.get_run_record("alice-keep-run")
    assert kept_rec is not None and kept_rec["owner_user_id"] == f"deleted:{u1['user_id']}"

    # 6. Delete Bob with delete_runs=True -> deletes Bob AND his owned runs from DB+disk, and sync_once ignores Deleted rows!
    app.auth_store.reserve_run_slot(
        owner_user_id=u2["user_id"],
        run_id="bob-cascade-run",
        job_id="j3",
        input_url="https://brandtwo.com/shoes",
        domain="brandtwo.com",
        retailer_name="BrandTwo",
    )
    (runs_root / "bob-cascade-run").mkdir(parents=True, exist_ok=True)
    st_du2, _, du2_body, _ = app.handle_post(
        f"/api/admin/users/{u2['user_id']}/delete",
        json.dumps({"delete_runs": True}).encode("utf-8"),
        headers=admin_cookie,
    )
    assert st_du2 == 200
    du2_res = json.loads(du2_body)
    assert du2_res["deleted_runs_count"] == 1
    assert not (runs_root / "bob-cascade-run").exists()
    assert app.auth_store.get_run_record("bob-cascade-run") is None
    assert sheet_rows[1]["data"]["Provisioning Status"] == "Deleted"

    # Simulate deleted lead having empty User ID/Password in sheet -> must NOT be re-imported on sync!
    sheet_rows[0]["data"]["User ID"] = ""
    sheet_rows[0]["data"]["Password"] = ""
    sync_res = app.sheets_sync.sync_once()
    assert sync_res["imported_users"] == 0
    assert app.auth_store.find_user_by_email("alice@brandone.com") is None
