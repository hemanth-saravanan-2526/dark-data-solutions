import React, { useMemo, useState } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import { ArrowRight, Search, Sparkles, X } from 'lucide-react';
import type { DashboardSummaryCard } from '../types';
import { RetailerLogo } from './RetailerLogo';

interface SavedReportsDrawerProps {
  open: boolean;
  onClose: () => void;
  dashboards: DashboardSummaryCard[];
  activeRunId: string | null;
  onSelectRun: (runId: string) => void;
  loading?: boolean;
}

export const SavedReportsDrawer: React.FC<SavedReportsDrawerProps> = ({
  open,
  onClose,
  dashboards,
  activeRunId,
  onSelectRun,
  loading = false,
}) => {
  const [query, setQuery] = useState('');

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return dashboards;
    return dashboards.filter(
      (d) =>
        d.retailer_name.toLowerCase().includes(q) ||
        d.category_name.toLowerCase().includes(q) ||
        d.domain.toLowerCase().includes(q) ||
        d.run_id.toLowerCase().includes(q)
    );
  }, [dashboards, query]);

  return (
    <AnimatePresence>
      {open && (
        <>
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.2 }}
            onClick={onClose}
            className="fixed inset-0 z-50 bg-black/25 backdrop-blur-[1px]"
          />
          <motion.aside
            initial={{ x: '100%' }}
            animate={{ x: 0 }}
            exit={{ x: '100%' }}
            transition={{ type: 'spring', damping: 28, stiffness: 280 }}
            className="fixed inset-y-0 right-0 z-50 flex w-full max-w-[460px] flex-col border-l border-[#e5e5e5] bg-white shadow-xl"
          >
            <div className="flex items-center justify-between border-b border-[#e5e5e5] px-6 py-5">
              <div>
                <h2 className="font-editorial text-[22px] font-semibold text-black">
                  Saved Dashboards
                </h2>
                <p className="mt-0.5 text-[13px] text-[#4a5b6d]">
                  Reopen previously generated catalog intelligence reports
                </p>
              </div>
              <button
                type="button"
                onClick={onClose}
                className="rounded-[5px] border border-[#e5e5e5] p-1.5 text-[#4a5b6d] transition-colors hover:bg-[#f2f3f5] hover:text-black"
                aria-label="Close drawer"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="border-b border-[#e5e5e5] bg-[#f8f8f8] px-6 py-3.5">
              <div className="relative">
                <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-[#4a5b6d]" />
                <input
                  type="text"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="Search website, category, or domain..."
                  className="w-full rounded-[5px] border border-[#cccccc] bg-white py-2 pl-9 pr-3 text-[13px] text-black placeholder-[#4a5b6d]/70 focus:border-[#ff7a00] focus:outline-none"
                />
              </div>
            </div>

            <div className="flex-1 space-y-3 overflow-y-auto px-6 py-5">
              {loading ? (
                <div className="space-y-3">
                  {[1, 2, 3].map((k) => (
                    <div
                      key={k}
                      className="h-28 animate-pulse rounded-[14px] border border-[#e5e5e5] bg-[#f8f8f8]"
                    />
                  ))}
                </div>
              ) : filtered.length === 0 ? (
                <div className="rounded-[16px] border border-dashed border-[#cccccc] bg-[#f8f8f8] p-8 text-center">
                  <Sparkles className="mx-auto h-6 w-6 text-[#ff7a00]" />
                  <p className="mt-2 text-[14px] font-semibold text-black">
                    No saved dashboards match
                  </p>
                  <p className="mt-1 text-[12px] text-[#4a5b6d]">
                    Analyze any category URL on the home screen to create your first report.
                  </p>
                </div>
              ) : (
                filtered.map((d) => {
                  const isActive = activeRunId === d.run_id;
                  return (
                    <button
                      key={d.run_id}
                      type="button"
                      onClick={() => {
                        onSelectRun(d.run_id);
                        onClose();
                      }}
                      className={`group w-full rounded-[14px] border p-4 text-left transition-all ${
                        isActive
                          ? 'border-[#d36500] bg-[#fff7f2] shadow-[0_4px_12px_rgba(0,0,0,0.06)]'
                          : 'border-[#e5e5e5] bg-white hover:border-[#adbed0] hover:bg-[#f8f8f8]'
                      }`}
                    >
                      <div className="flex items-start justify-between gap-3">
                        <div className="flex items-center gap-3 min-w-0">
                          <RetailerLogo
                            logoUrl={d.retailer_logo_url}
                            retailerName={d.retailer_name}
                            domain={d.domain}
                            size="md"
                          />
                          <div className="min-w-0">
                            <div className="flex items-center gap-2">
                              <h3 className="truncate text-[15px] font-bold text-black">
                                {d.retailer_name}
                              </h3>
                              <span className="shrink-0 rounded-[3px] bg-[#f2f3f5] px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-[#4a5b6d]">
                                {d.search_mode === 'simulated'
                                  ? 'Offline'
                                  : d.search_mode === 'live'
                                    ? 'Live'
                                    : 'Hybrid'}
                              </span>
                            </div>
                            <p className="truncate text-[12px] font-medium text-[#4a5b6d]">
                              {d.category_name} · {d.domain}
                            </p>
                          </div>
                        </div>
                        <ArrowRight className="mt-1 h-4 w-4 shrink-0 text-[#4a5b6d] transition-transform group-hover:translate-x-0.5 group-hover:text-[#ff7a00]" />
                      </div>

                      <div className="mt-3.5 grid grid-cols-3 gap-2 border-t border-[#e5e5e5]/80 pt-3 text-[12px]">
                        <div>
                          <span className="block text-[10px] font-medium uppercase tracking-wider text-[#4a5b6d]">
                            Coverage Lift
                          </span>
                          <span className="font-bold text-black">
                            {d.kpi1_today_pct}% &rarr;{' '}
                            <span className="text-[#d36500]">{d.kpi1_after_pct}%</span>
                          </span>
                        </div>
                        <div>
                          <span className="block text-[10px] font-medium uppercase tracking-wider text-[#4a5b6d]">
                            Search Lift
                          </span>
                          <span className="font-bold text-black">
                            {d.pilot_found_today}/{d.pilot_total_pairs} &rarr;{' '}
                            {d.pilot_found_after}
                          </span>
                        </div>
                        <div>
                          <span className="block text-[10px] font-medium uppercase tracking-wider text-[#4a5b6d]">
                            Approvals
                          </span>
                          <span
                            className={`font-bold ${
                              d.approval_queue_count > 0
                                ? 'text-[#d36500]'
                                : 'text-emerald-700'
                            }`}
                          >
                            {d.approval_queue_count > 0
                              ? `${d.approval_queue_count} pending`
                              : 'Complete'}
                          </span>
                        </div>
                      </div>
                    </button>
                  );
                })
              )}
            </div>
          </motion.aside>
        </>
      )}
    </AnimatePresence>
  );
};
