"""Fast login-credential email delivery via SMTP or optional Google Apps Script bridge."""

from __future__ import annotations

import html
import os
import smtplib
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any

from pydantic import BaseModel

from darkdata_scraper.config import load_local_env


def _parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


class EmailConfig(BaseModel):
    """Runtime settings for automated login email delivery."""

    provider: str = "disabled"  # "smtp" | "apps_script" | "disabled"
    portal_public_url: str = ""
    from_name: str = "Dark Data Solution"
    reply_to: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_use_ssl: bool = False
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from_email: str = ""
    timeout_seconds: int = 10

    @classmethod
    def from_env(cls) -> "EmailConfig":
        load_local_env()
        smtp_host = (os.environ.get("SMTP_HOST") or "").strip()
        smtp_user = (os.environ.get("SMTP_USER") or "").strip()
        smtp_password = (os.environ.get("SMTP_PASSWORD") or "").strip()
        smtp_from_email = (os.environ.get("SMTP_FROM_EMAIL") or smtp_user).strip()

        raw_provider = (os.environ.get("EMAIL_PROVIDER") or "").strip().lower()
        if raw_provider in {"smtp", "apps_script", "disabled"}:
            provider = raw_provider
        elif smtp_host and smtp_user and smtp_password:
            provider = "smtp"
        else:
            provider = "disabled"

        raw_port = (os.environ.get("SMTP_PORT") or "").strip()
        use_ssl_env = os.environ.get("SMTP_USE_SSL")
        if raw_port:
            try:
                smtp_port = max(1, int(raw_port))
            except ValueError:
                smtp_port = 587
            smtp_use_ssl = _parse_bool(use_ssl_env, default=(smtp_port == 465))
        else:
            smtp_use_ssl = _parse_bool(use_ssl_env, default=False)
            smtp_port = 465 if smtp_use_ssl else 587

        try:
            timeout_seconds = max(3, int(os.environ.get("SMTP_TIMEOUT_SECONDS") or "10"))
        except ValueError:
            timeout_seconds = 10

        reply_to = (
            os.environ.get("EMAIL_REPLY_TO") or os.environ.get("SUPPORT_CONTACT_EMAIL") or ""
        ).strip()

        return cls(
            provider=provider,
            portal_public_url=(os.environ.get("PORTAL_PUBLIC_URL") or "").strip().rstrip("/"),
            from_name=(os.environ.get("EMAIL_FROM_NAME") or "Dark Data Solution").strip()
            or "Dark Data Solution",
            reply_to=reply_to,
            smtp_host=smtp_host,
            smtp_port=smtp_port,
            smtp_use_ssl=smtp_use_ssl,
            smtp_user=smtp_user,
            smtp_password=smtp_password,
            smtp_from_email=smtp_from_email,
            timeout_seconds=timeout_seconds,
        )

    @property
    def smtp_ready(self) -> bool:
        return bool(self.smtp_host and self.smtp_user and self.smtp_password and self.smtp_from_email)


def render_login_credentials_email(
    user_id: str,
    password: str,
    portal_url: str = "",
    full_name: str = "",
) -> tuple[str, str, str]:
    """Return compact (subject, text_body, html_body) for welcome/login credential emails."""
    clean_name = (full_name or "").strip()
    greeting = f"Hi {clean_name}," if clean_name else "Hi there,"
    clean_url = (portal_url or "").strip()

    subject = "Your Dark Data Solution login details"

    lines = [
        greeting,
        "",
        "Your Dark Data Solution account is ready. Use the details below to sign in:",
        "",
    ]
    if clean_url:
        lines.append(f"Portal: {clean_url}")
    lines.extend(
        [
            f"User ID: {user_id}",
            f"Password: {password}",
            "",
            "— Dark Data Solution Team",
        ]
    )
    text_body = "\n".join(lines)

    esc_greeting = html.escape(greeting)
    esc_uid = html.escape(user_id)
    esc_pw = html.escape(password)
    esc_url = html.escape(clean_url, quote=True)

    cta_block = (
        f'<p style="margin:18px 0 6px"><a href="{esc_url}" '
        'style="display:inline-block;background:#ff7a00;color:#ffffff;'
        'text-decoration:none;font-weight:700;font-size:14px;'
        'padding:10px 20px;border-radius:8px;">Open Dark Data Solution &rarr;</a></p>'
        f'<p style="margin:0;font-size:12px;color:#64748b;">{esc_url}</p>'
        if clean_url
        else ""
    )

    html_body = (
        '<!doctype html><html><body style="margin:0;padding:24px;background:#f8f8f8;'
        'font-family:Inter,Segoe UI,Arial,sans-serif;color:#111827;">'
        '<div style="max-width:480px;margin:0 auto;background:#ffffff;border:1px solid #e5e5e5;'
        'border-top:4px solid #ff7a00;border-radius:12px;padding:24px;">'
        f'<p style="margin:0 0 12px;font-size:15px;">{esc_greeting}</p>'
        '<p style="margin:0 0 16px;font-size:14px;line-height:1.5;color:#4a5b6d;">'
        "Your Dark Data Solution account is ready. Use the details below to sign in:</p>"
        '<div style="background:#fffaf5;border:1px solid #fed7aa;border-radius:8px;padding:14px 16px;">'
        f'<div style="margin-bottom:8px;font-size:13px;"><span style="color:#6b7280;font-weight:600;">User ID:</span> '
        f'<strong style="font-family:Consolas,monospace;color:#111827;">{esc_uid}</strong></div>'
        f'<div style="font-size:13px;"><span style="color:#6b7280;font-weight:600;">Password:</span> '
        f'<strong style="font-family:Consolas,monospace;color:#111827;">{esc_pw}</strong></div>'
        "</div>"
        f"{cta_block}"
        '<p style="margin:20px 0 0;font-size:12.5px;color:#6b7280;">&mdash; Dark Data Solution Team</p>'
        "</div></body></html>"
    )
    return subject, text_body, html_body


