import type {
  AdminOverview,
  AdminRunRecord,
  ApprovalUpdatePayload,
  AuthMeResponse,
  AuthUser,
  CreateUserPayload,
  CreateUserResponse,
  DashboardDataset,
  DashboardSummaryCard,
  DeliveryQueueItem,
  DeliveryStatus,
  EmailServiceStatus,
  ScrapeJobState,
  SendUserEmailResponse,
  SheetsSyncResult,
  SheetsSyncStatus,
  SignupPayload,
  SignupResponse,
} from './types';

export class ApiError extends Error {
  status: number;
  code?: string;

  constructor(message: string, status: number, code?: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

async function handleJson<T>(resp: Response): Promise<T> {
  const text = await resp.text();
  let parsed: unknown = null;
  try {
    parsed = text ? JSON.parse(text) : {};
  } catch {
    throw new ApiError(resp.statusText || `HTTP ${resp.status}`, resp.status);
  }
  if (!resp.ok) {
    const obj =
      typeof parsed === 'object' && parsed !== null
        ? (parsed as { error?: string; code?: string })
        : {};
    const msg = obj.error ? String(obj.error) : resp.statusText || `HTTP ${resp.status}`;
    throw new ApiError(msg, resp.status, obj.code ? String(obj.code) : undefined);
  }
  return parsed as T;
}

// ── Auth APIs ────────────────────────────────────────────────────────────────

export async function fetchAuthMe(): Promise<AuthMeResponse> {
  const res = await fetch('./api/auth/me', { credentials: 'same-origin' });
  return handleJson<AuthMeResponse>(res);
}

export async function loginUser(
  user_id: string,
  password: string
): Promise<{ ok: boolean; user: AuthUser; support_contact_email: string }> {
  const res = await fetch('./api/auth/login', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ user_id, password }),
  });
  return handleJson<{ ok: boolean; user: AuthUser; support_contact_email: string }>(res);
}

export async function logoutUser(): Promise<void> {
  const res = await fetch('./api/auth/logout', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  });
  await handleJson<{ ok: boolean }>(res);
}

export async function signupUser(payload: SignupPayload): Promise<SignupResponse> {
  const res = await fetch('./api/auth/signup', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  return handleJson<SignupResponse>(res);
}

// ── Core Catalog Analysis APIs ───────────────────────────────────────────────

export async function fetchDashboards(): Promise<DashboardSummaryCard[]> {
  const res = await fetch('./api/dashboards', { credentials: 'same-origin' });
  const data = await handleJson<{ dashboards: DashboardSummaryCard[] }>(res);
  return data.dashboards || [];
}

export async function fetchDashboardData(runId: string): Promise<DashboardDataset> {
  const res = await fetch(`./api/runs/${encodeURIComponent(runId)}/dashboard-data`, {
    credentials: 'same-origin',
  });
  return handleJson<DashboardDataset>(res);
}

export async function fetchDashboardTranslation(runId: string): Promise<DashboardDataset> {
  const res = await fetch(`./api/runs/${encodeURIComponent(runId)}/translate`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  });
  return handleJson<DashboardDataset>(res);
}

export async function startUrlAnalysis(url: string): Promise<ScrapeJobState> {
  const res = await fetch('./api/analyze-url', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ url }),
  });
  return handleJson<ScrapeJobState>(res);
}

export async function pollJob(jobId: string): Promise<ScrapeJobState> {
  const res = await fetch(`./api/jobs/${encodeURIComponent(jobId)}`, {
    credentials: 'same-origin',
  });
  return handleJson<ScrapeJobState>(res);
}

export async function submitBrandApprovals(
  runId: string,
  updates: ApprovalUpdatePayload[]
): Promise<DashboardDataset> {
  const res = await fetch(`./api/runs/${encodeURIComponent(runId)}/approvals`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ updates, refresh_workbooks_async: true }),
  });
  return handleJson<DashboardDataset>(res);
}

// ── Admin Portal APIs ────────────────────────────────────────────────────────

export async function fetchAdminOverview(): Promise<AdminOverview> {
  const res = await fetch('./api/admin/overview', { credentials: 'same-origin' });
  return handleJson<AdminOverview>(res);
}

export async function fetchAdminUsers(): Promise<{
  users: AuthUser[];
  sheets: SheetsSyncStatus;
  email?: EmailServiceStatus;
}> {
  const res = await fetch('./api/admin/users', { credentials: 'same-origin' });
  return handleJson<{ users: AuthUser[]; sheets: SheetsSyncStatus; email?: EmailServiceStatus }>(
    res
  );
}

