"""Two-way Google Sheets sync client & background worker via Google Apps Script Web App."""

from __future__ import annotations

import os
import threading
from datetime import datetime, timezone
from typing import Any

import requests
from pydantic import BaseModel

from darkdata_scraper.config import load_local_env
from darkdata_scraper.web.auth_store import AuthStore, generate_readable_password


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class GoogleSheetsConfig(BaseModel):
    """Runtime settings for Google Apps Script bridge connection."""

    script_url: str = ""
    secret: str = ""
    tab_name: str = "Users"
    sync_interval_seconds: int = 60

    @classmethod
    def from_env(cls) -> "GoogleSheetsConfig":
        load_local_env()
        url = (os.environ.get("GOOGLE_APPS_SCRIPT_URL") or "").strip()
        secret = (os.environ.get("GOOGLE_APPS_SCRIPT_SECRET") or "").strip()
        tab = (os.environ.get("GOOGLE_SHEET_TAB_NAME") or "Users").strip() or "Users"
        try:
            interval = max(10, int(os.environ.get("GOOGLE_SHEET_SYNC_INTERVAL_SECONDS") or "60"))
        except ValueError:
            interval = 60
        return cls(
            script_url=url,
            secret=secret,
            tab_name=tab,
            sync_interval_seconds=interval,
        )

    @property
    def configured(self) -> bool:
        return bool(self.script_url)


class AppsScriptSheetsClient:
    """Thin HTTPS JSON client for our Google Apps Script Web App bridge."""

    def __init__(self, config: GoogleSheetsConfig) -> None:
        self.config = config

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.config.configured:
            raise RuntimeError("GOOGLE_APPS_SCRIPT_URL is not configured.")
        body = {
            "secret": self.config.secret,
            "sheet_name": self.config.tab_name,
            **payload,
        }
        resp = requests.post(
            self.config.script_url,
            json=body,
            timeout=25,
            allow_redirects=True,
        )
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict) or not data.get("ok"):
            err = data.get("error") if isinstance(data, dict) else "Invalid response from Apps Script bridge"
            raise RuntimeError(str(err))
        return data

    def list_rows(self) -> list[dict[str, Any]]:
        data = self._post({"action": "list"})
        rows = data.get("rows")
        return rows if isinstance(rows, list) else []

    def append_row(self, row_data: dict[str, Any]) -> int | None:
        data = self._post({"action": "append", "data": row_data})
        idx = data.get("row_index")
        return int(idx) if isinstance(idx, int) else None

    def update_row(self, row_index: int, row_data: dict[str, Any]) -> None:
        self._post({"action": "update_row", "row_index": row_index, "data": row_data})

    def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        html_body: str = "",
        from_name: str = "",
        reply_to: str = "",
    ) -> dict[str, Any]:
        return self._post(
            {
                "action": "send_email",
                "to": to_email,
                "subject": subject,
                "body": text_body,
                "html_body": html_body,
                "from_name": from_name,
                "reply_to": reply_to,
            }
        )


def _pick_field(row_data: dict[str, Any], *aliases: str) -> str:
    lowered = {str(k).strip().lower(): str(v or "").strip() for k, v in row_data.items()}
    for alias in aliases:
        val = lowered.get(alias.lower())
        if val:
            return val
    return ""


def _source_label(source: str | None) -> str:
    if source == "google_sheet":
        return "Landing Form"
    if source == "self_signup":
        return "Login Sign-Up"
    return "Admin Portal"


