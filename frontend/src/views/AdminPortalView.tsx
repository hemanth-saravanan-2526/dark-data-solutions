import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { safeHttpUrl } from '../utils/safeUrl';
import {
  AlertTriangle,
  Building2,
  Check,
  CheckCircle2,
  ClipboardCopy,
  Download,
  ExternalLink,
  FolderOpen,
  Inbox,
  KeyRound,
  Mail,
  Plus,
  RefreshCw,
  Search,
  Sheet,
  Shield,
  Sparkles,
  StopCircle,
  Trash2,
  UserPlus,
  Users,
  X,
} from 'lucide-react';
import type {
  AdminOverview,
  AdminRunRecord,
  AuthUser,
  CreateUserResponse,
  DeliveryQueueItem,
  DeliveryStatus,
  EmailServiceStatus,
  SheetsSyncStatus,
} from '../types';
import {
  createAdminUser,
  deleteAdminRun,
  deleteAdminUser,
  fetchAdminOverview,
  fetchAdminRuns,
  fetchAdminUsers,
  fetchDeliveryQueue,
  grantAdminUserRun,
  resetAdminUserPassword,
  sendAdminTestEmail,
  sendAdminUserEmail,
  stopAdminRun,
  triggerSheetsSync,
  updateAdminUser,
  updateDeliveryQueueStatus,
} from '../api';
import { EMAIL_PATTERN, isPersonalEmail } from '../utils/emailValidation';

type AdminTab = 'users' | 'runs' | 'delivery';

interface AdminPortalViewProps {
  onOpenDashboard: (runId: string) => void;
  onStartNewAnalysis: () => void;
  onAuthError: () => void;
  onRunsChanged?: () => void;
}

function formatUsd(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return '—';
  return `$${val.toFixed(4)}`;
}

