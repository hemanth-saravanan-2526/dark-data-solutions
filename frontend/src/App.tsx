import React, { useCallback, useEffect, useState } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import {
  fetchDashboardData,
  fetchDashboards,
  pollJob,
  startUrlAnalysis,
  submitBrandApprovals,
} from './api';
import type {
  ApprovalUpdatePayload,
  DashboardDataset,
  DashboardSummaryCard,
  ScrapeJobState,
} from './types';
import { Navbar } from './components/Navbar';
import { Footer } from './components/Footer';
import { SavedReportsDrawer } from './components/SavedReportsDrawer';
import { HomeView } from './views/HomeView';
import { AgenticProgressView } from './views/AgenticProgressView';
import { DashboardView } from './views/DashboardView';

type ViewMode = 'home' | 'running' | 'dashboard';

export const App: React.FC = () => {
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

  const refreshDashboards = useCallback(async () => {
    try {
      const list = await fetchDashboards();
      setDashboards(list);
    } catch {
      // Ignore transient errors during initial poll
    } finally {
      setLoadingDashboards(false);
    }
  }, []);

  const openDashboard = useCallback(async (runId: string) => {
    setLoadingDataset(true);
    setSubmitError(null);
    try {
      const data = await fetchDashboardData(runId);
      setActiveDataset(data);
      setView('dashboard');
      window.location.hash = `dashboard/${encodeURIComponent(runId)}`;
      window.scrollTo({ top: 0, behavior: 'smooth' });
    } catch (err) {
      setSubmitError(err instanceof Error ? err.message : 'Could not open dashboard');
      setView('home');
    } finally {
      setLoadingDataset(false);
    }
  }, []);

  // Load saved dashboards & honor URL hash deep link on mount
  useEffect(() => {
    refreshDashboards();
    const hash = window.location.hash || '';
    if (hash.startsWith('#dashboard/')) {
      const runId = decodeURIComponent(hash.slice('#dashboard/'.length));
      if (runId) {
        openDashboard(runId);
      }
    }
  }, [openDashboard, refreshDashboards]);

  // Poll active multi-agent job cleanly
  useEffect(() => {
    if (view !== 'running' || !activeJob) return;
    if (activeJob.status === 'completed' || activeJob.status === 'failed' || activeJob.team_followup) {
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
          await refreshDashboards();
          await openDashboard(next.run_id);
        }
      } catch (err) {
        consecutiveErrors += 1;
        const isNotFound = err instanceof Error && /not found|404/i.test(err.message);
        if (isNotFound || consecutiveErrors >= 5) {
          window.clearInterval(timer);
          setActiveJob((prev) =>
            prev
              ? { ...prev, status: 'failed', team_followup: true, error: null }
              : prev
          );
        }
      }
    }, 1500);

    return () => window.clearInterval(timer);
  }, [activeJob, openDashboard, refreshDashboards, view]);

  const handleAnalyzeUrl = async (url: string) => {
    setSubmittingUrl(true);
    setSubmitError(null);
    try {
      const job = await startUrlAnalysis(url);
      setActiveJob(job);
      setView('running');
      window.location.hash = `running/${encodeURIComponent(job.job_id)}`;
      window.scrollTo({ top: 0, behavior: 'smooth' });
    } catch (err) {
      setSubmitError(err instanceof Error ? err.message : 'Unable to start catalog analysis');
    } finally {
      setSubmittingUrl(false);
    }
  };

  const handleGoHome = () => {
    setView('home');
    setSubmitError(null);
    window.location.hash = '';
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
    } finally {
      setSavingApprovals(false);
    }
  };

  return (
    <div className="flex min-h-screen flex-col bg-white text-black">
      <Navbar
        onGoHome={handleGoHome}
        onOpenSaved={() => {
          refreshDashboards();
          setSavedOpen(true);
        }}
        savedCount={dashboards.length}
        activeView={view}
      />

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

      <SavedReportsDrawer
        open={savedOpen}
        onClose={() => setSavedOpen(false)}
        dashboards={dashboards}
        activeRunId={activeDataset?.meta.run_id ?? null}
        onSelectRun={openDashboard}
        loading={loadingDashboards}
      />
    </div>
  );
};

export default App;
