"""Unit & integration tests for Portal Authentication, 3-Role RBAC/Quota, Admin Portal, and Two-Way Google Sheets Sync."""

from __future__ import annotations

import json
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
