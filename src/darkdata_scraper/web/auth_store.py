"""SQLite-backed authentication, RBAC quota, run ownership, and Team Delivery Queue store."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from darkdata_scraper.config import RunContext, load_local_env

UserRole = Literal["admin", "standard", "special"]
DeliveryStatus = Literal["pending", "in_progress", "delivered"]

_PBKDF2_ITERATIONS = 200_000
_SESSION_TTL_DAYS = 7
_READABLE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789"
_SAFE_RUN_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat()


def hash_password(plain: str) -> str:
    """Return a salted PBKDF2-HMAC-SHA256 hash string."""
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        plain.encode("utf-8"),
        salt.encode("ascii"),
        _PBKDF2_ITERATIONS,
    )
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt}${dk.hex()}"


def verify_password(plain: str, stored_hash: str) -> bool:
    """Constant-time verification of a plaintext password against a stored PBKDF2 hash."""
    if not plain or not stored_hash or "$" not in stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        iterations = int(parts[1])
    except ValueError:
        return False
    salt, expected_hex = parts[2], parts[3]
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        plain.encode("utf-8"),
        salt.encode("ascii"),
        iterations,
    )
    return hmac.compare_digest(dk.hex(), expected_hex)


def generate_readable_password(length: int = 12) -> str:
    """Generate a high-entropy readable password formatted in 4-char groups (e.g. Xk7M-9pQr-2vTn)."""
    raw = "".join(secrets.choice(_READABLE_ALPHABET) for _ in range(max(8, length)))
    groups = [raw[i : i + 4] for i in range(0, len(raw), 4)]
    return "-".join(groups)


def generate_unique_user_id(
    email: str,
    company_website: str,
    existing_lower_ids: set[str],
) -> str:
    """Derive a clean, unique login User ID from email or company domain."""
    seed = ""
    cleaned_email = (email or "").strip().lower()
    if "@" in cleaned_email:
        local, dom = cleaned_email.split("@", 1)
        dom_root = dom.split(".")[0] if dom else ""
        if local in {"info", "hello", "contact", "admin", "sales", "support", "team"} and dom_root:
            seed = dom_root
        else:
            seed = local or dom_root
    if not seed and company_website:
        raw_url = company_website.strip().lower()
        host = urlparse(raw_url if "://" in raw_url else f"https://{raw_url}").netloc
        host = host.split(":")[0]
        if host.startswith("www."):
            host = host[4:]
        seed = host.split(".")[0] if host else ""
    slug = re.sub(r"[^a-z0-9._-]+", "", seed).strip("._-") or "user"
    slug = slug[:24]
    if slug not in existing_lower_ids:
        return slug
    suffix = 2
    while f"{slug}{suffix}" in existing_lower_ids:
        suffix += 1
    return f"{slug}{suffix}"


def _hash_session_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _normalize_website(website: str) -> str:
    val = (website or "").strip()
    if not val:
        return ""
    if not val.startswith(("http://", "https://")):
        return f"https://{val}"
    return val


class AuthStore:
    """Thread-safe SQLite repository for users, sessions, runs ownership, and Team Delivery Queue."""

    def __init__(
        self,
        db_path: Path | None = None,
        *,
        require_admin_password: bool = False,
    ) -> None:
        load_local_env()
        self._require_admin_password = require_admin_password
        env_db = (os.environ.get("AUTH_DB_PATH") or "").strip()
        resolved = db_path or (Path(env_db) if env_db else (Path.cwd() / "data" / "portal.db"))
        self.db_path = resolved.resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._init_schema()
        self.ensure_seed_admin()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT UNIQUE NOT NULL,
                user_id_lower TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('admin', 'standard', 'special')),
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
                welcome_email_sent_at TEXT NULL,
                welcome_email_error TEXT NULL,
                created_at TEXT NOT NULL,
                last_login_at TEXT NULL
            );

            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS user_runs (
                run_id TEXT PRIMARY KEY,
                job_id TEXT NULL,
                owner_user_id TEXT NOT NULL,
                input_url TEXT NOT NULL,
                domain TEXT DEFAULT '',
                retailer_name TEXT DEFAULT '',
                category_name TEXT DEFAULT '',
                status TEXT DEFAULT 'queued',
                cost_usd REAL NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS delivery_queue (
                run_id TEXT PRIMARY KEY,
                job_id TEXT NULL,
                owner_user_id TEXT NOT NULL,
                owner_email TEXT DEFAULT '',
                company_website TEXT DEFAULT '',
                input_url TEXT NOT NULL,
                domain TEXT DEFAULT '',
                retailer_name TEXT DEFAULT '',
                stopped_at_stage TEXT DEFAULT '',
                internal_reason TEXT DEFAULT '',
                delivery_status TEXT DEFAULT 'pending' CHECK(delivery_status IN ('pending', 'in_progress', 'delivered')),
                admin_notes TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        existing_cols = {
            r["name"] for r in self._conn.execute("PRAGMA table_info(users)").fetchall()
        }
        if "welcome_email_sent_at" not in existing_cols:
            self._conn.execute("ALTER TABLE users ADD COLUMN welcome_email_sent_at TEXT NULL")
        if "welcome_email_error" not in existing_cols:
            self._conn.execute("ALTER TABLE users ADD COLUMN welcome_email_error TEXT NULL")
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def ensure_seed_admin(self) -> None:
        """Seed or sync the admin user from ADMIN_USERNAME and ADMIN_PASSWORD env vars."""
        load_local_env()
        admin_user = (os.environ.get("ADMIN_USERNAME") or "admin").strip() or "admin"
        admin_pass = (os.environ.get("ADMIN_PASSWORD") or "").strip()
        if not admin_pass:
            if self._require_admin_password:
                raise RuntimeError(
                    "ADMIN_PASSWORD must be set in .env when authentication is enabled."
                )

        now_iso = _utc_now_iso()
        with self._lock:
            row = self._conn.execute(
                "SELECT id, user_id, password_hash FROM users WHERE user_id_lower = ? OR role = 'admin' LIMIT 1",
                (admin_user.lower(),),
            ).fetchone()
            if row is None:
                effective_pw = admin_pass or secrets.token_urlsafe(18)
                pw_hash = hash_password(effective_pw)
                self._conn.execute(
                    """
                    INSERT INTO users (
                        user_id, user_id_lower, password_hash, role, full_name,
                        company_website, email, email_lower, is_active, run_limit,
                        source, created_at
                    ) VALUES (?, ?, ?, 'admin', 'Administrator', '', '', '', 1, NULL, 'env_admin', ?)
                    """,
                    (admin_user, admin_user.lower(), pw_hash, now_iso),
                )
            elif admin_pass:
                pw_hash = hash_password(admin_pass)
                if row["user_id"] != admin_user or not verify_password(admin_pass, row["password_hash"]):
                    self._conn.execute(
                        """
                        UPDATE users
                        SET user_id = ?, user_id_lower = ?, password_hash = ?, role = 'admin',
                            is_active = 1, run_limit = NULL
                        WHERE id = ?
                        """,
                        (admin_user, admin_user.lower(), pw_hash, row["id"]),
                    )
            self._conn.commit()

    def _count_runs_used_locked(self, user_id: str) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS cnt FROM user_runs WHERE owner_user_id = ? AND status != 'cancelled'",
            (user_id,),
        ).fetchone()
        return int(row["cnt"] if row else 0)

    def _row_to_user_dict_locked(self, row: sqlite3.Row) -> dict[str, Any]:
        runs_used = self._count_runs_used_locked(row["user_id"])
        role = row["role"]
        run_limit = row["run_limit"]
        active = bool(row["is_active"])
        if not active:
            can_run = False
        elif role in {"admin", "special"} or run_limit is None:
            can_run = True
        else:
            can_run = runs_used < int(run_limit)

        return {
            "id": row["id"],
            "user_id": row["user_id"],
            "role": role,
            "special_access": role == "special",
            "full_name": row["full_name"] or "",
            "company_website": row["company_website"] or "",
            "email": row["email"] or "",
            "is_active": active,
            "run_limit": run_limit,
            "runs_used": runs_used,
            "can_run": can_run,
            "source": row["source"] or "admin_portal",
            "sheet_row_index": row["sheet_row_index"],
            "sheet_sync_pending": bool(row["sheet_sync_pending"]),
            "welcome_email_sent_at": row["welcome_email_sent_at"],
            "welcome_email_error": row["welcome_email_error"],
            "created_at": row["created_at"],
            "last_login_at": row["last_login_at"],
        }

    def authenticate(self, user_id: str, password: str) -> tuple[dict[str, Any], str] | None:
        cleaned_id = (user_id or "").strip().lower()
        if not cleaned_id or not password:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM users WHERE user_id_lower = ? LIMIT 1",
                (cleaned_id,),
            ).fetchone()
            if row is None or not bool(row["is_active"]):
                return None
            if not verify_password(password, row["password_hash"]):
                return None

            now = _utc_now()
            now_iso = now.isoformat()
            expires_iso = (now + timedelta(days=_SESSION_TTL_DAYS)).isoformat()
            raw_token = secrets.token_urlsafe(32)
            token_hash = _hash_session_token(raw_token)

            self._conn.execute(
                "UPDATE users SET last_login_at = ? WHERE id = ?",
                (now_iso, row["id"]),
            )
            self._conn.execute(
                "INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (token_hash, row["user_id"], now_iso, expires_iso),
            )
            self._conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now_iso,))
            self._conn.commit()
            updated = self._conn.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone()
            return self._row_to_user_dict_locked(updated), raw_token

    def get_user_by_session(self, raw_token: str | None) -> dict[str, Any] | None:
        if not raw_token:
            return None
        token_hash = _hash_session_token(raw_token)
        now_iso = _utc_now_iso()
        with self._lock:
            sess = self._conn.execute(
                "SELECT * FROM sessions WHERE token_hash = ? LIMIT 1",
                (token_hash,),
            ).fetchone()
            if sess is None:
                return None
            if sess["expires_at"] <= now_iso:
                self._conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
                self._conn.commit()
                return None
            user_row = self._conn.execute(
                "SELECT * FROM users WHERE user_id = ? LIMIT 1",
                (sess["user_id"],),
            ).fetchone()
            if user_row is None or not bool(user_row["is_active"]):
                return None
            return self._row_to_user_dict_locked(user_row)

    def logout_session(self, raw_token: str | None) -> None:
        if not raw_token:
            return
        with self._lock:
            self._conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_hash_session_token(raw_token),))
            self._conn.commit()

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        cleaned = (user_id or "").strip().lower()
        if not cleaned:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM users WHERE user_id_lower = ? LIMIT 1",
                (cleaned,),
            ).fetchone()
            return self._row_to_user_dict_locked(row) if row else None

    def find_user_by_email(self, email: str) -> dict[str, Any] | None:
        cleaned = (email or "").strip().lower()
        if not cleaned:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM users WHERE email_lower = ? LIMIT 1",
                (cleaned,),
            ).fetchone()
            return self._row_to_user_dict_locked(row) if row else None

    def create_user(
        self,
        *,
        user_id: str | None = None,
        company_website: str = "",
        email: str = "",
        full_name: str = "",
        password: str | None = None,
        special_access: bool = False,
        source: str = "admin_portal",
        sheet_row_index: int | None = None,
        sheet_sync_pending: bool = True,
    ) -> tuple[dict[str, Any], str]:
        cleaned_email = (email or "").strip()
        cleaned_site = _normalize_website(company_website)
        cleaned_name = (full_name or "").strip()
        if not cleaned_email and not cleaned_site and not (user_id or "").strip():
            raise ValueError("Username, email, or company website is required.")

        raw_pw = (password or "").strip() or generate_readable_password()
        pw_hash = hash_password(raw_pw)
        role: UserRole = "special" if special_access else "standard"
        run_limit: int | None = None if special_access else 1
        now_iso = _utc_now_iso()

        with self._lock:
            existing_rows = self._conn.execute("SELECT user_id_lower FROM users").fetchall()
            existing_lower = {r["user_id_lower"] for r in existing_rows}

            if (user_id or "").strip():
                chosen_id = re.sub(r"\s+", "", user_id.strip())
                if len(chosen_id) < 2:
                    raise ValueError("Username must be at least 2 characters.")
                if chosen_id.lower() in existing_lower:
                    raise ValueError(f"User ID '{chosen_id}' already exists.")
            else:
                chosen_id = generate_unique_user_id(cleaned_email, cleaned_site, existing_lower)

            if cleaned_email:
                dup_email = self._conn.execute(
                    "SELECT user_id FROM users WHERE email_lower = ? LIMIT 1",
                    (cleaned_email.lower(),),
                ).fetchone()
                if dup_email is not None:
                    raise ValueError(
                        f"A user with email '{cleaned_email}' already exists ({dup_email['user_id']})."
                    )

            pending_flag = 1 if sheet_sync_pending else 0
            pending_pw = raw_pw if sheet_sync_pending else None
            self._conn.execute(
                """
                INSERT INTO users (
                    user_id, user_id_lower, password_hash, role, full_name,
                    company_website, email, email_lower, is_active, run_limit,
                    source, sheet_row_index, sheet_sync_pending, pending_sheet_password, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chosen_id,
                    chosen_id.lower(),
                    pw_hash,
                    role,
                    cleaned_name,
                    cleaned_site,
                    cleaned_email,
                    cleaned_email.lower(),
                    run_limit,
                    source,
                    sheet_row_index,
                    pending_flag,
                    pending_pw,
                    now_iso,
                ),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM users WHERE user_id_lower = ? LIMIT 1",
                (chosen_id.lower(),),
            ).fetchone()
            return self._row_to_user_dict_locked(row), raw_pw

    def update_user(
        self,
        user_id: str,
        *,
        special_access: bool | None = None,
        is_active: bool | None = None,
        company_website: str | None = None,
        email: str | None = None,
        full_name: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM users WHERE user_id_lower = ? LIMIT 1",
                ((user_id or "").strip().lower(),),
            ).fetchone()
            if row is None:
                raise KeyError(f"User not found: {user_id}")
            if row["role"] == "admin":
                raise ValueError("Admin account role cannot be modified here.")

            new_role = row["role"]
            new_limit = row["run_limit"]
            if special_access is True:
                new_role = "special"
                new_limit = None
            elif special_access is False:
                new_role = "standard"
                used = self._count_runs_used_locked(row["user_id"])
                new_limit = max(1, int(row["run_limit"] or 1)) if used == 0 else max(1, used)

            new_active = row["is_active"] if is_active is None else (1 if is_active else 0)
            new_site = row["company_website"] if company_website is None else _normalize_website(company_website)
            new_email = row["email"] if email is None else email.strip()
            new_name = row["full_name"] if full_name is None else full_name.strip()

            self._conn.execute(
                """
                UPDATE users
                SET role = ?, run_limit = ?, is_active = ?, company_website = ?,
                    email = ?, email_lower = ?, full_name = ?, sheet_sync_pending = 1
                WHERE id = ?
                """,
                (
                    new_role,
                    new_limit,
                    new_active,
                    new_site,
                    new_email,
                    new_email.lower(),
                    new_name,
                    row["id"],
                ),
            )
            if new_active == 0:
                self._conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["user_id"],))
            self._conn.commit()
            updated = self._conn.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone()
            return self._row_to_user_dict_locked(updated)

    def grant_extra_run(self, user_id: str, extra: int = 1) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM users WHERE user_id_lower = ? LIMIT 1",
                ((user_id or "").strip().lower(),),
            ).fetchone()
            if row is None:
                raise KeyError(f"User not found: {user_id}")
            if row["role"] == "standard":
                used = self._count_runs_used_locked(row["user_id"])
                base = max(int(row["run_limit"] or 1), used)
                self._conn.execute(
                    "UPDATE users SET run_limit = ? WHERE id = ?",
                    (base + max(1, extra), row["id"]),
                )
                self._conn.commit()
            updated = self._conn.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone()
            return self._row_to_user_dict_locked(updated)

    def reset_password(self, user_id: str, new_password: str | None = None) -> tuple[dict[str, Any], str]:
        plain = (new_password or "").strip() or generate_readable_password()
        pw_hash = hash_password(plain)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM users WHERE user_id_lower = ? LIMIT 1",
                ((user_id or "").strip().lower(),),
            ).fetchone()
            if row is None:
                raise KeyError(f"User not found: {user_id}")
            if row["role"] == "admin":
                raise ValueError("Admin password is managed via .env ADMIN_PASSWORD.")
            self._conn.execute(
                """
                UPDATE users
                SET password_hash = ?, sheet_sync_pending = 1, pending_sheet_password = ?
                WHERE id = ?
                """,
                (pw_hash, plain, row["id"]),
            )
            self._conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["user_id"],))
            self._conn.commit()
            updated = self._conn.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone()
            return self._row_to_user_dict_locked(updated), plain

    def get_pending_sheet_users(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM users WHERE role != 'admin' AND sheet_sync_pending = 1 ORDER BY id ASC"
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = self._row_to_user_dict_locked(r)
                d["pending_sheet_password"] = r["pending_sheet_password"]
                out.append(d)
            return out

    def mark_sheet_synced(self, user_id: str, sheet_row_index: int | None) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE users
                SET sheet_sync_pending = 0,
                    pending_sheet_password = NULL,
                    sheet_row_index = COALESCE(?, sheet_row_index)
                WHERE user_id_lower = ?
                """,
                (sheet_row_index, (user_id or "").strip().lower()),
            )
            self._conn.commit()

    def record_email_delivery(
        self,
        user_id: str,
        *,
        sent: bool,
        error: str | None = None,
    ) -> None:
        cleaned_err = (error or "").strip()[:500] if not sent else None
        now_iso = _utc_now_iso() if sent else None
        with self._lock:
            self._conn.execute(
                """
                UPDATE users
                SET welcome_email_sent_at = CASE WHEN ? IS NOT NULL THEN ? ELSE welcome_email_sent_at END,
                    welcome_email_error = ?
                WHERE user_id_lower = ?
                """,
                (now_iso, now_iso, cleaned_err, (user_id or "").strip().lower()),
            )
            self._conn.commit()

    def reserve_run_slot(
        self,
        *,
        owner_user_id: str,
        run_id: str,
        job_id: str,
        input_url: str,
        domain: str,
        retailer_name: str,
    ) -> tuple[bool, str | None]:
        """Atomically enforce quota (Standard = 1 run total including assisted handoffs) and record run."""
        now_iso = _utc_now_iso()
        with self._lock:
            user_row = self._conn.execute(
                "SELECT * FROM users WHERE user_id_lower = ? LIMIT 1",
                (owner_user_id.strip().lower(),),
            ).fetchone()
            if user_row is None or not bool(user_row["is_active"]):
                return False, "Account is inactive or unavailable."

            if user_row["role"] == "standard" and user_row["run_limit"] is not None:
                used = self._count_runs_used_locked(user_row["user_id"])
                if used >= int(user_row["run_limit"]):
                    return (
                        False,
                        "You have reached your 1-analysis limit. Please contact our admin team for additional access.",
                    )

            self._conn.execute(
                """
                INSERT INTO user_runs (
                    run_id, job_id, owner_user_id, input_url, domain,
                    retailer_name, category_name, status, cost_usd, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, '', 'queued', NULL, ?, ?)
                """,
                (run_id, job_id, user_row["user_id"], input_url, domain, retailer_name, now_iso, now_iso),
            )
            self._conn.commit()
            return True, None

    def update_run_record(
        self,
        run_id: str,
        *,
        status: str | None = None,
        retailer_name: str | None = None,
        domain: str | None = None,
        category_name: str | None = None,
        cost_usd: float | None = None,
    ) -> None:
        updates: list[str] = ["updated_at = ?"]
        params: list[Any] = [_utc_now_iso()]
        if status is not None:
            updates.append("status = ?")
            params.append(status)
        if retailer_name is not None:
            updates.append("retailer_name = ?")
            params.append(retailer_name)
        if domain is not None:
            updates.append("domain = ?")
            params.append(domain)
        if category_name is not None:
            updates.append("category_name = ?")
            params.append(category_name)
        if cost_usd is not None:
            updates.append("cost_usd = ?")
            params.append(float(cost_usd))
        params.append(run_id)
        with self._lock:
            self._conn.execute(
                f"UPDATE user_runs SET {', '.join(updates)} WHERE run_id = ?",
                params,
            )
            self._conn.commit()

    def get_run_record(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM user_runs WHERE run_id = ? LIMIT 1",
                (run_id,),
            ).fetchone()
            return dict(row) if row is not None else None

    def record_delivery_queue_item(
        self,
        *,
        run_id: str,
        job_id: str,
        owner_user_id: str | None,
        input_url: str,
        domain: str,
        retailer_name: str,
        stopped_at_stage: str,
        internal_reason: str,
    ) -> None:
        now_iso = _utc_now_iso()
        with self._lock:
            owner_id = owner_user_id or "anonymous"
            owner_email = ""
            company_website = ""
            if owner_user_id:
                urow = self._conn.execute(
                    "SELECT email, company_website FROM users WHERE user_id_lower = ? LIMIT 1",
                    (owner_user_id.strip().lower(),),
                ).fetchone()
                if urow is not None:
                    owner_email = urow["email"] or ""
                    company_website = urow["company_website"] or ""
            self._conn.execute(
                """
                INSERT INTO delivery_queue (
                    run_id, job_id, owner_user_id, owner_email, company_website,
                    input_url, domain, retailer_name, stopped_at_stage, internal_reason,
                    delivery_status, admin_notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', '', ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    stopped_at_stage = excluded.stopped_at_stage,
                    internal_reason = excluded.internal_reason,
                    updated_at = excluded.updated_at
                """,
                (
                    run_id,
                    job_id,
                    owner_id,
                    owner_email,
                    company_website,
                    input_url,
                    domain,
                    retailer_name,
                    stopped_at_stage,
                    internal_reason,
                    now_iso,
                    now_iso,
                ),
            )
            self._conn.commit()

    def update_delivery_status(
        self,
        run_id: str,
        delivery_status: DeliveryStatus,
        admin_notes: str | None = None,
    ) -> dict[str, Any]:
        if delivery_status not in {"pending", "in_progress", "delivered"}:
            raise ValueError("Invalid delivery_status.")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM delivery_queue WHERE run_id = ? LIMIT 1",
                (run_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Delivery queue item not found: {run_id}")
            notes = row["admin_notes"] if admin_notes is None else admin_notes
            self._conn.execute(
                "UPDATE delivery_queue SET delivery_status = ?, admin_notes = ?, updated_at = ? WHERE run_id = ?",
                (delivery_status, notes, _utc_now_iso(), run_id),
            )
            self._conn.commit()
            updated = self._conn.execute(
                "SELECT * FROM delivery_queue WHERE run_id = ? LIMIT 1",
                (run_id,),
            ).fetchone()
            return dict(updated)

    def get_owned_run_ids(self, user_id: str) -> set[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT run_id FROM user_runs WHERE owner_user_id = ?",
                (user_id,),
            ).fetchall()
            return {r["run_id"] for r in rows}

    def is_run_owner(self, run_id: str, user_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM user_runs WHERE run_id = ? AND owner_user_id = ? LIMIT 1",
                (run_id, user_id),
            ).fetchone()
            return row is not None

    def delete_run(self, run_id: str, runs_root: Path) -> dict[str, Any]:
        """Permanently delete a run from SQLite, disk directory, and manual_followup_requests.jsonl."""
        cleaned = (run_id or "").strip()
        if not cleaned or not _SAFE_RUN_ID_RE.match(cleaned) or cleaned in {".", ".."}:
            raise ValueError("Invalid run_id.")

        root_resolved = runs_root.resolve()
        target_dir = (runs_root / cleaned).resolve()
        if target_dir.parent != root_resolved:
            raise ValueError("Invalid run_id path.")

        jsonl_path = runs_root / "manual_followup_requests.jsonl"

        with self._lock:
            ur_exists = (
                self._conn.execute(
                    "SELECT 1 FROM user_runs WHERE run_id = ? LIMIT 1", (cleaned,)
                ).fetchone()
                is not None
            )
            dq_exists = (
                self._conn.execute(
                    "SELECT 1 FROM delivery_queue WHERE run_id = ? LIMIT 1", (cleaned,)
                ).fetchone()
                is not None
            )

        dir_exists = target_dir.exists() and target_dir.is_dir()
        jsonl_has = False
        if jsonl_path.exists():
            try:
                for line in jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines():
                    if not line.strip():
                        continue
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(entry, dict) and str(entry.get("run_id") or "") == cleaned:
                        jsonl_has = True
                        break
            except OSError:
                pass

        if not (ur_exists or dq_exists or dir_exists or jsonl_has):
            raise KeyError(f"Run not found: {cleaned}")

        with self._lock:
            c1 = self._conn.execute("DELETE FROM user_runs WHERE run_id = ?", (cleaned,)).rowcount
            c2 = self._conn.execute("DELETE FROM delivery_queue WHERE run_id = ?", (cleaned,)).rowcount
            self._conn.commit()
        deleted_from_db = (c1 + c2) > 0

        deleted_from_disk = False
        if dir_exists:
            last_exc: Exception | None = None
            for attempt in range(2):
                try:
                    shutil.rmtree(target_dir)
                    deleted_from_disk = True
                    last_exc = None
                    break
                except Exception as exc:
                    last_exc = exc
                    if attempt == 0:
                        time.sleep(0.1)
            if last_exc is not None:
                shutil.rmtree(target_dir, ignore_errors=True)
                deleted_from_disk = not target_dir.exists()

        if jsonl_path.exists():
            kept_lines: list[str] = []
            for line in jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    kept_lines.append(line)
                    continue
                if isinstance(entry, dict) and str(entry.get("run_id") or "") == cleaned:
                    continue
                kept_lines.append(line)
            new_content = ("\n".join(kept_lines) + "\n") if kept_lines else ""
            tmp_path = jsonl_path.with_suffix(".jsonl.tmp")
            tmp_path.write_text(new_content, encoding="utf-8")
            tmp_path.replace(jsonl_path)

        return {
            "ok": True,
            "run_id": cleaned,
            "deleted_from_db": deleted_from_db,
            "deleted_from_disk": deleted_from_disk,
        }

    def delete_user(
        self,
        user_id: str,
        *,
        delete_runs: bool = False,
        runs_root: Path | None = None,
    ) -> dict[str, Any]:
        """Permanently delete a non-admin user, revoke sessions, and optionally delete owned runs."""
        uid_lower = (user_id or "").strip().lower()
        if not uid_lower:
            raise ValueError("Invalid user_id.")

        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM users WHERE user_id_lower = ? LIMIT 1",
                (uid_lower,),
            ).fetchone()
            if row is None:
                raise KeyError(f"User not found: {user_id}")
            if row["role"] == "admin" or uid_lower == "admin":
                raise ValueError("Cannot delete the admin account.")

            canonical_uid = str(row["user_id"])
            email = str(row["email"] or "")
            sheet_row_index = row["sheet_row_index"]
            owned_rows = self._conn.execute(
                "SELECT run_id FROM user_runs WHERE owner_user_id = ?",
                (canonical_uid,),
            ).fetchall()
            owned_run_ids = [str(r["run_id"]) for r in owned_rows]

            self._conn.execute("DELETE FROM sessions WHERE user_id = ?", (canonical_uid,))
            if not delete_runs:
                archived_owner = f"deleted:{canonical_uid}"
                self._conn.execute(
                    "UPDATE user_runs SET owner_user_id = ? WHERE owner_user_id = ?",
                    (archived_owner, canonical_uid),
                )
                self._conn.execute(
                    "UPDATE delivery_queue SET owner_user_id = ? WHERE owner_user_id = ?",
                    (archived_owner, canonical_uid),
                )
            self._conn.execute("DELETE FROM users WHERE user_id_lower = ?", (uid_lower,))
            self._conn.commit()

        deleted_runs_count = 0
        if delete_runs and runs_root is not None:
            for rid in owned_run_ids:
                try:
                    self.delete_run(rid, runs_root)
                    deleted_runs_count += 1
                except KeyError:
                    pass

        return {
            "ok": True,
            "user_id": canonical_uid,
            "email": email,
            "sheet_row_index": sheet_row_index,
            "owned_run_ids": owned_run_ids,
            "deleted_runs_count": deleted_runs_count,
        }

    def list_users(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM users WHERE role != 'admin' ORDER BY created_at DESC, id DESC"
            ).fetchall()
            return [self._row_to_user_dict_locked(r) for r in rows]

    def list_all_runs(self, runs_root: Path) -> list[dict[str, Any]]:
        """Return every run across DB + historical disk runs with owner, status, and cost."""
        with self._lock:
            db_runs = {
                r["run_id"]: dict(r)
                for r in self._conn.execute("SELECT * FROM user_runs ORDER BY created_at DESC").fetchall()
            }
            user_meta = {
                u["user_id"]: {
                    "email": u["email"] or "",
                    "company_website": u["company_website"] or "",
                    "role": u["role"],
                }
                for u in self._conn.execute("SELECT user_id, email, company_website, role FROM users").fetchall()
            }
            delivery_ids = {
                r["run_id"]: r["delivery_status"]
                for r in self._conn.execute("SELECT run_id, delivery_status FROM delivery_queue").fetchall()
            }

        items_by_id: dict[str, dict[str, Any]] = {}
        disk_dirs: list[Path] = []
        if runs_root.exists():
            disk_dirs = [d for d in runs_root.iterdir() if d.is_dir()]

        for d in disk_dirs:
            ctx = RunContext(run_id=d.name, runs_root=runs_root)
            rec = db_runs.get(d.name, {})
            owner_id = rec.get("owner_user_id") or "legacy_admin"
            owner_info = user_meta.get(owner_id, {"email": "", "company_website": "", "role": "admin"})

            retailer_name = rec.get("retailer_name") or ""
            domain = rec.get("domain") or ""
            category_name = rec.get("category_name") or ""
            input_url = rec.get("input_url") or ""
            cost_usd = rec.get("cost_usd")
            has_dashboard = ctx.dashboard_data_path.exists()

            if has_dashboard and (not retailer_name or not category_name):
                try:
                    dd = json.loads(ctx.dashboard_data_path.read_text(encoding="utf-8"))
                    meta = dd.get("meta") or {}
                    retailer_name = retailer_name or str(meta.get("retailer_name") or d.name)
                    domain = domain or str(meta.get("domain") or "")
                    category_name = category_name or str(meta.get("category_name") or "")
                    input_url = input_url or str(meta.get("input_url") or "")
                except Exception:
                    pass
            elif not input_url and ctx.run_summary_path.exists():
                try:
                    rs = json.loads(ctx.run_summary_path.read_text(encoding="utf-8"))
                    input_url = str(rs.get("input_url") or "")
                except Exception:
                    pass

            if cost_usd is None and ctx.cost_report_json_path.exists():
                try:
                    cr = json.loads(ctx.cost_report_json_path.read_text(encoding="utf-8"))
                    cost_usd = float((cr.get("totals") or {}).get("total_cost_usd") or 0.0)
                except Exception:
                    cost_usd = None

            status = rec.get("status")
            if not status:
                if has_dashboard:
                    status = "completed"
                elif ctx.followup_request_path.exists() or d.name in delivery_ids:
                    status = "assisted_followup"
                else:
                    status = "incomplete"

            updated_at = rec.get("updated_at") or datetime.fromtimestamp(
                d.stat().st_mtime, tz=timezone.utc
            ).isoformat()
            created_at = rec.get("created_at") or updated_at

            items_by_id[d.name] = {
                "run_id": d.name,
                "owner_user_id": owner_id,
                "owner_email": owner_info["email"],
                "owner_role": owner_info["role"],
                "input_url": input_url,
                "domain": domain,
                "retailer_name": retailer_name or d.name,
                "category_name": category_name,
                "status": status,
                "delivery_status": delivery_ids.get(d.name),
                "has_dashboard": has_dashboard,
                "has_html": ctx.dashboard_html_path.exists(),
                "cost_usd": round(float(cost_usd), 6) if cost_usd is not None else None,
                "created_at": created_at,
                "updated_at": updated_at,
            }

        # Include in-flight DB runs before run_dir is created on disk
        for run_id, rec in db_runs.items():
            if run_id in items_by_id:
                continue
            owner_id = rec["owner_user_id"]
            owner_info = user_meta.get(owner_id, {"email": "", "company_website": "", "role": "standard"})
            items_by_id[run_id] = {
                "run_id": run_id,
                "owner_user_id": owner_id,
                "owner_email": owner_info["email"],
                "owner_role": owner_info["role"],
                "input_url": rec["input_url"],
                "domain": rec["domain"],
                "retailer_name": rec["retailer_name"] or run_id,
                "category_name": rec["category_name"] or "",
                "status": rec["status"],
                "delivery_status": delivery_ids.get(run_id),
                "has_dashboard": False,
                "has_html": False,
                "cost_usd": rec["cost_usd"],
                "created_at": rec["created_at"],
                "updated_at": rec["updated_at"],
            }

        runs_list = list(items_by_id.values())
        runs_list.sort(key=lambda r: r.get("updated_at") or "", reverse=True)
        return runs_list

    def list_delivery_queue(self, runs_root: Path) -> list[dict[str, Any]]:
        """Return Team Delivery Queue items, importing legacy manual_followup_requests.jsonl if present."""
        jsonl_path = runs_root / "manual_followup_requests.jsonl"
        if jsonl_path.exists():
            for line in jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(entry, dict) or not entry.get("run_id"):
                    continue
                rid = str(entry["run_id"])
                with self._lock:
                    exists = self._conn.execute(
                        "SELECT 1 FROM delivery_queue WHERE run_id = ? LIMIT 1", (rid,)
                    ).fetchone()
                    if exists is None:
                        ur = self._conn.execute(
                            "SELECT owner_user_id FROM user_runs WHERE run_id = ? LIMIT 1", (rid,)
                        ).fetchone()
                        owner_id = ur["owner_user_id"] if ur else "legacy_user"
                        ts = str(entry.get("timestamp") or _utc_now_iso())
                        self._conn.execute(
                            """
                            INSERT INTO delivery_queue (
                                run_id, job_id, owner_user_id, owner_email, company_website,
                                input_url, domain, retailer_name, stopped_at_stage, internal_reason,
                                delivery_status, admin_notes, created_at, updated_at
                            ) VALUES (?, ?, ?, '', '', ?, ?, ?, ?, ?, 'pending', '', ?, ?)
                            """,
                            (
                                rid,
                                str(entry.get("job_id") or ""),
                                owner_id,
                                str(entry.get("input_url") or ""),
                                str(entry.get("domain") or ""),
                                str(entry.get("retailer_name") or ""),
                                str(entry.get("stopped_at_stage") or ""),
                                str(entry.get("internal_reason") or ""),
                                ts,
                                ts,
                            ),
                        )
                        self._conn.commit()

        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM delivery_queue ORDER BY updated_at DESC, created_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_admin_overview(self, runs_root: Path) -> dict[str, Any]:
        users = self.list_users()
        runs = self.list_all_runs(runs_root)
        queue = self.list_delivery_queue(runs_root)

        total_cost = round(sum(float(r["cost_usd"] or 0.0) for r in runs), 4)
        pending_deliveries = sum(1 for q in queue if q.get("delivery_status") != "delivered")
        return {
            "total_users": len(users),
            "standard_users": sum(1 for u in users if u["role"] == "standard"),
            "special_users": sum(1 for u in users if u["role"] == "special"),
            "total_runs": len(runs),
            "completed_runs": sum(1 for r in runs if r["status"] == "completed"),
            "active_runs": sum(1 for r in runs if r["status"] in {"queued", "running"}),
            "total_cost_usd": total_cost,
            "pending_delivery_count": pending_deliveries,
            "total_delivery_count": len(queue),
        }
