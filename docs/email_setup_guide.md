# Dark Data Solution — Automated Login Email Setup Guide

When users **sign up on the Login page** or when an **Admin creates an account**, the server automatically sends a short email containing the user's **User ID**, **Password**, and the **Portal URL**.

No extra Python dependencies or personal workstation login are required — just add the sender mailbox credentials to your server's `.env` file and restart the server.

---

## Option A — Company / Corporate Mail ID via SMTP *(Recommended for Production)*

Use a dedicated company address (e.g. `darkdata@yourcompany.com` or `noreply@yourcompany.com`) on Microsoft 365, Google Workspace, or Zoho Mail.

1. Ensure **Authenticated SMTP (SMTP AUTH)** is enabled on that mailbox (in Microsoft 365 Admin Center → Users → Mail → *Manage email apps* → check **Authenticated SMTP**, or create an **App Password** if MFA is required).
2. Add these variables to your server's `.env` file (never commit `.env` to git):

```env
EMAIL_PROVIDER=smtp
PORTAL_PUBLIC_URL=https://your-live-portal-url
EMAIL_FROM_NAME=Dark Data Solution
EMAIL_REPLY_TO=support@yourcompany.com

# Microsoft 365 example:
SMTP_HOST=smtp.office365.com
SMTP_PORT=587
SMTP_USE_SSL=false
SMTP_USER=darkdata@yourcompany.com
SMTP_PASSWORD=your-mailbox-or-app-password
SMTP_FROM_EMAIL=darkdata@yourcompany.com
```

*(For Google Workspace SMTP, use `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=465`, `SMTP_USE_SSL=true`.)*

---

## Option B — Dedicated Gmail Account + App Password *(Fastest — Free, 500 emails/day)*

Keep your personal Gmail completely untouched by creating a dedicated sender Gmail (for example `darkdatasolution.alerts@gmail.com`):

1. Sign in to that dedicated Gmail account → open **Google Account** → **Security**.
2. Turn ON **2-Step Verification**.
3. Open **App passwords** (search *"App passwords"* in the Google Account search bar), create one named `Dark Data Server`, and copy the **16-character password**.
4. Add these lines to your server `.env`:

```env
EMAIL_PROVIDER=smtp
PORTAL_PUBLIC_URL=https://your-live-portal-url
EMAIL_FROM_NAME=Dark Data Solution
SMTP_HOST=smtp.gmail.com
SMTP_PORT=465
SMTP_USE_SSL=true
SMTP_USER=darkdatasolution.alerts@gmail.com
SMTP_PASSWORD=xxxx xxxx xxxx xxxx
SMTP_FROM_EMAIL=darkdatasolution.alerts@gmail.com
```

---

## Option C — Apps Script Fallback *(No SMTP Ports Needed)*

If your server firewall blocks outbound SMTP ports (`465` / `587`), you can route emails over HTTPS (`443`) using your existing Google Apps Script Web App (`docs/google_sheets_bridge.gs`):

1. Update `Code.gs` with the latest `docs/google_sheets_bridge.gs` (which includes `action === 'send_email'`) and redeploy **Manage deployments → Edit → New version**.
2. Approve the Gmail send permission when prompted by Apps Script.
3. Set `EMAIL_PROVIDER=apps_script` and `PORTAL_PUBLIC_URL=https://your-live-portal-url` in `.env`.

*(Note: Personal Gmail Apps Script allows 100 recipients/day; Google Workspace allows 1,500/day.)*

---

## Server Firewall & Verification Checklist

1. **Outbound ports:** Make sure your server security group / firewall permits **outbound TCP `465`** (SSL) or **TCP `587`** (STARTTLS). (Cloud VMs block port `25`; `465`/`587` are normally open.)
2. **Restart server** after editing `.env`.
3. **Verify in 2 seconds:** Log in to the **Admin Portal** and click **Test Email** in the header — enter your own inbox address to confirm immediate delivery.
