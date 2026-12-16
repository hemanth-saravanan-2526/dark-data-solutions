import React from 'react';
import { motion } from 'framer-motion';
import {
  ArrowDownWideNarrow,
  CheckCircle2,
  FileText,
  LayoutDashboard,
  Loader2,
  Search,
  StopCircle,
  Tag,
  TextSearch,
} from 'lucide-react';
import type { ScrapeJobState } from '../types';
import { RetailerLogo } from '../components/RetailerLogo';
import { LiveThinkingStatus } from '../components/LiveThinkingStatus';
import {
  buildProgressSteps,
  formatStartTime,
  type StepIconId,
} from './progressStepMapper';

interface AgenticProgressViewProps {
  job: ScrapeJobState;
  onCancelToHome: () => void;
}

const STEP_ICONS: Record<StepIconId, React.ComponentType<{ className?: string }>> = {
  sampling: ArrowDownWideNarrow,
  deep_read: FileText,
  dark_data: Search,
  enrichment: Tag,
  search_test: TextSearch,
  impact_report: LayoutDashboard,
};

export const AgenticProgressView: React.FC<AgenticProgressViewProps> = ({
  job,
  onCancelToHome,
}) => {
  const preview = job.retailer_preview || {};
  const displayName = preview.retailer_name || preview.domain || 'Store Category';
  const headingTitle = preview.category_name
    ? `${displayName} · ${preview.category_name}`
    : displayName;
  const isTeamFollowUp = job.status === 'failed' || Boolean(job.team_followup);
  const isCancelled = job.status === 'cancelled';
  const { steps, activeStepNumber } = buildProgressSteps(job);
  const startTime = formatStartTime(job.created_at);

  if (isCancelled) {
    return (
      <div className="min-h-[calc(100vh-140px)] bg-[#f8f8f8] py-12">
        <div className="mx-auto max-w-[720px] px-4 sm:px-6 lg:px-8">
          <motion.div
            initial={{ opacity: 0, y: 12 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.3 }}
            className="rounded-[24px] border border-[#e5e5e5] bg-white p-8 shadow-[0_4px_12px_rgba(0,0,0,0.04)] sm:p-10"
          >
            <span className="inline-flex items-center gap-1.5 rounded-[3px] bg-red-50 px-2.5 py-1 text-[11px] font-bold uppercase tracking-wider text-red-700">
              <StopCircle className="h-3.5 w-3.5 text-red-600" />
              Run Stopped
            </span>

            <h1 className="mt-4 font-editorial text-[26px] font-semibold leading-snug text-black sm:text-[30px]">
              Analysis was stopped
            </h1>
            <p className="mt-2 text-[14.5px] leading-relaxed text-[#4a5b6d]">
              This catalog analysis for <span className="font-semibold text-black">{headingTitle}</span> was stopped by an administrator.
            </p>

            <div className="mt-7">
              <button
                type="button"
                onClick={onCancelToHome}
                className="rounded-[5px] bg-[#ff7a00] px-5 py-2.5 text-[13.5px] font-bold text-white transition-colors hover:bg-[#e56d00]"
              >
                Back to Home
              </button>
            </div>
          </motion.div>
        </div>
      </div>
    );
  }

  if (isTeamFollowUp) {
    return (
      <div className="min-h-[calc(100vh-140px)] bg-[#f8f8f8] py-12">
        <div className="mx-auto max-w-[720px] px-4 sm:px-6 lg:px-8">
          <motion.div
            initial={{ opacity: 0, y: 12 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.35 }}
            className="rounded-[24px] border border-[#e5e5e5] bg-white p-8 shadow-[0_4px_12px_rgba(0,0,0,0.04)] sm:p-10"
          >
            <span className="inline-flex items-center gap-1.5 rounded-[3px] bg-[#fff7f2] px-2.5 py-1 text-[11px] font-bold uppercase tracking-wider text-[#d36500]">
              <CheckCircle2 className="h-3.5 w-3.5 text-[#ff7a00]" />
              Request Received
            </span>

            <div className="mt-5 flex items-center gap-4 min-w-0">
              <RetailerLogo
                logoUrl={preview.logo_url}
                retailerName={displayName}
                domain={preview.domain}
                size="lg"
              />
              <div className="min-w-0">
                <h2 className="truncate font-editorial text-[24px] font-semibold text-black sm:text-[26px]">
                  {headingTitle}
                </h2>
                <p className="truncate text-[13px] text-[#4a5b6d]">{job.url}</p>
              </div>
            </div>

            <div className="my-6 border-t border-[#e5e5e5]" />

            <h1 className="font-editorial text-[26px] font-semibold leading-snug text-black sm:text-[30px]">
              Our team will get back to you soon
            </h1>
            <p className="mt-2.5 text-[15px] leading-relaxed text-[#4a5b6d]">
              Thank you for submitting your catalog. Our team will get back to you with the dark
              data report as soon as possible.
            </p>

            <div className="mt-7">
              <button
                type="button"
                onClick={onCancelToHome}
                className="rounded-[5px] bg-[#ff7a00] px-5 py-2.5 text-[13.5px] font-bold text-white transition-colors hover:bg-[#e56d00]"
              >
                Analyze Another URL
              </button>
            </div>
          </motion.div>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-[calc(100vh-140px)] bg-[#f8f8f8] py-12">
      <div className="mx-auto max-w-[1040px] px-4 sm:px-6 lg:px-8">
        {/* Top Run Overview Card */}
        <motion.div
          initial={{ opacity: 0, y: 12 }}
          animate={{ opacity: 1, y: 0 }}
          className="rounded-[24px] border border-[#e5e5e5] bg-white p-6 sm:p-8 shadow-[0_4px_12px_rgba(0,0,0,0.04)]"
        >
          <div className="flex flex-col justify-between gap-6 sm:flex-row sm:items-center">
            <div className="flex items-center gap-4 min-w-0">
              <RetailerLogo
                logoUrl={preview.logo_url}
                retailerName={displayName}
                domain={preview.domain}
                size="lg"
              />
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="inline-flex items-center gap-1.5 rounded-[3px] bg-[#fff7f2] px-2 py-0.5 text-[11px] font-bold uppercase tracking-wider text-[#d36500]">
                    <span className="h-2 w-2 animate-pulse rounded-full bg-[#ff7a00]" />
                    Analysing Your Category
                  </span>
                  {preview.total_catalog_products ? (
                    <span className="rounded-[3px] bg-[#f2f3f5] px-2 py-0.5 text-[11px] font-semibold text-[#4a5b6d]">
                      {preview.total_catalog_products.toLocaleString()} category products detected
                    </span>
                  ) : null}
                </div>
                <h1 className="mt-1.5 truncate font-editorial text-[28px] font-semibold text-black sm:text-[32px]">
                  {headingTitle}
                </h1>
                <p className="truncate text-[13px] text-[#4a5b6d]">{job.url}</p>
              </div>
            </div>

            <div className="flex shrink-0 flex-col items-start sm:items-end">
              <span className="text-[36px] font-extrabold leading-none text-black">
                {job.overall_progress_pct}%
              </span>
              <span className="mt-1.5 text-[12px] font-semibold text-[#4a5b6d]">
                Step {activeStepNumber} of 6
              </span>
            </div>
          </div>

          {/* Smooth Master Progress Bar */}
          <div className="mt-6 h-2.5 w-full overflow-hidden rounded-full bg-[#f2f3f5]">
            <motion.div
              className="h-full rounded-full bg-[#ff7a00]"
              initial={{ width: '4%' }}
              animate={{ width: `${Math.max(4, job.overall_progress_pct)}%` }}
              transition={{ duration: 0.45, ease: 'easeOut' }}
            />
          </div>

          <div className="mt-3 flex flex-col gap-1 text-[12.5px] text-[#4a5b6d] sm:flex-row sm:items-center sm:justify-between">
            <span>
              You can leave this page; your report will appear in Saved Reports.
            </span>
            {startTime && (
              <span className="shrink-0 font-medium text-[#212121]">
                Started {startTime}
              </span>
            )}
          </div>
        </motion.div>

        {/* 6-Step Progress Grid */}
        <div className="mt-8 grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
          {steps.map((step, idx) => {
            const Icon = STEP_ICONS[step.icon];
            const isRunning = step.status === 'running';
            const isDone = step.status === 'completed';

            return (
              <motion.div
                key={step.id}
                initial={{ opacity: 0, y: 14 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ delay: idx * 0.05 }}
                className={`relative flex flex-col justify-between rounded-[21px] border p-5 transition-all ${
                  isRunning
                    ? 'border-[#d36500] bg-[#fff7f2] shadow-[0_4px_12px_rgba(0,0,0,0.08)]'
                    : isDone
                      ? 'border-[#cfe9d9] bg-white'
                      : 'border-[#e5e5e5] bg-white/80 opacity-85'
                }`}
              >
                <div>
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex items-center gap-3">
                      <div
                        className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-[10px] ${
                          isRunning
                            ? 'bg-[#ff7a00] text-white'
                            : isDone
                              ? 'bg-emerald-50 text-emerald-700'
                              : 'bg-[#f2f3f5] text-[#4a5b6d]'
                        }`}
                      >
                        <Icon className="h-5 w-5" />
                      </div>
                      <div>
                        <span className="text-[10.5px] font-bold uppercase tracking-[0.1em] text-[#4a5b6d]">
                          STEP {step.stepNumber}
                        </span>
                        <h3 className="text-[16px] font-bold leading-snug text-black">
                          {step.title}
                        </h3>
                      </div>
                    </div>

                    {isRunning ? (
                      <Loader2 className="h-5 w-5 shrink-0 animate-spin text-[#ff7a00]" />
                    ) : isDone ? (
                      <CheckCircle2 className="h-5 w-5 shrink-0 text-emerald-600" />
                    ) : (
                      <span className="mt-1 h-2.5 w-2.5 shrink-0 rounded-full bg-[#cccccc]" />
                    )}
                  </div>

                  <p className="mt-3 min-h-[38px] text-[12.5px] font-medium leading-relaxed text-[#4a5b6d]">
                    {step.description}
                  </p>

                  <div
                    className={`mt-3 flex min-h-[46px] items-center rounded-[10px] border transition-colors ${
                      isRunning
                        ? 'border-[#ff7a00]/45 bg-gradient-to-r from-[#fffaf5] via-white to-[#fffaf5] px-3.5 py-2.5 shadow-[0_2px_10px_rgba(255,122,0,0.09)]'
                        : isDone
                          ? 'border-emerald-200 bg-emerald-50/70 px-3 py-2 text-[12.5px] font-semibold text-emerald-800'
                          : 'border-[#e5e5e5] bg-[#f8f8f8] px-3 py-2 text-[12.5px] text-[#4a5b6d]'
                    }`}
                  >
                    {isRunning ? (
                      <LiveThinkingStatus text={step.boxText} />
                    ) : (
                      step.boxText
                    )}
                  </div>
                </div>

                <div className="mt-4">
                  <div className="mb-1.5 flex items-center justify-between text-[11.5px] font-semibold">
                    <span
                      className={
                        isRunning
                          ? 'text-[#d36500]'
                          : isDone
                            ? 'text-emerald-700'
                            : 'text-[#4a5b6d]'
                      }
                    >
                      {step.footerLabel}
                    </span>
                    <span className="text-black">{step.progressPct}%</span>
                  </div>
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-[#e5e5e5]">
                    <motion.div
                      className={`h-full rounded-full ${
                        isDone
                          ? 'bg-emerald-600'
                          : isRunning
                            ? 'bg-[#ff7a00]'
                            : 'bg-[#cccccc]'
                      }`}
                      initial={{ width: 0 }}
                      animate={{ width: `${step.progressPct}%` }}
                      transition={{ duration: 0.35 }}
                    />
                  </div>
                </div>
              </motion.div>
            );
          })}
        </div>
      </div>
    </div>
  );
};