export async function createAdminUser(
  payload: CreateUserPayload
): Promise<CreateUserResponse> {
  const res = await fetch('./api/admin/users', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  return handleJson<CreateUserResponse>(res);
}

export async function updateAdminUser(
  userId: string,
  updates: { special_access?: boolean; is_active?: boolean; company_website?: string; email?: string }
): Promise<{ ok: boolean; user: AuthUser; sheet_synced: boolean; sheet_error: string | null }> {
  const res = await fetch(`./api/admin/users/${encodeURIComponent(userId)}/update`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(updates),
  });
  return handleJson<{ ok: boolean; user: AuthUser; sheet_synced: boolean; sheet_error: string | null }>(res);
}

export async function grantAdminUserRun(
  userId: string,
  extra = 1
): Promise<{ ok: boolean; user: AuthUser }> {
  const res = await fetch(`./api/admin/users/${encodeURIComponent(userId)}/grant-run`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ extra }),
  });
  return handleJson<{ ok: boolean; user: AuthUser }>(res);
}

export async function resetAdminUserPassword(
  userId: string,
  password?: string,
  send_email = false
): Promise<CreateUserResponse> {
  const res = await fetch(`./api/admin/users/${encodeURIComponent(userId)}/reset-password`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(password ? { password, send_email } : { send_email }),
  });
  return handleJson<CreateUserResponse>(res);
}

export async function sendAdminUserEmail(
  userId: string,
  password?: string
): Promise<SendUserEmailResponse> {
  const res = await fetch(`./api/admin/users/${encodeURIComponent(userId)}/send-email`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(password ? { password } : {}),
  });
  return handleJson<SendUserEmailResponse>(res);
}

export async function sendAdminTestEmail(to_email: string): Promise<{
  ok: boolean;
  to_email?: string;
  error?: string | null;
}> {
  const res = await fetch('./api/admin/email/test', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ to_email }),
  });
  return handleJson<{ ok: boolean; to_email?: string; error?: string | null }>(res);
}

export async function fetchAdminRuns(): Promise<AdminRunRecord[]> {
  const res = await fetch('./api/admin/runs', { credentials: 'same-origin' });
  const data = await handleJson<{ runs: AdminRunRecord[] }>(res);
  return data.runs || [];
}

export async function stopAdminRun(runId: string): Promise<{
  ok: boolean;
  run_id: string;
  status: string;
  was_active: boolean;
}> {
  const res = await fetch(`./api/admin/runs/${encodeURIComponent(runId)}/stop`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  });
  return handleJson<{ ok: boolean; run_id: string; status: string; was_active: boolean }>(res);
}

export async function deleteAdminRun(runId: string): Promise<{
  ok: boolean;
  run_id: string;
  deleted_from_db: boolean;
  deleted_from_disk: boolean;
}> {
  const res = await fetch(`./api/admin/runs/${encodeURIComponent(runId)}/delete`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  });
  return handleJson<{
    ok: boolean;
    run_id: string;
    deleted_from_db: boolean;
    deleted_from_disk: boolean;
  }>(res);
}

export async function deleteAdminUser(
  userId: string,
  deleteRuns = false
): Promise<{
  ok: boolean;
  user_id: string;
  email: string;
  deleted_runs_count: number;
  sheet_synced: boolean;
  sheet_error: string | null;
}> {
  const res = await fetch(`./api/admin/users/${encodeURIComponent(userId)}/delete`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ delete_runs: deleteRuns }),
  });
  return handleJson<{
    ok: boolean;
    user_id: string;
    email: string;
    deleted_runs_count: number;
    sheet_synced: boolean;
    sheet_error: string | null;
  }>(res);
}

export async function fetchDeliveryQueue(): Promise<DeliveryQueueItem[]> {
  const res = await fetch('./api/admin/delivery-queue', { credentials: 'same-origin' });
  const data = await handleJson<{ items: DeliveryQueueItem[] }>(res);
  return data.items || [];
}

export async function updateDeliveryQueueStatus(
  runId: string,
  delivery_status: DeliveryStatus,
  admin_notes?: string
): Promise<DeliveryQueueItem> {
  const res = await fetch(
    `./api/admin/delivery-queue/${encodeURIComponent(runId)}/status`,
    {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(
        admin_notes !== undefined ? { delivery_status, admin_notes } : { delivery_status }
      ),
    }
  );
  const data = await handleJson<{ ok: boolean; item: DeliveryQueueItem }>(res);
  return data.item;
}

export async function triggerSheetsSync(): Promise<SheetsSyncResult> {
  const res = await fetch('./api/admin/sheets/sync', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  });
  return handleJson<SheetsSyncResult>(res);
}