function formatDate(iso?: string | null): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export const AdminPortalView: React.FC<AdminPortalViewProps> = ({
  onOpenDashboard,
  onStartNewAnalysis,
  onAuthError,
  onRunsChanged,
}) => {
  const [activeTab, setActiveTab] = useState<AdminTab>('users');
  const [loading, setLoading] = useState<boolean>(true);
  const [overview, setOverview] = useState<AdminOverview | null>(null);
  const [users, setUsers] = useState<AuthUser[]>([]);
  const [runs, setRuns] = useState<AdminRunRecord[]>([]);
  const [deliveryQueue, setDeliveryQueue] = useState<DeliveryQueueItem[]>([]);
  const [sheetsStatus, setSheetsStatus] = useState<SheetsSyncStatus | null>(null);
  const [emailStatus, setEmailStatus] = useState<EmailServiceStatus | null>(null);

  const [userSearch, setUserSearch] = useState('');
  const [runSearch, setRunSearch] = useState('');
  const [runStatusFilter, setRunStatusFilter] = useState<string>('all');

  const [syncingSheets, setSyncingSheets] = useState(false);
  const [bannerMessage, setBannerMessage] = useState<{
    type: 'success' | 'error';
    text: string;
  } | null>(null);

  // Create User Modal State
  const [createOpen, setCreateOpen] = useState(false);
  const [newEmail, setNewEmail] = useState('');
  const [newSpecialAccess, setNewSpecialAccess] = useState(false); // OFF by default
  const [newSendEmail, setNewSendEmail] = useState(false);
  const [creatingUser, setCreatingUser] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  // Test Email Modal State
  const [testEmailOpen, setTestEmailOpen] = useState(false);
  const [testEmailAddress, setTestEmailAddress] = useState('');
  const [sendingTestEmail, setSendingTestEmail] = useState(false);
  const [testEmailResult, setTestEmailResult] = useState<{
    ok: boolean;
    message: string;
  } | null>(null);

  // One-time Credential Reveal Banner/Modal (Create or Password Reset)
  const [credentialReveal, setCredentialReveal] = useState<{
    title: string;
    userId: string;
    password: string;
    email: string;
    specialAccess: boolean;
    sheetSynced: boolean;
    sheetError: string | null;
    emailSent?: boolean;
    emailError?: string | null;
  } | null>(null);
  const [copiedField, setCopiedField] = useState<string | null>(null);
  const [sendingEmailUserId, setSendingEmailUserId] = useState<string | null>(null);
  const [stoppingRunId, setStoppingRunId] = useState<string | null>(null);

  // Destructive Delete Confirmation Modals
  const [deleteRunTarget, setDeleteRunTarget] = useState<{
    run_id: string;
    retailer_name: string;
    owner_user_id: string;
    status: string;
  } | null>(null);
  const [deleteUserTarget, setDeleteUserTarget] = useState<AuthUser | null>(null);
  const [deleteUserIncludeRuns, setDeleteUserIncludeRuns] = useState(false);
  const [deletingTargetId, setDeletingTargetId] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    try {
      const [ov, usrRes, runsList, queueList] = await Promise.all([
        fetchAdminOverview(),
        fetchAdminUsers(),
        fetchAdminRuns(),
        fetchDeliveryQueue(),
      ]);
      setOverview(ov);
      setUsers(usrRes.users);
      setSheetsStatus(usrRes.sheets || ov.sheets);
      setEmailStatus(usrRes.email || ov.email || null);
      setRuns(runsList);
      setDeliveryQueue(queueList);
    } catch (err: unknown) {
      if (
        typeof err === 'object' &&
        err !== null &&
        'status' in err &&
        (err as { status: number }).status === 401
      ) {
        onAuthError();
        return;
      }
      setBannerMessage({
        type: 'error',
        text: err instanceof Error ? err.message : 'Could not load admin portal data.',
      });
    } finally {
      setLoading(false);
    }
  }, [onAuthError]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const handleCopy = async (label: string, value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedField(label);
      window.setTimeout(() => setCopiedField(null), 1800);
    } catch {
      // Ignore clipboard failures on insecure origins
    }
  };

  const handleCreateUserSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const email = newEmail.trim();
    if (!EMAIL_PATTERN.test(email)) {
      setCreateError('Please enter a valid email address.');
      return;
    }
    setCreatingUser(true);
    setCreateError(null);
    try {
      const res: CreateUserResponse = await createAdminUser({
        email,
        special_access: newSpecialAccess,
        send_email: newSendEmail,
      });
      setCreateOpen(false);
      setNewEmail('');
      setNewSpecialAccess(false);
      setCredentialReveal({
        title: 'User Account Created',
        userId: res.user.user_id,
        password: res.generated_password,
        email: res.user.email,
        specialAccess: res.user.special_access,
        sheetSynced: res.sheet_synced,
        sheetError: res.sheet_error,
        emailSent: res.email_sent,
        emailError: res.email_error,
      });
      await loadAll();
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : 'Unable to create user.');
    } finally {
      setCreatingUser(false);
    }
  };

  const handleToggleSpecial = async (u: AuthUser) => {
    try {
      const res = await updateAdminUser(u.user_id, { special_access: !u.special_access });
      setUsers((prev) => prev.map((x) => (x.user_id === u.user_id ? res.user : x)));
      setBannerMessage({
        type: 'success',
        text: `${u.user_id} switched to ${res.user.special_access ? 'Special Access (Unlimited)' : 'Standard (1 Run)'}${res.sheet_synced ? ' · Synced to Google Sheet' : ''}.`,
      });
      await loadAll();
    } catch (err) {
      setBannerMessage({
        type: 'error',
        text: err instanceof Error ? err.message : 'Failed to update access level.',
      });
    }
  };

  const handleToggleActive = async (u: AuthUser) => {
    try {
      const res = await updateAdminUser(u.user_id, { is_active: !u.is_active });
      setUsers((prev) => prev.map((x) => (x.user_id === u.user_id ? res.user : x)));
      setBannerMessage({
        type: 'success',
        text: `${u.user_id} is now ${res.user.is_active ? 'active' : 'suspended'}.`,
      });
    } catch (err) {
      setBannerMessage({
        type: 'error',
        text: err instanceof Error ? err.message : 'Failed to update user status.',
      });
    }
  };

  const handleGrantRun = async (u: AuthUser) => {
    try {
      const res = await grantAdminUserRun(u.user_id, 1);
      setUsers((prev) => prev.map((x) => (x.user_id === u.user_id ? res.user : x)));
      setBannerMessage({
        type: 'success',
        text: `Granted +1 analysis run to ${u.user_id} (new limit: ${res.user.run_limit}).`,
      });
    } catch (err) {
      setBannerMessage({
        type: 'error',
        text: err instanceof Error ? err.message : 'Failed to grant run.',
      });
    }
  };

  const handleResetPassword = async (u: AuthUser) => {
    try {
      const res = await resetAdminUserPassword(u.user_id);
      setCredentialReveal({
        title: 'Password Reset Complete',
        userId: res.user.user_id,
        password: res.generated_password,
        email: res.user.email,
        specialAccess: res.user.special_access,
        sheetSynced: res.sheet_synced,
        sheetError: res.sheet_error,
      });
      await loadAll();
    } catch (err) {
      setBannerMessage({
        type: 'error',
        text: err instanceof Error ? err.message : 'Failed to reset password.',
      });
    }
  };

  const handleSendRevealEmail = async () => {
    if (!credentialReveal || !credentialReveal.email) return;
    setSendingEmailUserId(credentialReveal.userId);
    try {
      const res = await sendAdminUserEmail(credentialReveal.userId, credentialReveal.password);
      setCredentialReveal((prev) =>
        prev
          ? {
              ...prev,
              emailSent: res.email_sent,
              emailError: res.email_error,
              sheetSynced: res.sheet_synced || prev.sheetSynced,
            }
          : prev
      );
      await loadAll();
    } catch (err) {
      setCredentialReveal((prev) =>
        prev
          ? {
              ...prev,
              emailSent: false,
              emailError: err instanceof Error ? err.message : 'Failed to send login email.',
            }
          : prev
      );
    } finally {
      setSendingEmailUserId(null);
    }
  };

  const handleSendRowEmail = async (u: AuthUser) => {
    if (!u.email) {
      setBannerMessage({ type: 'error', text: `${u.user_id} does not have an email address.` });
      return;
    }
    const confirmed = window.confirm(
      `Generate a fresh password for ${u.user_id} and email login details to ${u.email}?`
    );
    if (!confirmed) return;

    setSendingEmailUserId(u.user_id);
    try {
      const res = await sendAdminUserEmail(u.user_id);
      if (res.generated_password) {
        setCredentialReveal({
          title: res.email_sent ? 'Credentials Emailed' : 'Password Reset (Email Pending)',
          userId: res.user.user_id,
          password: res.generated_password,
          email: res.user.email,
          specialAccess: res.user.special_access,
          sheetSynced: res.sheet_synced,
          sheetError: res.sheet_error,
          emailSent: res.email_sent,
          emailError: res.email_error,
        });
      }
      setBannerMessage({
        type: res.email_sent ? 'success' : 'error',
        text: res.email_sent
          ? `Login details sent to ${u.email}.`
          : `Could not send email: ${res.email_error || 'SMTP not configured in .env'}`,
      });
      await loadAll();
    } catch (err) {
      setBannerMessage({
        type: 'error',
        text: err instanceof Error ? err.message : 'Failed to send login email.',
      });
    } finally {
      setSendingEmailUserId(null);
    }
  };

  const handleSendTestEmailSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const target = testEmailAddress.trim();
    if (!EMAIL_PATTERN.test(target)) {
      setTestEmailResult({ ok: false, message: 'Please enter a valid recipient email address.' });
      return;
    }
    setSendingTestEmail(true);
    setTestEmailResult(null);
    try {
      const res = await sendAdminTestEmail(target);
      setTestEmailResult({
        ok: true,
        message: `Test email delivered cleanly to ${res.to_email || target}.`,
      });
    } catch (err) {
      setTestEmailResult({
        ok: false,
        message: err instanceof Error ? err.message : 'Test email delivery failed.',
      });
    } finally {
      setSendingTestEmail(false);
    }
  };

  const handleSyncSheets = async () => {
    setSyncingSheets(true);
    try {
      const res = await triggerSheetsSync();
      if (!res.configured) {
        setBannerMessage({
          type: 'error',
          text: res.error || 'Google Apps Script URL is not configured in .env.',
        });
      } else if (!res.ok) {
        setBannerMessage({
          type: 'error',
          text: `Sheet sync finished with warning: ${res.error}`,
        });
      } else {
        setBannerMessage({
          type: 'success',
          text: `Google Sheet synced · ${res.imported_users} new user(s) imported, ${res.pushed_users} pushed, ${res.skipped_duplicates} duplicate(s) skipped.`,
        });
      }
      await loadAll();
    } catch (err) {
      setBannerMessage({
        type: 'error',
        text: err instanceof Error ? err.message : 'Google Sheet sync failed.',
      });
    } finally {
      setSyncingSheets(false);
    }
  };

  const handleDeliveryStatusChange = async (runId: string, nextStatus: DeliveryStatus) => {
    try {
      const updated = await updateDeliveryQueueStatus(runId, nextStatus);
      setDeliveryQueue((prev) => prev.map((item) => (item.run_id === runId ? updated : item)));
      const ov = await fetchAdminOverview();
      setOverview(ov);
    } catch (err) {
      setBannerMessage({
        type: 'error',
        text: err instanceof Error ? err.message : 'Could not update delivery status.',
      });
    }
  };

  const handleStopRun = async (r: AdminRunRecord) => {
    const label = r.retailer_name || r.domain || r.run_id;
    const confirmed = window.confirm(
      `Stop the ongoing run for ${label} (${r.run_id})? No further scraping or LLM calls will execute.`
    );
    if (!confirmed) return;

    setStoppingRunId(r.run_id);
    try {
      const res = await stopAdminRun(r.run_id);
      setBannerMessage({
        type: 'success',
        text: res.was_active
          ? `Stopped active run ${r.run_id} (${label}).`
          : `Marked run ${r.run_id} as stopped.`,
      });
      await loadAll();
    } catch (err) {
      setBannerMessage({
        type: 'error',
        text: err instanceof Error ? err.message : 'Failed to stop run.',
      });
    } finally {
      setStoppingRunId(null);
    }
  };

  const handleConfirmDeleteRun = async () => {
    if (!deleteRunTarget) return;
    const target = deleteRunTarget;
    setDeletingTargetId(target.run_id);
    try {
      await deleteAdminRun(target.run_id);
      setDeleteRunTarget(null);
      setBannerMessage({
        type: 'success',
        text: `Permanently deleted run ${target.run_id} (${target.retailer_name || target.run_id}).`,
      });
      await loadAll();
      onRunsChanged?.();
    } catch (err) {
      setBannerMessage({
        type: 'error',
        text: err instanceof Error ? err.message : 'Failed to delete run.',
      });
    } finally {
      setDeletingTargetId(null);
    }
  };

  const openDeleteUserModal = (u: AuthUser) => {
    setDeleteUserIncludeRuns(false);
    setDeleteUserTarget(u);
  };

  const handleConfirmDeleteUser = async () => {
    if (!deleteUserTarget) return;
    const target = deleteUserTarget;
    setDeletingTargetId(target.user_id);
    try {
      const res = await deleteAdminUser(target.user_id, deleteUserIncludeRuns);
      setDeleteUserTarget(null);
      setDeleteUserIncludeRuns(false);
      const runsPart =
        res.deleted_runs_count > 0
          ? ` and ${res.deleted_runs_count} owned run(s)`
          : '';
      const sheetPart = res.sheet_synced ? ' Sheet row marked Deleted.' : '';
      setBannerMessage({
        type: 'success',
        text: `Permanently deleted user ${res.user_id}${runsPart}.${sheetPart}`,
      });
      await loadAll();
      if (res.deleted_runs_count > 0) {
        onRunsChanged?.();
      }
    } catch (err) {
      setBannerMessage({
        type: 'error',
        text: err instanceof Error ? err.message : 'Failed to delete user.',
      });
    } finally {
      setDeletingTargetId(null);
    }
  };

  const filteredUsers = useMemo(() => {
    const q = userSearch.trim().toLowerCase();
    if (!q) return users;
    return users.filter(
      (u) =>
        u.user_id.toLowerCase().includes(q) ||
        u.email.toLowerCase().includes(q) ||
        u.company_website.toLowerCase().includes(q) ||
        u.full_name.toLowerCase().includes(q)
    );
  }, [users, userSearch]);

  const filteredRuns = useMemo(() => {
    const q = runSearch.trim().toLowerCase();
    return runs.filter((r) => {
      if (runStatusFilter !== 'all' && r.status !== runStatusFilter) return false;
      if (!q) return true;
      return (
        r.run_id.toLowerCase().includes(q) ||
        r.owner_user_id.toLowerCase().includes(q) ||
        r.owner_email.toLowerCase().includes(q) ||
        r.retailer_name.toLowerCase().includes(q) ||
        r.category_name.toLowerCase().includes(q) ||
        r.input_url.toLowerCase().includes(q)
      );
    });
  }, [runs, runSearch, runStatusFilter]);

  return (
    <div className="min-h-[calc(100vh-140px)] bg-[#f8f8f8] pb-12">
      {/* Editorial Admin Header */}
      <section className="border-b border-[#e5e5e5] bg-white">
        <div className="mx-auto max-w-[1280px] px-4 py-6 sm:px-6 lg:px-8">
          <div className="flex flex-col justify-between gap-4 md:flex-row md:items-center">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <span className="inline-flex items-center gap-1.5 rounded-[3px] bg-[#2b3036] px-2 py-0.5 text-[10.5px] font-bold uppercase tracking-wider text-white">
                  <Shield className="h-3 w-3 text-[#ff7a00]" />
                  Admin Console
                </span>
                <span
                  className={`inline-flex items-center gap-1.5 rounded-[3px] border px-2 py-0.5 text-[10.5px] font-semibold ${
                    sheetsStatus?.configured
                      ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
                      : 'border-[#e5e5e5] bg-[#f8f8f8] text-[#4a5b6d]'
                  }`}
                >
                  <Sheet className="h-3 w-3" />
                  {sheetsStatus?.configured
                    ? sheetsStatus.last_synced_at
                      ? `Google Sheet Connected · Synced ${formatDate(sheetsStatus.last_synced_at)}`
                      : 'Google Sheet Connected'
                    : 'Google Sheet Bridge Not Configured (.env)'}
                </span>
                <span
                  className={`inline-flex items-center gap-1.5 rounded-[3px] border px-2 py-0.5 text-[10.5px] font-semibold ${
                    emailStatus?.configured
                      ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
                      : 'border-[#e5e5e5] bg-[#f8f8f8] text-[#4a5b6d]'
                  }`}
                >
                  <Mail className="h-3 w-3" />
                  {emailStatus?.configured
                    ? `Email Ready (${emailStatus.provider})`
                    : 'Email Not Configured (.env)'}
                </span>
              </div>
              <h1 className="mt-2 font-editorial text-[30px] font-semibold leading-tight text-black sm:text-[34px]">
                User Access &amp; Platform Operations
              </h1>
              <p className="mt-1 text-[13.5px] text-[#4a5b6d]">
                Provision user credentials, manage Special Access permissions, inspect all customer
                dashboards &amp; LLM spend, and track Team Delivery Queue items.
              </p>
            </div>

            <div className="flex flex-wrap items-center gap-2.5">
              <button
                type="button"
                onClick={onStartNewAnalysis}
                className="inline-flex items-center gap-1.5 rounded-[6px] border border-[#e5e5e5] bg-white px-3.5 py-2.5 text-[13px] font-semibold text-[#212121] transition-colors hover:border-[#d36500] hover:bg-[#fff7f2] hover:text-[#d36500]"
              >
                <Sparkles className="h-4 w-4 text-[#ff7a00]" />
                <span>Run Category Analysis</span>
              </button>

              <button
                type="button"
                onClick={handleSyncSheets}
                disabled={syncingSheets}
                className="inline-flex items-center gap-1.5 rounded-[6px] border border-[#e5e5e5] bg-[#f8f8f8] px-3.5 py-2.5 text-[13px] font-semibold text-[#212121] transition-colors hover:border-[#adbed0] hover:bg-[#f2f3f5] disabled:opacity-60"
              >
                <RefreshCw className={`h-4 w-4 text-[#4a5b6d] ${syncingSheets ? 'animate-spin' : ''}`} />
                <span>{syncingSheets ? 'Syncing...' : 'Sync Google Sheet'}</span>
              </button>

              <button
                type="button"
                onClick={() => {
                  setTestEmailAddress('');
                  setTestEmailResult(null);
                  setTestEmailOpen(true);
                }}
                className="inline-flex items-center gap-1.5 rounded-[6px] border border-[#e5e5e5] bg-[#f8f8f8] px-3.5 py-2.5 text-[13px] font-semibold text-[#212121] transition-colors hover:border-[#adbed0] hover:bg-[#f2f3f5]"
              >
                <Mail className="h-4 w-4 text-[#4a5b6d]" />
                <span>Test Email</span>
              </button>

              <button
                type="button"
                onClick={() => {
                  setNewEmail('');
                  setNewSpecialAccess(false);
                  setNewSendEmail(Boolean(emailStatus?.configured));
                  setCreateError(null);
                  setCreateOpen(true);
                }}
                className="inline-flex items-center gap-1.5 rounded-[6px] bg-[#ff7a00] px-4 py-2.5 text-[13px] font-bold text-white shadow-[0_2px_6px_rgba(255,122,0,0.28)] transition-colors hover:bg-[#e56d00]"
              >
                <UserPlus className="h-4 w-4" />
                <span>Create User</span>
              </button>
            </div>
          </div>

          {/* 3 Admin Navigation Tabs */}
          <div className="mt-6 flex flex-wrap gap-1 border-b border-transparent">
            {[
              { id: 'users' as AdminTab, label: 'Users & Access', icon: Users, badge: overview?.total_users },
              { id: 'runs' as AdminTab, label: 'All Runs & Reports', icon: FolderOpen, badge: overview?.total_runs },
              {
                id: 'delivery' as AdminTab,
                label: 'Team Delivery Queue',
                icon: Inbox,
                badge: overview?.pending_delivery_count,
              },
            ].map((tab) => {
              const Icon = tab.icon;
              const isActive = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setActiveTab(tab.id)}
                  className={`inline-flex items-center gap-2 border-b-2 px-4 py-2.5 text-[13.5px] font-semibold transition-colors ${
                    isActive
                      ? 'border-[#ff7a00] text-black'
                      : 'border-transparent text-[#4a5b6d] hover:text-black'
                  }`}
                >
                  <Icon className={`h-4 w-4 ${isActive ? 'text-[#ff7a00]' : ''}`} />
                  <span>{tab.label}</span>
                  {tab.badge !== undefined && (
                    <span
                      className={`rounded-[3px] px-1.5 py-0.5 text-[11px] font-bold ${
                        tab.id === 'delivery' && tab.badge > 0
                          ? 'bg-[#ff7a00] text-white'
                          : isActive
                            ? 'bg-[#fff7f2] text-[#d36500]'
                            : 'bg-[#f2f3f5] text-[#4a5b6d]'
                      }`}
                    >
                      {tab.badge}
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        </div>
      </section>

      <div className="mx-auto max-w-[1280px] px-4 pt-6 sm:px-6 lg:px-8">
        {/* Feedback Banner */}
        {bannerMessage && (
          <div
            className={`mb-5 flex items-center justify-between gap-3 rounded-[10px] border px-4 py-3 text-[13px] font-medium ${
              bannerMessage.type === 'success'
                ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                : 'border-amber-200 bg-amber-50 text-amber-900'
            }`}
          >
            <span>{bannerMessage.text}</span>
            <button
              type="button"
              onClick={() => setBannerMessage(null)}
              className="rounded p-1 hover:bg-black/5"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        )}

        {/* Top 4 Executive KPI Cards */}
        <div className="mb-6 grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-4">
          <div className="rounded-[6px] border border-[#e5e5e5] border-t-4 border-t-[#ff7a00] bg-white px-4 py-3.5">
            <div className="text-[11px] font-bold uppercase tracking-[0.06em] text-[#4a5b6d]">
              Total Portal Users
            </div>
            <div className="mt-1.5 text-[24px] font-bold leading-none text-black">
              {overview?.total_users ?? 0}
            </div>
            <div className="mt-1.5 text-[12.5px] text-[#4a5b6d]">
              {overview?.standard_users ?? 0} Standard (1-run) · {overview?.special_users ?? 0}{' '}
              Special Access
            </div>
          </div>

          <div className="rounded-[6px] border border-[#e5e5e5] border-t-4 border-t-[#ff7a00] bg-white px-4 py-3.5">
            <div className="text-[11px] font-bold uppercase tracking-[0.06em] text-[#4a5b6d]">
              Total Catalog Runs
            </div>
            <div className="mt-1.5 text-[24px] font-bold leading-none text-black">
              {overview?.total_runs ?? 0}
            </div>
            <div className="mt-1.5 text-[12.5px] text-[#4a5b6d]">
              {overview?.completed_runs ?? 0} completed · {overview?.active_runs ?? 0} running now
            </div>
          </div>

          <div className="rounded-[6px] border border-[#e5e5e5] border-t-4 border-t-[#ff7a00] bg-white px-4 py-3.5">
            <div className="text-[11px] font-bold uppercase tracking-[0.06em] text-[#4a5b6d]">
              Total LLM Spend
            </div>
            <div className="mt-1.5 text-[24px] font-bold leading-none text-[#ff7a00]">
              ${(overview?.total_cost_usd ?? 0).toFixed(4)}
            </div>
            <div className="mt-1.5 text-[12.5px] text-[#4a5b6d]">
              Aggregated across all recorded run cost reports
            </div>
          </div>

          <div className="rounded-[6px] border border-[#e5e5e5] border-t-4 border-t-[#ff7a00] bg-white px-4 py-3.5">
            <div className="text-[11px] font-bold uppercase tracking-[0.06em] text-[#4a5b6d]">
              Team Delivery Queue
            </div>
            <div className="mt-1.5 flex items-baseline gap-2 text-[24px] font-bold leading-none text-black">
              <span>{overview?.pending_delivery_count ?? 0}</span>
              <span className="text-[13px] font-medium text-[#4a5b6d]">pending</span>
            </div>
            <div className="mt-1.5 text-[12.5px] text-[#4a5b6d]">
              {overview?.total_delivery_count ?? 0} total assisted requests logged
            </div>
          </div>
        </div>

        {/* TAB 1: USERS & ACCESS */}
        {activeTab === 'users' && (
          <div className="rounded-[10px] border border-[#e5e5e5] bg-white">
            <div className="flex flex-col justify-between gap-3 border-b border-[#e5e5e5] px-5 py-4 sm:flex-row sm:items-center">
              <div>
                <h2 className="text-[15px] font-bold text-black">Registered Users</h2>
                <p className="text-[12.5px] text-[#4a5b6d]">
                  Standard users can run once; Special Access users can run multiple categories.
                </p>
              </div>
              <div className="relative w-full sm:w-72">
                <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-[#4a5b6d]" />
                <input
                  type="text"
                  value={userSearch}
                  onChange={(e) => setUserSearch(e.target.value)}
                  placeholder="Search user, email, or website..."
                  className="w-full rounded-[6px] border border-[#d4d4d4] bg-[#f8f8f8] py-2 pl-9 pr-3 text-[13px] text-black placeholder-[#94a3b8] focus:border-[#ff7a00] focus:bg-white focus:outline-none"
                />
              </div>
            </div>

            {loading ? (
              <div className="p-10 text-center text-[13px] text-[#4a5b6d]">Loading users...</div>
            ) : filteredUsers.length === 0 ? (
              <div className="p-10 text-center">
                <Users className="mx-auto h-7 w-7 text-[#ff7a00]" />
                <p className="mt-2 text-[14px] font-semibold text-black">No users created yet</p>
                <p className="mt-1 text-[12.5px] text-[#4a5b6d]">
                  Click <strong>Create User</strong> or sync leads from your Google Sheet to get
                  started.
                </p>
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left text-[13px]">
                  <thead>
                    <tr className="border-b border-[#e5e5e5] bg-[#f8f8f8] text-[11px] font-bold uppercase tracking-[0.05em] text-[#4a5b6d]">
                      <th className="px-4 py-3">User ID</th>
                      <th className="px-4 py-3">Company &amp; Email</th>
                      <th className="px-4 py-3">Special Access</th>
                      <th className="px-4 py-3">Usage</th>
                      <th className="px-4 py-3">Origin / Sheet</th>
                      <th className="px-4 py-3">Last Login</th>
                      <th className="px-4 py-3 text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredUsers.map((u) => (
                      <tr
                        key={u.user_id}
                        className="border-b border-[#e5e5e5] last:border-b-0 hover:bg-[#fffaf5]/60"
                      >
                        <td className="px-4 py-3 align-middle">
                          <div className="flex items-center gap-2">
                            <span className="font-bold text-black">{u.user_id}</span>
                            {!u.is_active && (
                              <span className="rounded bg-red-100 px-1.5 py-0.5 text-[10px] font-bold uppercase text-red-700">
                                Suspended
                              </span>
                            )}
                          </div>
                          {u.full_name && (
                            <div className="text-[11.5px] text-[#4a5b6d]">{u.full_name}</div>
                          )}
                        </td>
                        <td className="px-4 py-3 align-middle">
                          <div className="font-medium text-black">{u.email || '—'}</div>
                          {u.company_website && (
                            <a
                              href={safeHttpUrl(u.company_website)}
                              target="_blank"
                              rel="noreferrer"
                              className="inline-flex items-center gap-1 text-[11.5px] text-[#4a5b6d] hover:text-[#ff7a00]"
                            >
                              <span>{u.company_website}</span>
                              <ExternalLink className="h-3 w-3" />
                            </a>
                          )}
                        </td>
                        <td className="px-4 py-3 align-middle">
                          <div className="flex items-center gap-2.5">
                            <button
                              type="button"
                              role="switch"
                              aria-checked={u.special_access}
                              onClick={() => handleToggleSpecial(u)}
                              className={`relative inline-flex h-5 w-9 shrink-0 cursor-pointer rounded-full border-2 border-transparent transition-colors ${
                                u.special_access ? 'bg-[#ff7a00]' : 'bg-[#d4d4d4]'
                              }`}
                            >
                              <span
                                className={`pointer-events-none inline-block h-4 w-4 transform rounded-full bg-white shadow transition-transform ${
                                  u.special_access ? 'translate-x-4' : 'translate-x-0'
                                }`}
                              />
                            </button>
                            <span
                              className={`text-[12px] font-semibold ${
                                u.special_access ? 'text-[#d36500]' : 'text-[#4a5b6d]'
                              }`}
                            >
                              {u.special_access ? 'Special (Unlimited)' : 'Standard (1 Run)'}
                            </span>
                          </div>
                        </td>
                        <td className="px-4 py-3 align-middle font-semibold tabular-nums">
                          {u.special_access ? (
                            <span className="text-black">{u.runs_used} / &infin;</span>
                          ) : (
                            <span
                              className={
                                u.runs_used >= (u.run_limit ?? 1)
                                  ? 'text-[#d36500]'
                                  : 'text-emerald-700'
                              }
                            >
                              {u.runs_used} / {u.run_limit ?? 1}
                            </span>
                          )}
                        </td>
                        <td className="px-4 py-3 align-middle">
                          <div className="flex flex-col gap-1">
                            <span
                              className={`inline-flex w-fit rounded-[3px] px-1.5 py-0.5 text-[10.5px] font-semibold ${
                                u.source === 'self_signup'
                                  ? 'border border-[#ff7a00]/25 bg-[#fff7f2] text-[#d36500]'
                                  : 'bg-[#f2f3f5] text-[#4a5b6d]'
                              }`}
                            >
                              {u.source === 'google_sheet'
                                ? 'Landing Form'
                                : u.source === 'self_signup'
                                  ? 'Login Sign-Up'
                                  : 'Admin Portal'}
                            </span>
                            <span
                              className={`text-[11px] ${
                                u.sheet_sync_pending ? 'text-amber-700' : 'text-emerald-700'
                              }`}
                            >
                              {u.sheet_sync_pending
                                ? 'Sheet sync pending'
                                : u.sheet_row_index
                                  ? `Sheet Row #${u.sheet_row_index}`
                                  : 'Local'}
                            </span>
                            {u.welcome_email_sent_at ? (
                              <span
                                title={`Sent ${formatDate(u.welcome_email_sent_at)}`}
                                className="text-[11px] font-medium text-emerald-700"
                              >
                                Email sent
                              </span>
                            ) : u.welcome_email_error ? (
                              <span
                                title={u.welcome_email_error}
                                className="text-[11px] font-medium text-red-600"
                              >
                                Email failed
                              </span>
                            ) : null}
                          </div>
                        </td>
                        <td className="px-4 py-3 align-middle text-[12px] text-[#4a5b6d]">
                          {formatDate(u.last_login_at)}
                        </td>
                        <td className="px-4 py-3 align-middle text-right">
                          <div className="inline-flex flex-wrap items-center justify-end gap-1.5">
                            {!u.special_access && (
                              <button
                                type="button"
                                onClick={() => handleGrantRun(u)}
                                title="Grant +1 additional analysis run"
                                className="inline-flex items-center gap-1 rounded border border-[#e5e5e5] bg-white px-2 py-1 text-[11.5px] font-semibold text-[#212121] hover:border-[#ff7a00] hover:text-[#d36500]"
                              >
                                <Plus className="h-3 w-3" />
                                <span>1 Run</span>
                              </button>
                            )}
                            {u.email && (
                              <button
                                type="button"
                                disabled={sendingEmailUserId === u.user_id}
                                onClick={() => handleSendRowEmail(u)}
                                title="Generate new password and email login details"
                                className="inline-flex items-center gap-1 rounded border border-[#e5e5e5] bg-white px-2 py-1 text-[11.5px] font-semibold text-[#212121] hover:border-[#ff7a00] hover:text-[#d36500] disabled:opacity-50"
                              >
                                <Mail className="h-3 w-3" />
                                <span>
                                  {sendingEmailUserId === u.user_id ? 'Sending...' : 'Send Mail'}
                                </span>
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() => handleResetPassword(u)}
                              title="Generate new password"
                              className="inline-flex items-center gap-1 rounded border border-[#e5e5e5] bg-white px-2 py-1 text-[11.5px] font-semibold text-[#212121] hover:border-[#adbed0] hover:bg-[#f8f8f8]"
                            >
                              <KeyRound className="h-3 w-3" />
                              <span>Reset PW</span>
                            </button>
                            <button
                              type="button"
                              onClick={() => handleToggleActive(u)}
                              className={`rounded border px-2 py-1 text-[11.5px] font-semibold ${
                                u.is_active
                                  ? 'border-[#e5e5e5] bg-white text-[#4a5b6d] hover:border-red-200 hover:bg-red-50 hover:text-red-700'
                                  : 'border-emerald-200 bg-emerald-50 text-emerald-700 hover:bg-emerald-100'
                              }`}
                            >
                              {u.is_active ? 'Suspend' : 'Activate'}
                            </button>
                            {u.role !== 'admin' && (
                              <button
                                type="button"
                                onClick={() => openDeleteUserModal(u)}
                                title={`Permanently delete user ${u.user_id}`}
                                className="inline-flex items-center gap-1 rounded border border-red-200 bg-white px-2 py-1 text-[11.5px] font-semibold text-red-600 hover:bg-red-50 hover:text-red-700"
                              >
                                <Trash2 className="h-3 w-3" />
                                <span>Delete</span>
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}

        {/* TAB 2: ALL RUNS & DASHBOARDS */}
        {activeTab === 'runs' && (
          <div className="rounded-[10px] border border-[#e5e5e5] bg-white">
            <div className="flex flex-col justify-between gap-3 border-b border-[#e5e5e5] px-5 py-4 sm:flex-row sm:items-center">
              <div>
                <h2 className="text-[15px] font-bold text-black">All Customer Runs &amp; Dashboards</h2>
                <p className="text-[12.5px] text-[#4a5b6d]">
                  Complete cross-account catalog history, live status, LLM API costs, and report
                  downloads.
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={loadAll}
                  className="inline-flex items-center gap-1.5 rounded-[6px] border border-[#e5e5e5] bg-[#f8f8f8] px-3 py-2 text-[12.5px] font-semibold text-[#212121] hover:border-[#adbed0] hover:bg-[#f2f3f5]"
                >
                  <RefreshCw className="h-3.5 w-3.5 text-[#4a5b6d]" />
                  <span>Refresh</span>
                </button>
                <select
                  value={runStatusFilter}
                  onChange={(e) => setRunStatusFilter(e.target.value)}
                  className="rounded-[6px] border border-[#d4d4d4] bg-[#f8f8f8] px-3 py-2 text-[12.5px] font-semibold text-black focus:border-[#ff7a00] focus:outline-none"
                >
                  <option value="all">All Statuses</option>
                  <option value="completed">Completed</option>
                  <option value="running">Running</option>
                  <option value="cancelled">Stopped</option>
                  <option value="assisted_followup">Team Delivery Queue</option>
                </select>
                <div className="relative w-full sm:w-64">
                  <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-[#4a5b6d]" />
                  <input
                    type="text"
                    value={runSearch}
                    onChange={(e) => setRunSearch(e.target.value)}
                    placeholder="Filter by retailer, user, URL..."
                    className="w-full rounded-[6px] border border-[#d4d4d4] bg-[#f8f8f8] py-2 pl-9 pr-3 text-[13px] text-black placeholder-[#94a3b8] focus:border-[#ff7a00] focus:bg-white focus:outline-none"
                  />
                </div>
              </div>
            </div>

            {filteredRuns.length === 0 ? (
              <div className="p-10 text-center text-[13px] text-[#4a5b6d]">
                No runs match the current filters.
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left text-[13px]">
                  <thead>
                    <tr className="border-b border-[#e5e5e5] bg-[#f8f8f8] text-[11px] font-bold uppercase tracking-[0.05em] text-[#4a5b6d]">
                      <th className="px-4 py-3">Retailer &amp; Category</th>
                      <th className="px-4 py-3">User</th>
                      <th className="px-4 py-3">Status</th>
                      <th className="px-4 py-3">LLM Cost</th>
                      <th className="px-4 py-3">Updated</th>
                      <th className="px-4 py-3 text-right">Dashboard</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredRuns.map((r) => (
                      <tr
                        key={r.run_id}
                        className="border-b border-[#e5e5e5] last:border-b-0 hover:bg-[#fffaf5]/60"
                      >
                        <td className="px-4 py-3 align-middle">
                          <div className="font-bold text-black">
                            {r.retailer_name}
                            {r.category_name ? ` · ${r.category_name}` : ''}
                          </div>
                          <div className="max-w-[340px] truncate text-[11.5px] text-[#4a5b6d]">
                            {r.input_url || r.run_id}
                          </div>
                        </td>
                        <td className="px-4 py-3 align-middle">
                          <div className="font-semibold text-black">{r.owner_user_id}</div>
                          {r.owner_email && (
                            <div className="text-[11.5px] text-[#4a5b6d]">{r.owner_email}</div>
                          )}
                        </td>
                        <td className="px-4 py-3 align-middle">
                          <span
                            className={`inline-flex rounded-[3px] px-2 py-0.5 text-[11px] font-bold uppercase ${
                              r.status === 'completed'
                                ? 'bg-emerald-50 text-emerald-700'
                                : r.status === 'assisted_followup'
                                  ? 'bg-[#fff7f2] text-[#d36500]'
                                  : r.status === 'running' || r.status === 'queued'
                                    ? 'bg-blue-50 text-blue-700'
                                    : r.status === 'cancelled'
                                      ? 'bg-red-50 text-red-700'
                                      : 'bg-[#f2f3f5] text-[#4a5b6d]'
                            }`}
                          >
                            {r.status === 'assisted_followup'
                              ? 'Team Delivery Queue'
                              : r.status === 'cancelled'
                                ? 'Stopped'
                                : r.status}
                          </span>
                        </td>
                        <td className="px-4 py-3 align-middle font-semibold tabular-nums text-black">
                          {formatUsd(r.cost_usd)}
                        </td>
                        <td className="px-4 py-3 align-middle text-[12px] text-[#4a5b6d]">
                          <div className="flex items-center gap-1.5">
                            <span>{formatDate(r.updated_at)}</span>
                            {(() => {
                              const todayUtc = new Date().toISOString().slice(0, 10).replace(/-/g, '');
                              const match = (r.run_id || '').match(/(20\d{6})/);
                              const runYmd = match ? match[1] : '';
                              if (!runYmd) return null;
                              const isToday = runYmd === todayUtc;
                              return (
                                <span
                                  className={`rounded-[3px] px-1.5 py-0.5 text-[10px] font-bold uppercase ${
                                    isToday
                                      ? 'bg-emerald-50 text-emerald-700'
                                      : 'bg-amber-50 text-amber-800 border border-amber-200'
                                  }`}
                                >
                                  {isToday ? 'Today' : `${runYmd.slice(6, 8)}/${runYmd.slice(4, 6)}`}
                                </span>
                              );
                            })()}
                          </div>
                          <div className="font-mono text-[10.5px] text-[#6b7280]">{r.run_id}</div>
                        </td>
                        <td className="px-4 py-3 align-middle text-right">
                          <div className="inline-flex items-center gap-2">
                            {(r.status === 'running' || r.status === 'queued') && (
                              <button
                                type="button"
                                disabled={stoppingRunId === r.run_id}
                                onClick={() => handleStopRun(r)}
                                className="inline-flex items-center gap-1 rounded-[5px] border border-red-200 bg-red-50 px-3 py-1.5 text-[12px] font-bold text-red-700 transition-colors hover:bg-red-100 disabled:opacity-60"
                              >
                                <StopCircle className="h-3.5 w-3.5" />
                                <span>
                                  {stoppingRunId === r.run_id ? 'Stopping...' : 'Stop Run'}
                                </span>
                              </button>
                            )}
                            {r.has_dashboard && (
                              <button
                                type="button"
                                onClick={() => onOpenDashboard(r.run_id)}
                                className="rounded-[5px] bg-[#ff7a00] px-3 py-1.5 text-[12px] font-bold text-white hover:bg-[#e56d00]"
                              >
                                Open Report
                              </button>
                            )}
                            {r.has_html && (
                              <a
                                href={`./api/runs/${encodeURIComponent(r.run_id)}/dashboard.html?download=1`}
                                onClick={(e) => {
                                  const todayUtc = new Date().toISOString().slice(0, 10).replace(/-/g, '');
                                  const match = (r.run_id || '').match(/(20\d{6})/);
                                  const runYmd = match ? match[1] : '';
                                  if (runYmd && runYmd !== todayUtc) {
                                    const ok = window.confirm(
                                      `This run (${r.run_id}) is from ${runYmd.slice(6, 8)}/${runYmd.slice(4, 6)}/${runYmd.slice(0, 4)}, not today. Download anyway?`
                                    );
                                    if (!ok) {
                                      e.preventDefault();
                                    }
                                  }
                                }}
                                className="inline-flex items-center gap-1 rounded-[5px] border border-[#e5e5e5] bg-white px-2.5 py-1.5 text-[12px] font-semibold text-[#212121] hover:border-[#adbed0] hover:bg-[#f8f8f8]"
                              >
                                <Download className="h-3.5 w-3.5" />
                                <span>HTML</span>
                              </a>
                            )}
                            <button
                              type="button"
                              onClick={() =>
                                setDeleteRunTarget({
                                  run_id: r.run_id,
                                  retailer_name: r.retailer_name || r.domain || r.run_id,
                                  owner_user_id: r.owner_user_id,
                                  status: r.status,
                                })
                              }
                              title={`Permanently delete run ${r.run_id}`}
                              className="inline-flex items-center gap-1 rounded-[5px] border border-red-200 bg-white px-2.5 py-1.5 text-[12px] font-semibold text-red-600 transition-colors hover:bg-red-50 hover:text-red-700"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                              <span>Delete</span>
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}

        {/* TAB 3: TEAM DELIVERY QUEUE */}
        {activeTab === 'delivery' && (
          <div className="rounded-[10px] border border-[#e5e5e5] bg-white">
            <div className="border-b border-[#e5e5e5] px-5 py-4">
              <h2 className="text-[15px] font-bold text-black">Team Delivery Queue</h2>
              <p className="text-[12.5px] text-[#4a5b6d]">
                Submissions handed over smoothly to the team after an automated fetch/block pause.
                Only Admins see internal stop diagnostics.
              </p>
            </div>

            {deliveryQueue.length === 0 ? (
              <div className="p-10 text-center">
                <CheckCircle2 className="mx-auto h-7 w-7 text-emerald-600" />
                <p className="mt-2 text-[14px] font-semibold text-black">
                  Team Delivery Queue is clear
                </p>
                <p className="mt-1 text-[12.5px] text-[#4a5b6d]">
                  Any customer URL needing manual team delivery will appear here automatically.
                </p>
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left text-[13px]">
                  <thead>
                    <tr className="border-b border-[#e5e5e5] bg-[#f8f8f8] text-[11px] font-bold uppercase tracking-[0.05em] text-[#4a5b6d]">
                      <th className="px-4 py-3">Customer / User</th>
                      <th className="px-4 py-3">Submitted URL</th>
                      <th className="px-4 py-3">Stopped Stage</th>
                      <th className="px-4 py-3">Internal Diagnostic Reason</th>
                      <th className="px-4 py-3">Submitted</th>
                      <th className="px-4 py-3 text-right">Delivery Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {deliveryQueue.map((item) => (
                      <tr
                        key={item.run_id}
                        className="border-b border-[#e5e5e5] last:border-b-0 hover:bg-[#fffaf5]/60"
                      >
                        <td className="px-4 py-3 align-top">
                          <div className="font-bold text-black">{item.owner_user_id}</div>
                          {item.owner_email && (
                            <div className="text-[11.5px] text-[#4a5b6d]">{item.owner_email}</div>
                          )}
                          {item.company_website && (
                            <div className="text-[11px] text-[#4a5b6d]">{item.company_website}</div>
                          )}
                        </td>
                        <td className="px-4 py-3 align-top">
                          <div className="font-semibold text-black">
                            {item.retailer_name || item.domain}
                          </div>
                          <a
                            href={safeHttpUrl(item.input_url)}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex max-w-[280px] items-center gap-1 truncate text-[11.5px] text-[#d36500] hover:underline"
                          >
                            <span className="truncate">{item.input_url}</span>
                            <ExternalLink className="h-3 w-3 shrink-0" />
                          </a>
                        </td>
                        <td className="px-4 py-3 align-top">
                          <span className="rounded bg-[#f2f3f5] px-2 py-0.5 text-[11px] font-bold uppercase text-[#212121]">
                            {item.stopped_at_stage || 'discover'}
                          </span>
                        </td>
                        <td className="px-4 py-3 align-top">
                          <p className="max-w-[340px] text-[12px] leading-snug text-[#4a5b6d]">
                            {item.internal_reason || 'Paused mid-run'}
                          </p>
                        </td>
                        <td className="px-4 py-3 align-top text-[12px] text-[#4a5b6d]">
                          {formatDate(item.created_at)}
                        </td>
                        <td className="px-4 py-3 align-top text-right">
                          <div className="inline-flex items-center justify-end gap-2">
                            <select
                              value={item.delivery_status}
                              onChange={(e) =>
                                handleDeliveryStatusChange(
                                  item.run_id,
                                  e.target.value as DeliveryStatus
                                )
                              }
                              className={`rounded-[5px] border px-2.5 py-1.5 text-[12px] font-bold focus:outline-none ${
                                item.delivery_status === 'delivered'
                                  ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
                                  : item.delivery_status === 'in_progress'
                                    ? 'border-amber-200 bg-amber-50 text-amber-800'
                                    : 'border-[#ff7a00]/40 bg-[#fff7f2] text-[#d36500]'
                              }`}
                            >
                              <option value="pending">Pending</option>
                              <option value="in_progress">In Progress</option>
                              <option value="delivered">Delivered</option>
                            </select>
                            <button
                              type="button"
                              onClick={() =>
                                setDeleteRunTarget({
                                  run_id: item.run_id,
                                  retailer_name: item.retailer_name || item.domain || item.run_id,
                                  owner_user_id: item.owner_user_id,
                                  status: 'assisted_followup',
                                })
                              }
                              title={`Permanently delete run ${item.run_id}`}
                              className="inline-flex items-center gap-1 rounded-[5px] border border-red-200 bg-white px-2.5 py-1.5 text-[12px] font-semibold text-red-600 transition-colors hover:bg-red-50 hover:text-red-700"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                              <span>Delete</span>
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </div>

      {/* CREATE USER MODAL */}
      {createOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/35 p-4 backdrop-blur-[1px]">
          <div className="w-full max-w-[480px] rounded-[20px] border border-[#e5e5e5] bg-white p-6 shadow-2xl sm:p-7">
            <div className="flex items-start justify-between gap-3">
              <div>
                <h2 className="font-editorial text-[24px] font-semibold text-black">
                  Create New User
                </h2>
                <p className="mt-0.5 text-[12.5px] text-[#4a5b6d]">
                  Enter an email ID — User ID &amp; password are generated automatically and logged to
                  your Google Sheet.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setCreateOpen(false)}
                className="rounded p-1 text-[#4a5b6d] hover:bg-[#f2f3f5] hover:text-black"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <form onSubmit={handleCreateUserSubmit} className="mt-5 space-y-4">
              <div>
                <div className="mb-1.5 flex items-center justify-between gap-2">
                  <label
                    htmlFor="admin-create-email"
                    className="block text-[11px] font-bold uppercase tracking-[0.08em] text-[#4a5b6d]"
                  >
                    Mail ID *
                  </label>
                  <span className="inline-flex items-center gap-1 rounded-[4px] border border-[#ff7a00]/25 bg-[#fff7f2] px-1.5 py-0.5 text-[10px] font-bold text-[#d36500]">
                    <Building2 className="h-3 w-3 text-[#ff7a00]" />
                    Official Email Recommended
                  </span>
                </div>
                <div className="relative flex items-center">
                  <Mail className="pointer-events-none absolute left-3 h-4 w-4 text-[#4a5b6d]" />
                  <input
                    id="admin-create-email"
                    type="email"
                    required
                    autoFocus
                    value={newEmail}
                    onChange={(e) => {
                      setNewEmail(e.target.value);
                      if (createError) setCreateError(null);
                    }}
                    placeholder="name@company.com"
                    className="w-full rounded-[8px] border border-[#d4d4d4] bg-[#fafafa] py-2.5 pl-9 pr-3 text-[13.5px] text-black focus:border-[#ff7a00] focus:bg-white focus:outline-none focus:ring-2 focus:ring-[#ff7a00]/15"
                  />
                </div>
              </div>

              {isPersonalEmail(newEmail) && (
                <div className="flex items-start gap-2 rounded-[8px] border border-amber-200 bg-amber-50 px-3 py-2 text-[12px] text-amber-900">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
                  <span>
                    This looks like a personal email domain. Official company emails are
                    recommended, though you can still create this account.
                  </span>
                </div>
              )}

              {/* Special Access Toggle (OFF by default) */}
              <div className="flex items-center justify-between gap-4 rounded-[10px] border border-[#e5e5e5] bg-[#f8f8f8] px-4 py-3">
                <div>
                  <p className="text-[13px] font-bold text-black">Special Access</p>
                  <p className="text-[11.5px] text-[#4a5b6d]">
                    Off by default (1 run limit). Turn on to allow unlimited runs.
                  </p>
                </div>
                <button
                  type="button"
                  role="switch"
                  aria-checked={newSpecialAccess}
                  onClick={() => setNewSpecialAccess((prev) => !prev)}
                  className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer rounded-full border-2 border-transparent transition-colors ${
                    newSpecialAccess ? 'bg-[#ff7a00]' : 'bg-[#cccccc]'
                  }`}
                >
                  <span
                    className={`pointer-events-none inline-block h-5 w-5 transform rounded-full bg-white shadow transition-transform ${
                      newSpecialAccess ? 'translate-x-5' : 'translate-x-0'
                    }`}
                  />
                </button>
              </div>

              {/* Send Login Email Toggle */}
              <div className="flex items-center justify-between gap-4 rounded-[10px] border border-[#e5e5e5] bg-[#f8f8f8] px-4 py-3">
                <div>
                  <p className="text-[13px] font-bold text-black">Send login details via email</p>
                  <p className="text-[11.5px] text-[#4a5b6d]">
                    {emailStatus?.configured
                      ? 'Automatically emails the User ID, password, and portal link.'
                      : 'Configure SMTP in .env to enable automated sending.'}
                  </p>
                </div>
                <button
                  type="button"
                  role="switch"
                  aria-checked={newSendEmail}
                  onClick={() => setNewSendEmail((prev) => !prev)}
                  className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer rounded-full border-2 border-transparent transition-colors ${
                    newSendEmail ? 'bg-[#ff7a00]' : 'bg-[#cccccc]'
                  }`}
                >
                  <span
                    className={`pointer-events-none inline-block h-5 w-5 transform rounded-full bg-white shadow transition-transform ${
                      newSendEmail ? 'translate-x-5' : 'translate-x-0'
                    }`}
                  />
                </button>
              </div>

              {createError && (
                <div className="rounded-[6px] border border-red-200 bg-red-50 px-3 py-2 text-[12.5px] font-medium text-red-700">
                  {createError}
                </div>
              )}

              <div className="flex items-center justify-end gap-2.5 pt-2">
                <button
                  type="button"
                  onClick={() => setCreateOpen(false)}
                  className="rounded-[6px] border border-[#e5e5e5] px-4 py-2 text-[13px] font-semibold text-[#4a5b6d] hover:bg-[#f2f3f5]"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={creatingUser}
                  className="rounded-[6px] bg-[#ff7a00] px-5 py-2 text-[13px] font-bold text-white hover:bg-[#e56d00] disabled:opacity-60"
                >
                  {creatingUser ? 'Creating...' : 'Create User'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* ONE-TIME CREDENTIAL REVEAL MODAL */}
      {credentialReveal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/35 p-4 backdrop-blur-[1px]">
          <div className="w-full max-w-[460px] rounded-[20px] border border-[#e5e5e5] bg-white p-6 shadow-2xl sm:p-7">
            <span className="inline-flex items-center gap-1.5 rounded-[3px] bg-emerald-50 px-2.5 py-1 text-[11px] font-bold uppercase tracking-wider text-emerald-700">
              <CheckCircle2 className="h-3.5 w-3.5" />
              {credentialReveal.title}
            </span>

            <p className="mt-3 text-[13.5px] text-[#4a5b6d]">
              Save or share these login details with the user.{' '}
              {credentialReveal.sheetSynced
                ? 'They have also been logged to your Google Sheet.'
                : credentialReveal.sheetError
                  ? `Local account saved (Google Sheet note: ${credentialReveal.sheetError}).`
                  : 'Local account saved.'}
            </p>

            {credentialReveal.emailSent ? (
              <div className="mt-3 flex items-center gap-2 rounded-[8px] border border-emerald-200 bg-emerald-50 px-3 py-2 text-[12px] font-medium text-emerald-800">
                <Mail className="h-4 w-4 shrink-0 text-emerald-600" />
                <span>Login email sent to {credentialReveal.email}.</span>
              </div>
            ) : credentialReveal.emailError ? (
              <div className="mt-3 flex items-start gap-2 rounded-[8px] border border-amber-200 bg-amber-50 px-3 py-2 text-[12px] text-amber-900">
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
                <span>Email not sent: {credentialReveal.emailError}</span>
              </div>
            ) : null}

            <div className="mt-4 space-y-2.5 rounded-[12px] border border-[#e5e5e5] bg-[#f8f8f8] p-4">
              <div className="flex items-center justify-between gap-2">
                <div>
                  <span className="block text-[10.5px] font-bold uppercase text-[#4a5b6d]">
                    User ID
                  </span>
                  <span className="font-mono text-[14px] font-bold text-black">
                    {credentialReveal.userId}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => handleCopy('uid', credentialReveal.userId)}
                  className="inline-flex items-center gap-1 rounded border border-[#d4d4d4] bg-white px-2.5 py-1 text-[11.5px] font-semibold text-black hover:border-[#ff7a00]"
                >
                  {copiedField === 'uid' ? (
                    <Check className="h-3.5 w-3.5 text-emerald-600" />
                  ) : (
                    <ClipboardCopy className="h-3.5 w-3.5" />
                  )}
                  <span>{copiedField === 'uid' ? 'Copied' : 'Copy'}</span>
                </button>
              </div>

              <div className="flex items-center justify-between gap-2 border-t border-[#e5e5e5] pt-2.5">
                <div>
                  <span className="block text-[10.5px] font-bold uppercase text-[#4a5b6d]">
                    Password
                  </span>
                  <span className="font-mono text-[14px] font-bold text-black">
                    {credentialReveal.password}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => handleCopy('pw', credentialReveal.password)}
                  className="inline-flex items-center gap-1 rounded border border-[#d4d4d4] bg-white px-2.5 py-1 text-[11.5px] font-semibold text-black hover:border-[#ff7a00]"
                >
                  {copiedField === 'pw' ? (
                    <Check className="h-3.5 w-3.5 text-emerald-600" />
                  ) : (
                    <ClipboardCopy className="h-3.5 w-3.5" />
                  )}
                  <span>{copiedField === 'pw' ? 'Copied' : 'Copy'}</span>
                </button>
              </div>
            </div>

            <div className="mt-5 flex flex-wrap items-center justify-end gap-2">
              {credentialReveal.email && !credentialReveal.emailSent && (
                <button
                  type="button"
                  disabled={sendingEmailUserId === credentialReveal.userId}
                  onClick={handleSendRevealEmail}
                  className="inline-flex items-center gap-1.5 rounded-[6px] border border-[#ff7a00] bg-[#fff7f2] px-4 py-2 text-[13px] font-bold text-[#d36500] hover:bg-[#ffedd5] disabled:opacity-60"
                >
                  <Mail className="h-3.5 w-3.5" />
                  <span>
                    {sendingEmailUserId === credentialReveal.userId
                      ? 'Sending...'
                      : credentialReveal.emailError
                        ? 'Retry Email'
                        : 'Send Login Email'}
                  </span>
                </button>
              )}
              <button
                type="button"
                onClick={() => setCredentialReveal(null)}
                className="rounded-[6px] bg-[#ff7a00] px-5 py-2 text-[13px] font-bold text-white hover:bg-[#e56d00]"
              >
                Done
              </button>
            </div>
          </div>
        </div>
      )}

      {/* TEST EMAIL MODAL */}
      {testEmailOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/35 p-4 backdrop-blur-[1px]">
          <div className="w-full max-w-[440px] rounded-[20px] border border-[#e5e5e5] bg-white p-6 shadow-2xl sm:p-7">
            <div className="flex items-start justify-between gap-3">
              <div>
                <h2 className="font-editorial text-[22px] font-semibold text-black">
                  Verify Server Email Setup
                </h2>
                <p className="mt-0.5 text-[12.5px] text-[#4a5b6d]">
                  Send a test email to confirm your `.env` SMTP credentials work.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setTestEmailOpen(false)}
                className="rounded p-1 text-[#4a5b6d] hover:bg-[#f2f3f5] hover:text-black"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <form onSubmit={handleSendTestEmailSubmit} className="mt-4 space-y-3.5">
              <div>
                <label
                  htmlFor="admin-test-email"
                  className="mb-1 block text-[11px] font-bold uppercase tracking-[0.08em] text-[#4a5b6d]"
                >
                  Recipient Email *
                </label>
                <input
                  id="admin-test-email"
                  type="email"
                  required
                  autoFocus
                  value={testEmailAddress}
                  onChange={(e) => setTestEmailAddress(e.target.value)}
                  placeholder="you@company.com"
                  className="w-full rounded-[8px] border border-[#d4d4d4] bg-[#fafafa] px-3 py-2.5 text-[13.5px] text-black focus:border-[#ff7a00] focus:bg-white focus:outline-none"
                />
              </div>

              {testEmailResult && (
                <div
                  className={`rounded-[8px] border px-3 py-2 text-[12.5px] font-medium ${
                    testEmailResult.ok
                      ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                      : 'border-red-200 bg-red-50 text-red-700'
                  }`}
                >
                  {testEmailResult.message}
                </div>
              )}

              <div className="flex items-center justify-end gap-2 pt-1">
                <button
                  type="button"
                  onClick={() => setTestEmailOpen(false)}
                  className="rounded-[6px] border border-[#e5e5e5] px-4 py-2 text-[13px] font-semibold text-[#4a5b6d] hover:bg-[#f2f3f5]"
                >
                  Close
                </button>
                <button
                  type="submit"
                  disabled={sendingTestEmail}
                  className="inline-flex items-center gap-1.5 rounded-[6px] bg-[#ff7a00] px-4 py-2 text-[13px] font-bold text-white hover:bg-[#e56d00] disabled:opacity-60"
                >
                  <Mail className="h-3.5 w-3.5" />
                  <span>{sendingTestEmail ? 'Sending...' : 'Send Test Email'}</span>
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* DELETE RUN CONFIRMATION MODAL */}
      {deleteRunTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-[1px]"
          onClick={() => {
            if (!deletingTargetId) setDeleteRunTarget(null);
          }}
        >
          <div
            className="w-full max-w-[460px] rounded-[20px] border border-red-200 bg-white p-6 shadow-2xl sm:p-7"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-3">
              <span className="inline-flex items-center gap-1.5 rounded-[4px] border border-red-200 bg-red-50 px-2.5 py-1 text-[11px] font-bold uppercase tracking-wider text-red-700">
                <AlertTriangle className="h-3.5 w-3.5" />
                Permanent Deletion
              </span>
              <button
                type="button"
                disabled={Boolean(deletingTargetId)}
                onClick={() => setDeleteRunTarget(null)}
                className="rounded p-1 text-[#4a5b6d] hover:bg-[#f2f3f5] hover:text-black disabled:opacity-50"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <h2 className="mt-3 font-editorial text-[22px] font-semibold text-black">
              Delete Run Permanently?
            </h2>
            <p className="mt-1.5 text-[13px] leading-relaxed text-[#4a5b6d]">
              This will permanently remove the run, saved Dark Data report, HTML export, workbooks,
              and queue records. If the run is currently active, it will be stopped first.{' '}
              <strong className="text-red-700">This action cannot be undone.</strong>
            </p>

            <div className="mt-4 space-y-1.5 rounded-[12px] border border-[#e5e5e5] bg-[#f8f8f8] p-3.5 text-[12.5px]">
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-[#4a5b6d]">Retailer</span>
                <span className="font-bold text-black">{deleteRunTarget.retailer_name}</span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-[#4a5b6d]">Run ID</span>
                <span className="font-mono text-[12px] font-semibold text-black">
                  {deleteRunTarget.run_id}
                </span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-[#4a5b6d]">Owner</span>
                <span className="font-semibold text-black">{deleteRunTarget.owner_user_id}</span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-[#4a5b6d]">Status</span>
                <span className="font-semibold uppercase text-black">{deleteRunTarget.status}</span>
              </div>
            </div>

            <div className="mt-5 flex items-center justify-end gap-2.5">
              <button
                type="button"
                disabled={Boolean(deletingTargetId)}
                onClick={() => setDeleteRunTarget(null)}
                className="rounded-[6px] border border-[#e5e5e5] px-4 py-2 text-[13px] font-semibold text-[#4a5b6d] hover:bg-[#f2f3f5] disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={deletingTargetId === deleteRunTarget.run_id}
                onClick={handleConfirmDeleteRun}
                className="inline-flex items-center gap-1.5 rounded-[6px] bg-red-600 px-4 py-2 text-[13px] font-bold text-white hover:bg-red-700 disabled:opacity-60"
              >
                <Trash2 className="h-3.5 w-3.5" />
                <span>
                  {deletingTargetId === deleteRunTarget.run_id
                    ? 'Deleting...'
                    : 'Delete Run Permanently'}
                </span>
              </button>
            </div>
          </div>
        </div>
      )}

      {/* DELETE USER CONFIRMATION MODAL */}
      {deleteUserTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-[1px]"
          onClick={() => {
            if (!deletingTargetId) setDeleteUserTarget(null);
          }}
        >
          <div
            className="w-full max-w-[470px] rounded-[20px] border border-red-200 bg-white p-6 shadow-2xl sm:p-7"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-3">
              <span className="inline-flex items-center gap-1.5 rounded-[4px] border border-red-200 bg-red-50 px-2.5 py-1 text-[11px] font-bold uppercase tracking-wider text-red-700">
                <AlertTriangle className="h-3.5 w-3.5" />
                Permanent Account Deletion
              </span>
              <button
                type="button"
                disabled={Boolean(deletingTargetId)}
                onClick={() => setDeleteUserTarget(null)}
                className="rounded p-1 text-[#4a5b6d] hover:bg-[#f2f3f5] hover:text-black disabled:opacity-50"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <h2 className="mt-3 font-editorial text-[22px] font-semibold text-black">
              Delete User Permanently?
            </h2>
            <p className="mt-1.5 text-[13px] leading-relaxed text-[#4a5b6d]">
              This will permanently delete this user account, revoke any active sessions immediately,
              and mark their Google Sheet row as Deleted.{' '}
              <strong className="text-red-700">This action cannot be undone.</strong>
            </p>

            <div className="mt-4 space-y-1.5 rounded-[12px] border border-[#e5e5e5] bg-[#f8f8f8] p-3.5 text-[12.5px]">
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-[#4a5b6d]">User ID</span>
                <span className="font-mono font-bold text-black">{deleteUserTarget.user_id}</span>
              </div>
              {deleteUserTarget.email && (
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-[#4a5b6d]">Email</span>
                  <span className="font-semibold text-black">{deleteUserTarget.email}</span>
                </div>
              )}
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-[#4a5b6d]">Access</span>
                <span className="font-semibold text-black">
                  {deleteUserTarget.special_access ? 'Special (Unlimited)' : 'Standard (1 Run)'}
                </span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-[#4a5b6d]">Runs Created</span>
                <span className="font-bold text-black">{deleteUserTarget.runs_used}</span>
              </div>
            </div>

            <label className="mt-4 flex cursor-pointer items-start gap-2.5 rounded-[10px] border border-red-200/80 bg-red-50/50 px-3.5 py-3 text-[12.5px] text-[#212121]">
              <input
                type="checkbox"
                checked={deleteUserIncludeRuns}
                onChange={(e) => setDeleteUserIncludeRuns(e.target.checked)}
                className="mt-0.5 h-4 w-4 rounded border-red-300 text-red-600 focus:ring-red-500"
              />
              <span>
                <strong className="font-bold text-black">
                  Also permanently delete this user&apos;s {deleteUserTarget.runs_used} owned run(s)
                  &amp; reports
                </strong>
                <span className="mt-0.5 block text-[11.5px] text-[#4a5b6d]">
                  Leave unchecked to keep existing dashboards archived in All Runs.
                </span>
              </span>
            </label>

            <div className="mt-5 flex items-center justify-end gap-2.5">
              <button
                type="button"
                disabled={Boolean(deletingTargetId)}
                onClick={() => setDeleteUserTarget(null)}
                className="rounded-[6px] border border-[#e5e5e5] px-4 py-2 text-[13px] font-semibold text-[#4a5b6d] hover:bg-[#f2f3f5] disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={deletingTargetId === deleteUserTarget.user_id}
                onClick={handleConfirmDeleteUser}
                className="inline-flex items-center gap-1.5 rounded-[6px] bg-red-600 px-4 py-2 text-[13px] font-bold text-white hover:bg-red-700 disabled:opacity-60"
              >
                <Trash2 className="h-3.5 w-3.5" />
                <span>
                  {deletingTargetId === deleteUserTarget.user_id
                    ? 'Deleting...'
                    : 'Delete User Permanently'}
                </span>
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
