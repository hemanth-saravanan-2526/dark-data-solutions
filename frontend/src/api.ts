import type {
  ApprovalUpdatePayload,
  DashboardDataset,
  DashboardSummaryCard,
  ScrapeJobState,
} from './types';

async function handleJson<T>(resp: Response): Promise<T> {
  const text = await resp.text();
  let parsed: unknown = null;
  try {
    parsed = text ? JSON.parse(text) : {};
  } catch {
    throw new Error(resp.statusText || `HTTP ${resp.status}`);
  }
  if (!resp.ok) {
    const msg =
      typeof parsed === 'object' && parsed !== null && 'error' in parsed
        ? String((parsed as { error?: string }).error || resp.statusText)
        : resp.statusText || `HTTP ${resp.status}`;
    throw new Error(msg);
  }
  return parsed as T;
}

export async function fetchDashboards(): Promise<DashboardSummaryCard[]> {
  const res = await fetch('./api/dashboards');
  const data = await handleJson<{ dashboards: DashboardSummaryCard[] }>(res);
  return data.dashboards || [];
}

export async function fetchDashboardData(runId: string): Promise<DashboardDataset> {
  const res = await fetch(`./api/runs/${encodeURIComponent(runId)}/dashboard-data`);
  return handleJson<DashboardDataset>(res);
}

export async function startUrlAnalysis(url: string): Promise<ScrapeJobState> {
  const res = await fetch('./api/analyze-url', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ url }),
  });
  return handleJson<ScrapeJobState>(res);
}

export async function pollJob(jobId: string): Promise<ScrapeJobState> {
  const res = await fetch(`./api/jobs/${encodeURIComponent(jobId)}`);
  return handleJson<ScrapeJobState>(res);
}

export async function submitBrandApprovals(
  runId: string,
  updates: ApprovalUpdatePayload[]
): Promise<DashboardDataset> {
  const res = await fetch(`./api/runs/${encodeURIComponent(runId)}/approvals`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ updates, refresh_workbooks_async: true }),
  });
  return handleJson<DashboardDataset>(res);
}