class EmailService:
    """Fast email dispatcher supporting direct SMTP and optional Apps Script fallback."""

    def __init__(
        self,
        config: EmailConfig | None = None,
        sheets_client: Any = None,
    ) -> None:
        self.config = config or EmailConfig.from_env()
        self.sheets_client = sheets_client

    @property
    def configured(self) -> bool:
        if self.config.provider == "smtp":
            return self.config.smtp_ready
        if self.config.provider == "apps_script":
            return bool(self.sheets_client and getattr(self.sheets_client.config, "configured", False))
        return False

    def get_status(self) -> dict[str, Any]:
        return {
            "configured": self.configured,
            "provider": self.config.provider,
            "from_email": self.config.smtp_from_email if self.config.provider == "smtp" else "",
        }

    def _send_via_smtp(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        html_body: str,
    ) -> None:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = formataddr((self.config.from_name, self.config.smtp_from_email))
        msg["To"] = to_email
        if self.config.reply_to:
            msg["Reply-To"] = self.config.reply_to
        msg.set_content(text_body)
        msg.add_alternative(html_body, subtype="html")

        if self.config.smtp_use_ssl:
            with smtplib.SMTP_SSL(
                self.config.smtp_host,
                self.config.smtp_port,
                timeout=self.config.timeout_seconds,
            ) as smtp:
                smtp.login(self.config.smtp_user, self.config.smtp_password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(
                self.config.smtp_host,
                self.config.smtp_port,
                timeout=self.config.timeout_seconds,
            ) as smtp:
                smtp.ehlo()
                smtp.starttls()
                smtp.ehlo()
                smtp.login(self.config.smtp_user, self.config.smtp_password)
                smtp.send_message(msg)

    def send_raw_email(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        html_body: str,
    ) -> tuple[bool, str | None]:
        recipient = (to_email or "").strip()
        if not recipient:
            return False, "Recipient email address is missing."
        if not self.configured:
            return False, "Automated email is not configured (.env SMTP settings missing)."

        try:
            if self.config.provider == "smtp":
                self._send_via_smtp(
                    to_email=recipient,
                    subject=subject,
                    text_body=text_body,
                    html_body=html_body,
                )
            elif self.config.provider == "apps_script":
                self.sheets_client.send_email(
                    to_email=recipient,
                    subject=subject,
                    text_body=text_body,
                    html_body=html_body,
                    from_name=self.config.from_name,
                    reply_to=self.config.reply_to,
                )
            else:
                return False, f"Unsupported EMAIL_PROVIDER: {self.config.provider}"
            return True, None
        except Exception as exc:
            return False, str(exc)

    def send_login_credentials(
        self,
        *,
        to_email: str,
        user_id: str,
        password: str,
        portal_url: str = "",
        full_name: str = "",
    ) -> tuple[bool, str | None]:
        resolved_url = (portal_url or self.config.portal_public_url).strip()
        subject, text_body, html_body = render_login_credentials_email(
            user_id=user_id,
            password=password,
            portal_url=resolved_url,
            full_name=full_name,
        )
        return self.send_raw_email(
            to_email=to_email,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
        )

    def send_test_email(
        self,
        *,
        to_email: str,
        portal_url: str = "",
    ) -> tuple[bool, str | None]:
        resolved_url = (portal_url or self.config.portal_public_url).strip()
        subject = "Dark Data Solution — Email Setup Verified"
        text_body = (
            "Hi there,\n\n"
            "Your Dark Data Solution server email configuration is working.\n"
            + (f"Portal: {resolved_url}\n" if resolved_url else "")
            + "\n— Dark Data Solution Team"
        )
        esc_url = html.escape(resolved_url, quote=True)
        html_body = (
            '<!doctype html><html><body style="margin:0;padding:24px;background:#f8f8f8;'
            'font-family:Inter,Segoe UI,Arial,sans-serif;color:#111827;">'
            '<div style="max-width:480px;margin:0 auto;background:#ffffff;border:1px solid #e5e5e5;'
            'border-top:4px solid #ff7a00;border-radius:12px;padding:24px;">'
            '<p style="margin:0 0 10px;font-size:15px;">Hi there,</p>'
            '<p style="margin:0 0 12px;font-size:14px;color:#4a5b6d;">'
            "Your Dark Data Solution server email configuration is working cleanly.</p>"
            + (
                f'<p style="margin:0 0 12px;font-size:12.5px;color:#64748b;">Portal: {esc_url}</p>'
                if resolved_url
                else ""
            )
            + '<p style="margin:14px 0 0;font-size:12.5px;color:#6b7280;">&mdash; Dark Data Solution Team</p>'
            "</div></body></html>"
        )
        return self.send_raw_email(
            to_email=to_email,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
        )
