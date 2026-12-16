import React, { useCallback, useEffect, useState } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import {
  ApiError,
  fetchAuthMe,
  fetchDashboardData,
  fetchDashboards,
  loginUser,
  logoutUser,
  pollJob,
  signupUser,
  startUrlAnalysis,
  submitBrandApprovals,
} from './api';
import type {
  ApprovalUpdatePayload,
  AuthUser,
  DashboardDataset,
  DashboardSummaryCard,
  ScrapeJobState,
} from './types';
import { Navbar } from './components/Navbar';
import { Footer } from './components/Footer';
import { SavedReportsDrawer } from './components/SavedReportsDrawer';
import { LoginView } from './views/LoginView';
import { AdminPortalView } from './views/AdminPortalView';
import { HomeView } from './views/HomeView';
import { AgenticProgressView } from './views/AgenticProgressView';
import { DashboardView } from './views/DashboardView';

type ViewMode = 'login' | 'home' | 'running' | 'dashboard' | 'admin';

export const App: React.FC = () => {
  const [authBooting, setAuthBooting] = useState<boolean>(true);
  const [authRequired, setAuthRequired] = useState<boolean>(true);
  const [authUser, setAuthUser] = useState<AuthUser | null>(null);
  const [supportContactEmail, setSupportContactEmail] = useState<string>('');
  const [selfSignupEnabled, setSelfSignupEnabled] = useState<boolean>(true);
  const [loginSubmitting, setLoginSubmitting] = useState<boolean>(false);
  const [loginError, setLoginError] = useState<string | null>(null);

  const [view, setView] = useState<ViewMode>('home');
  const [dashboards, setDashboards] = useState<DashboardSummaryCard[]>([]);
  const [loadingDashboards, setLoadingDashboards] = useState<boolean>(true);
  const [savedOpen, setSavedOpen] = useState<boolean>(false);

  const [submittingUrl, setSubmittingUrl] = useState<boolean>(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [activeJob, setActiveJob] = useState<ScrapeJobState | null>(null);

  const [activeDataset, setActiveDataset] = useState<DashboardDataset | null>(null);
  const [loadingDataset, setLoadingDataset] = useState<boolean>(false);
  const [savingApprovals, setSavingApprovals] = useState<boolean>(false);
  const [toastMessage, setToastMessage] = useState<string | null>(null);

  const handleSessionExpired = useCallback(() => {
    setAuthUser(null);
    setActiveDataset(null);
    setActiveJob(null);
    setDashboards([]);
    setSavedOpen(false);
    setView('login');
  }, []);

  const refreshAuthUser = useCallback(async () => {
    try {
      const me = await fetchAuthMe();
      setAuthRequired(me.auth_required);
      setSupportContactEmail(me.support_contact_email || '');
      setSelfSignupEnabled(me.self_signup_enabled ?? true);
      if (me.user) {
        setAuthUser(me.user);
      } else if (me.auth_required) {
        handleSessionExpired();
      }
      return me;
    } catch {
      return null;
    }
  }, [handleSessionExpired]);

  const refreshDashboards = useCallback(async () => {
    try {
      const list = await fetchDashboards();
      setDashboards(list);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        handleSessionExpired();
      }
    } finally {
      setLoadingDashboards(false);
    }
  }, [handleSessionExpired]);

  const openDashboard = useCallback(
    async (runId: string) => {
      setLoadingDataset(true);
      setSubmitError(null);
      try {
        const data = await fetchDashboardData(runId);
        setActiveDataset(data);
        setView('dashboard');
        window.location.hash = `dashboard/${encodeURIComponent(runId)}`;
        window.scrollTo({ top: 0, behavior: 'smooth' });
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          handleSessionExpired();
          return;
        }
        setSubmitError(err instanceof Error ? err.message : 'Could not open dashboard');
        setView(authUser?.role === 'admin' ? 'admin' : 'home');
      } finally {
        setLoadingDataset(false);
      }
    },
    [authUser?.role, handleSessionExpired]
  );

  // Check session on startup before showing portal content
  useEffect(() => {
    let active = true;
    const init = async () => {
      try {
        const me = await fetchAuthMe();
        if (!active) return;
        setAuthRequired(me.auth_required);
        setSupportContactEmail(me.support_contact_email || '');
        setSelfSignupEnabled(me.self_signup_enabled ?? true);
        if (me.auth_required && !me.user) {
          setAuthUser(null);
          setView('login');
          setLoadingDashboards(false);
          return;
        }
        setAuthUser(me.user);
        await refreshDashboards();
        if (!active) return;

        const hash = window.location.hash || '';
        if (hash.startsWith('#dashboard/')) {
          const runId = decodeURIComponent(hash.slice('#dashboard/'.length));
          if (runId) {
            await openDashboard(runId);
            return;
          }
        }
        if (me.user?.role === 'admin' && hash !== '#home') {
          setView('admin');
        } else {
          setView('home');
        }
      } catch {
        if (active) {
          setView('login');
          setLoadingDashboards(false);
        }
      } finally {
        if (active) setAuthBooting(false);
      }
    };
    init();
    return () => {
      active = false;
    };
  }, [openDashboard, refreshDashboards]);

  // Poll active multi-agent job cleanly
  useEffect(() => {
    if (view !== 'running' || !activeJob) return;
    if (
      activeJob.status === 'completed' ||
      activeJob.status === 'failed' ||
      activeJob.status === 'cancelled' ||
      activeJob.team_followup
    ) {
      return;
    }

    let consecutiveErrors = 0;
    const timer = window.setInterval(async () => {
      try {
        const next = await pollJob(activeJob.job_id);
        consecutiveErrors = 0;
        setActiveJob(next);
        if (next.status === 'completed') {
          window.clearInterval(timer);
          await refreshAuthUser();
          await refreshDashboards();
          await openDashboard(next.run_id);
        } else if (next.status === 'failed' || next.status === 'cancelled' || next.team_followup) {
          window.clearInterval(timer);
          await refreshAuthUser();
        }
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          window.clearInterval(timer);
          handleSessionExpired();
          return;
        }
        consecutiveErrors += 1;
        const isNotFound = err instanceof Error && /not found|404/i.test(err.message);
        if (isNotFound || consecutiveErrors >= 5) {
          window.clearInterval(timer);
          setActiveJob((prev) =>
            prev
              ? { ...prev, status: 'failed', team_followup: true, error: null }
              : prev
          );
          await refreshAuthUser();
        }
      }
    }, 1500);

    return () => window.clearInterval(timer);
  }, [activeJob, handleSessionExpired, openDashboard, refreshAuthUser, refreshDashboards, view]);

  const handleLogin = async (userId: string, password: string) => {
    setLoginSubmitting(true);
    setLoginError(null);
    try {
      const res = await loginUser(userId, password);
      setAuthUser(res.user);
      setSupportContactEmail(res.support_contact_email || '');
      setLoadingDashboards(true);
      await refreshDashboards();
      setView(res.user.role === 'admin' ? 'admin' : 'home');
      window.location.hash = '';
      window.scrollTo({ top: 0, behavior: 'smooth' });
    } catch (err) {
      setLoginError(err instanceof Error ? err.message : 'Unable to sign in');
    } finally {
      setLoginSubmitting(false);
    }
  };

  const handleLogout = async () => {
    try {
      await logoutUser();
    } catch {
      // Ignore network issues on logout
    }
    window.location.hash = '';
    handleSessionExpired();
  };

  const handleAnalyzeUrl = async (url: string) => {
    setSubmittingUrl(true);
    setSubmitError(null);
    try {
      const job = await startUrlAnalysis(url);
      setActiveJob(job);
      setView('running');
      window.location.hash = `running/${encodeURIComponent(job.job_id)}`;
      window.scrollTo({ top: 0, behavior: 'smooth' });
      await refreshAuthUser();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        handleSessionExpired();
        return;
      }
      await refreshAuthUser();
      setSubmitError(err instanceof Error ? err.message : 'Unable to start catalog analysis');
    } finally {
      setSubmittingUrl(false);
    }
  };

  const handleGoHome = () => {
    if (authRequired && !authUser) {
      setView('login');
      return;
    }
    setView('home');
    setSubmitError(null);
    window.location.hash = '';
    refreshDashboards();
    refreshAuthUser();
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const handleOpenAdmin = () => {
    if (authUser?.role !== 'admin') return;
    setView('admin');
    setSubmitError(null);
    window.location.hash = 'admin';
    refreshDashboards();
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const handleApplyApprovals = async (updates: ApprovalUpdatePayload[]) => {
    if (!activeDataset) return;
    const prevAfter = activeDataset.summary_metrics.kpi1.after_pct;
    setSavingApprovals(true);
    try {
      const updated = await submitBrandApprovals(activeDataset.meta.run_id, updates);
      setActiveDataset(updated);
      refreshDashboards();
      const nextAfter = updated.summary_metrics.kpi1.after_pct;
      const liftMsg =
        nextAfter !== prevAfter
          ? `Coverage lifted from ${prevAfter}% to ${nextAfter}%.`
          : `Catalog enriched and metrics recalculated.`;
      setToastMessage(`Review saved. ${liftMsg}`);
      window.setTimeout(() => setToastMessage(null), 5000);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        handleSessionExpired();
      } else {
        throw err;
      }
    } finally {
      setSavingApprovals(false);
    }
  };

  if (authBooting) {
    return (
      <div className="flex min-h-screen flex-col items-center justify-center bg-[#f8f8f8] text-black">
        <div className="h-8 w-8 animate-spin rounded-full border-2 border-[#ff7a00] border-t-transparent" />
        <p className="mt-3 text-[13px] font-semibold text-[#4a5b6d]">
          Loading Dark Data Solution...
        </p>
      </div>
    );
  }

  return (
    <div className="flex min-h-screen flex-col bg-white text-black">
      {view !== 'login' && (
        <Navbar
          onGoHome={handleGoHome}
          onOpenSaved={() => {
            refreshDashboards();
            setSavedOpen(true);
          }}
          onOpenAdmin={handleOpenAdmin}
          onLogout={handleLogout}
          currentUser={authUser}
          savedCount={dashboards.length}
          activeView={view}
        />
      )}

      <div className="flex-1">
        {loadingDataset && view !== 'dashboard' ? (
          <div className="flex min-h-[420px] items-center justify-center bg-[#f8f8f8]">
            <div className="text-center">
              <div className="mx-auto h-8 w-8 animate-spin rounded-full border-2 border-[#ff7a00] border-t-transparent" />
              <p className="mt-3 text-[13px] font-semibold text-[#4a5b6d]">
                Loading Store Intelligence Dashboard...
              </p>
            </div>
          </div>
        ) : (
          <AnimatePresence mode="wait">
            {view === 'login' && (
              <motion.div
                key="login"
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                transition={{ duration: 0.25 }}
              >
                <LoginView
                  onLogin={handleLogin}
                  onSignup={signupUser}
                  selfSignupEnabled={selfSignupEnabled}
                  submitting={loginSubmitting}
                  error={loginError}
                />
              </motion.div>
            )}

            {view === 'admin' && authUser?.role === 'admin' && (
              <motion.div
                key="admin"
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                transition={{ duration: 0.25 }}
              >
                <AdminPortalView
                  onOpenDashboard={openDashboard}
                  onStartNewAnalysis={handleGoHome}
                  onAuthError={handleSessionExpired}
                  onRunsChanged={refreshDashboards}
                />
              </motion.div>
            )}

            {view === 'home' && (
              <motion.div
                key="home"
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                transition={{ duration: 0.25 }}
              >
                <HomeView
                  onAnalyzeUrl={handleAnalyzeUrl}
                  submitting={submittingUrl}
                  error={submitError}
                  dashboards={dashboards}
                  onOpenDashboard={openDashboard}
                  loadingDashboards={loadingDashboards}
                  currentUser={authUser}
                  supportContactEmail={supportContactEmail}
                />
              </motion.div>
            )}

            {view === 'running' && activeJob && (
              <motion.div
                key="running"
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                transition={{ duration: 0.25 }}
              >
                <AgenticProgressView job={activeJob} onCancelToHome={handleGoHome} />
              </motion.div>
            )}

            {view === 'dashboard' && activeDataset && (
              <motion.div
                key={`dash-${activeDataset.meta.run_id}`}
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                transition={{ duration: 0.25 }}
              >
                <DashboardView
                  dataset={activeDataset}
                  onApplyApprovals={handleApplyApprovals}
                  savingApprovals={savingApprovals}
                  toastMessage={toastMessage}
                />
              </motion.div>
            )}
          </AnimatePresence>
        )}
      </div>

      <Footer />

      {view !== 'login' && (
        <SavedReportsDrawer
          open={savedOpen}
          onClose={() => setSavedOpen(false)}
          dashboards={dashboards}
          activeRunId={activeDataset?.meta.run_id ?? null}
          onSelectRun={openDashboard}
          loading={loadingDashboards}
        />
      )}
    </div>
  );
};

export default App;