class GoogleSheetsSyncService:
    """Coordinates bidirectional sync between SQLite AuthStore and the Google Sheet."""

    def __init__(
        self,
        auth_store: AuthStore,
        config: GoogleSheetsConfig | None = None,
        client: AppsScriptSheetsClient | None = None,
    ) -> None:
        self.auth_store = auth_store
        self.config = config or GoogleSheetsConfig.from_env()
        self.client = client or AppsScriptSheetsClient(self.config)
        self._sync_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_status: dict[str, Any] = {
            "configured": self.config.configured,
            "last_synced_at": None,
            "last_error": None,
            "imported_users": 0,
            "pushed_users": 0,
            "skipped_duplicates": 0,
        }

    def get_status(self) -> dict[str, Any]:
        return dict(self._last_status)

    def push_user_to_sheet(
        self,
        user_dict: dict[str, Any],
        plain_password: str | None = None,
        email_sent_label: str | None = None,
    ) -> tuple[bool, str | None]:
        """Push a newly created or updated user row immediately to Google Sheets."""
        if not self.config.configured:
            return False, None

        access_label = "Special" if user_dict.get("role") == "special" else "Standard"
        source_label = _source_label(user_dict.get("source"))
        row_idx = user_dict.get("sheet_row_index")

        try:
            with self._sync_lock:
                if row_idx is None:
                    row_payload = {
                        "Timestamp": user_dict.get("created_at") or _utc_now_iso(),
                        "Full Name": user_dict.get("full_name") or "",
                        "Email": user_dict.get("email") or "",
                        "Company Website": user_dict.get("company_website") or "",
                        "Access Type": access_label,
                        "User ID": user_dict.get("user_id") or "",
                        "Password": plain_password or "",
                        "Provisioning Status": "Ready",
                        "Source": source_label,
                        "Email Sent": email_sent_label or "",
                    }
                    new_row_idx = self.client.append_row(row_payload)
                    self.auth_store.mark_sheet_synced(user_dict["user_id"], new_row_idx)
                else:
                    updates: dict[str, Any] = {
                        "Access Type": access_label,
                        "Company Website": user_dict.get("company_website") or "",
                        "Email": user_dict.get("email") or "",
                    }
                    if plain_password:
                        updates["Password"] = plain_password
                    if email_sent_label is not None:
                        updates["Email Sent"] = email_sent_label
                    self.client.update_row(int(row_idx), updates)
                    self.auth_store.mark_sheet_synced(user_dict["user_id"], int(row_idx))
            return True, None
        except Exception as exc:
            return False, str(exc)

    def update_email_sent_status(
        self,
        row_index: int | None,
        status_label: str,
    ) -> tuple[bool, str | None]:
        """Stamp the 'Email Sent' column for an already-synced sheet row."""
        if not self.config.configured or row_index is None:
            return False, None
        try:
            with self._sync_lock:
                self.client.update_row(int(row_index), {"Email Sent": status_label})
            return True, None
        except Exception as exc:
            return False, str(exc)

    def mark_user_deleted(self, row_index: int | None) -> tuple[bool, str | None]:
        """Mark an existing Google Sheet row as Deleted so it is never re-imported."""
        if not self.config.configured or row_index is None:
            return False, None
        try:
            with self._sync_lock:
                self.client.update_row(int(row_index), {"Provisioning Status": "Deleted"})
            return True, None
        except Exception as exc:
            return False, str(exc)

    def sync_once(self) -> dict[str, Any]:
        """Run one bidirectional pass: push pending local changes, then pull & provision new form leads."""
        if not self.config.configured:
            res = {
                "ok": False,
                "configured": False,
                "synced_at": _utc_now_iso(),
                "imported_users": 0,
                "pushed_users": 0,
                "skipped_duplicates": 0,
                "error": "Google Apps Script URL is not configured in .env.",
            }
            self._last_status = {
                **res,
                "last_synced_at": res["synced_at"],
                "last_error": res["error"],
            }
            return res

        imported = 0
        pushed = 0
        skipped_dups = 0
        errors: list[str] = []

        with self._sync_lock:
            # 1. Push any pending local users/edits created or modified while Sheet was unreachable
            for u in self.auth_store.get_pending_sheet_users():
                try:
                    access_label = "Special" if u.get("role") == "special" else "Standard"
                    row_idx = u.get("sheet_row_index")
                    pending_pw = u.get("pending_sheet_password")
                    if row_idx is None:
                        new_idx = self.client.append_row(
                            {
                                "Timestamp": u.get("created_at") or _utc_now_iso(),
                                "Full Name": u.get("full_name") or "",
                                "Email": u.get("email") or "",
                                "Company Website": u.get("company_website") or "",
                                "Access Type": access_label,
                                "User ID": u.get("user_id") or "",
                                "Password": pending_pw or "",
                                "Provisioning Status": "Ready",
                                "Source": _source_label(u.get("source")),
                                "Email Sent": "",
                            }
                        )
                        self.auth_store.mark_sheet_synced(u["user_id"], new_idx)
                    else:
                        upd: dict[str, Any] = {
                            "Access Type": access_label,
                            "Company Website": u.get("company_website") or "",
                            "Email": u.get("email") or "",
                        }
                        if pending_pw:
                            upd["Password"] = pending_pw
                        self.client.update_row(int(row_idx), upd)
                        self.auth_store.mark_sheet_synced(u["user_id"], int(row_idx))
                    pushed += 1
                except Exception as exc:
                    errors.append(f"Push {u.get('user_id')}: {exc}")

            # 2. Pull sheet rows and auto-provision new landing-form leads without User ID/Password
            try:
                rows = self.client.list_rows()
                for entry in rows:
                    row_index = entry.get("row_index")
                    data = entry.get("data")
                    if not isinstance(row_index, int) or not isinstance(data, dict):
                        continue

                    existing_uid = _pick_field(data, "User ID", "Username", "User")
                    existing_pw = _pick_field(data, "Password")
                    prov_status = _pick_field(data, "Provisioning Status", "Status").lower()
                    email = _pick_field(data, "Email", "Work Email", "Mail ID", "Email ID")
                    website = _pick_field(data, "Company Website", "Website", "Company URL", "URL")
                    full_name = _pick_field(data, "Full Name", "Name", "Contact Name")

                    if existing_uid or existing_pw:
                        continue
                    if prov_status in {
                        "ready",
                        "synced",
                        "duplicate",
                        "duplicate - existing user",
                        "provisioned",
                        "deleted",
                    }:
                        continue
                    if not email and not website:
                        continue

                    if email and self.auth_store.find_user_by_email(email) is not None:
                        self.client.update_row(
                            row_index,
                            {"Provisioning Status": "Duplicate - Existing User"},
                        )
                        skipped_dups += 1
                        continue

                    plain_pw = generate_readable_password()
                    created_user, _ = self.auth_store.create_user(
                        company_website=website,
                        email=email,
                        full_name=full_name,
                        password=plain_pw,
                        special_access=False,
                        source="google_sheet",
                        sheet_row_index=row_index,
                        sheet_sync_pending=False,
                    )
                    self.client.update_row(
                        row_index,
                        {
                            "Access Type": "Standard",
                            "User ID": created_user["user_id"],
                            "Password": plain_pw,
                            "Provisioning Status": "Ready",
                            "Source": "Landing Form",
                        },
                    )
                    imported += 1
            except Exception as exc:
                errors.append(f"Pull rows: {exc}")

        now_iso = _utc_now_iso()
        err_str = "; ".join(errors) if errors else None
        res = {
            "ok": err_str is None,
            "configured": True,
            "synced_at": now_iso,
            "imported_users": imported,
            "pushed_users": pushed,
            "skipped_duplicates": skipped_dups,
            "error": err_str,
        }
        self._last_status = {
            "configured": True,
            "last_synced_at": now_iso,
            "last_error": err_str,
            "imported_users": imported,
            "pushed_users": pushed,
            "skipped_duplicates": skipped_dups,
        }
        return res

    def start_background_worker(self) -> None:
        if not self.config.configured:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()

        def _loop() -> None:
            while not self._stop_event.is_set():
                try:
                    self.sync_once()
                except Exception:
                    pass
                self._stop_event.wait(self.config.sync_interval_seconds)

        self._thread = threading.Thread(target=_loop, daemon=True, name="google-sheets-sync")
        self._thread.start()

    def stop_background_worker(self) -> None:
        self._stop_event.set()
