import React, { useState } from 'react';
import { motion } from 'framer-motion';
import {
  ArrowDownWideNarrow,
  ArrowRight,
  FileSearch,
  Globe,
  Sparkles,
  SquareSplitHorizontal,
} from 'lucide-react';
import type { AuthUser, DashboardSummaryCard } from '../types';
import { RetailerLogo } from '../components/RetailerLogo';
import { HeroDarkDataShowcase } from '../components/HeroDarkDataShowcase';

interface HomeViewProps {
  onAnalyzeUrl: (url: string) => Promise<void>;
  submitting: boolean;
  error: string | null;
  dashboards: DashboardSummaryCard[];
  onOpenDashboard: (runId: string) => void;
  loadingDashboards: boolean;
  currentUser?: AuthUser | null;
  supportContactEmail?: string;
}

export const HomeView: React.FC<HomeViewProps> = ({
  onAnalyzeUrl,
  submitting,
  error,
  dashboards,
  onOpenDashboard,
  loadingDashboards,
  currentUser = null,
  supportContactEmail = '',
}) => {
  const [urlInput, setUrlInput] = useState('');
  const [localError, setLocalError] = useState<string | null>(null);
  const quotaReached = Boolean(currentUser && currentUser.role === 'standard' && !currentUser.can_run);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = urlInput.trim();
    if (!trimmed.startsWith('http://') && !trimmed.startsWith('https://')) {
      setLocalError('Please enter a full category URL starting with https://');
      return;
    }
    setLocalError(null);
    await onAnalyzeUrl(trimmed);
  };

  const displayError = localError || error;

  return (
    <div className="bg-white">
      {/* Hero Section — Clean White Editorial */}
      <section className="relative overflow-hidden border-b border-[#e5e5e5] bg-white">
        <div className="relative mx-auto max-w-[1280px] px-4 py-10 sm:px-6 sm:py-12 lg:px-8 lg:py-12">
          <div className="grid grid-cols-1 items-center gap-10 lg:grid-cols-[minmax(0,540px)_minmax(0,1fr)] lg:gap-7 xl:grid-cols-[640px_minmax(0,1fr)] xl:gap-7">
            {/* Left Copy & Single URL Input */}
            <motion.div
              initial={{ opacity: 0, y: 14 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ duration: 0.45 }}
              className="min-w-0"
            >
              <span className="inline-flex items-center gap-2 rounded-[5px] border border-[#e5e5e5] bg-white px-3 py-1.5 text-[11px] font-bold uppercase tracking-[0.1em] text-[#d36500] shadow-[0_1px_2px_rgba(0,0,0,0.03)]">
                <Sparkles className="h-3.5 w-3.5 text-[#ff7a00]" />
                Retail Dark Data Intelligence
              </span>

              <h1 className="mt-5 font-editorial text-[32px] font-semibold leading-[1.15] tracking-tight text-black sm:text-[40px] xl:text-[44px]">
                <motion.span
                  initial={{ opacity: 0, y: 10 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ duration: 0.4, delay: 0.05 }}
                  className="block"
                >
                  Your product pages hold the answers.
                </motion.span>
                <motion.span
                  initial={{ opacity: 0, y: 10 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ duration: 0.45, delay: 0.14 }}
                  className="mt-1 block"
                >
                  We make them{' '}
                  <span className="relative inline-block italic text-[#ff7a00]">
                    discoverable.
                    <svg
                      aria-hidden="true"
                      viewBox="0 0 210 14"
                      fill="none"
                      className="pointer-events-none absolute -bottom-1.5 left-0 h-[11px] w-full"
                      preserveAspectRatio="none"
                    >
                      <motion.path
                        d="M3 10.5C58 3.5 142 2.5 207 8.5"
                        stroke="#ff7a00"
                        strokeWidth="3.2"
                        strokeLinecap="round"
                        strokeDasharray={220}
                        initial={{ strokeDashoffset: 220, opacity: 0 }}
                        animate={{ strokeDashoffset: 0, opacity: 0.9 }}
                        transition={{ duration: 0.65, delay: 0.35, ease: 'easeOut' }}
                      />
                    </svg>
                  </span>
                </motion.span>
              </h1>

              <motion.div
                initial={{ opacity: 0, y: 10 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ duration: 0.45, delay: 0.2 }}
                className="mt-6 max-w-[610px] border-l-[3px] border-[#ff7a00] py-1.5 pl-4 sm:pl-5"
              >
                <p className="text-[16px] font-bold tracking-tight text-black sm:text-[17px]">
                  Unlock the product intelligence already sitting on your site.
                </p>
                <p className="mt-1.5 text-[14.5px] leading-[1.65] text-[#4a5b6d] sm:text-[15.5px]">
                  <strong className="font-semibold text-black">Dark Data Solution</strong> audits
                  live e-commerce category catalogs to uncover valuable attributes buried in
                  descriptions, pinpoint why shoppers hit irrelevant search results, and produce a
                  structured, brand-verified readiness report in minutes.
                </p>
              </motion.div>

              {/* Single Category URL Form (or Standard User Quota Notice) */}
              {quotaReached ? (
                <div className="mt-7 rounded-[16px] border border-[#ff7a00]/35 bg-[#fffaf5] p-6 shadow-[0_8px_24px_rgba(255,122,0,0.08)]">
                  <span className="inline-flex items-center rounded-[3px] bg-[#fff7f2] px-2 py-0.5 text-[10.5px] font-bold uppercase tracking-wider text-[#d36500]">
                    1 of 1 Analysis Used
                  </span>
                  <h2 className="mt-2.5 font-editorial text-[22px] font-semibold text-black">
                    Your complimentary catalog run is complete
                  </h2>
                  <p className="mt-1.5 text-[14px] leading-relaxed text-[#4a5b6d]">
                    Standard accounts are limited to one category analysis. Please contact our admin
                    team for access to run additional categories.
                    {supportContactEmail ? (
                      <>
                        {' '}
                        You can reach us at{' '}
                        <a
                          href={`mailto:${supportContactEmail}`}
                          className="font-semibold text-[#d36500] underline"
                        >
                          {supportContactEmail}
                        </a>
                        .
                      </>
                    ) : null}
                  </p>
                  {dashboards.length > 0 && (
                    <div className="mt-4">
                      <button
                        type="button"
                        onClick={() => onOpenDashboard(dashboards[0].run_id)}
                        className="inline-flex items-center gap-2 rounded-[8px] bg-[#ff7a00] px-5 py-2.5 text-[13.5px] font-bold text-white shadow-[0_2px_8px_rgba(255,122,0,0.28)] transition-colors hover:bg-[#e56d00]"
                      >
                        <span>View My Dark Data Report</span>
                        <ArrowRight className="h-4 w-4" />
                      </button>
                    </div>
                  )}
                </div>
              ) : (
                <form onSubmit={handleSubmit} className="mt-7">
                  <label
                    htmlFor="listing-url-input"
                    className="block text-[11px] font-bold uppercase tracking-[0.09em] text-[#4a5b6d]"
                  >
                    Category URL
                  </label>
                  <div className="mt-2 flex flex-col gap-2.5 rounded-[14px] border border-[#d6dce4] bg-white p-2 shadow-[0_12px_32px_-12px_rgba(15,23,42,0.12)] transition-all sm:flex-row sm:items-center focus-within:border-[#ff7a00] focus-within:ring-4 focus-within:ring-[#ff7a00]/10">
                    <div className="flex flex-1 items-center gap-2.5 px-3">
                      <Globe className="h-5 w-5 shrink-0 text-[#4a5b6d]" />
                      <input
                        id="listing-url-input"
                        type="url"
                        value={urlInput}
                        onChange={(e) => setUrlInput(e.target.value)}
                        placeholder="https://www.retailer.com/category"
                        disabled={submitting}
                        className="w-full bg-transparent py-2 text-[15px] text-black placeholder-[#4a5b6d]/60 focus:outline-none disabled:opacity-60"
                        required
                      />
                    </div>
                    <motion.button
                      type="submit"
                      disabled={submitting}
                      whileHover={{ scale: 1.015 }}
                      whileTap={{ scale: 0.985 }}
                      className="inline-flex shrink-0 items-center justify-center gap-2 rounded-[8px] bg-[#ff7a00] px-[26px] py-[12px] text-[14px] font-bold text-white shadow-[0_2px_8px_rgba(255,122,0,0.28)] transition-colors hover:bg-[#e56d00] disabled:cursor-not-allowed disabled:opacity-60"
                    >
                      <span>{submitting ? 'Deploying Agents...' : 'Analyze Catalog'}</span>
                      <ArrowRight className="h-4 w-4" />
                    </motion.button>
                  </div>

                  {displayError && (
                    <p className="mt-2.5 text-[13px] font-medium text-red-600">{displayError}</p>
                  )}

                  <div className="mt-4 flex flex-wrap items-center gap-2">
                    {[
                      'Category-Agnostic AI',
                      'Live Site Search Audit',
                      'Real-Time Review',
                    ].map((chip) => (
                      <span
                        key={chip}
                        className="inline-flex items-center gap-1.5 rounded-[5px] border border-[#e5e5e5] bg-white px-2.5 py-1 text-[11px] font-semibold text-[#4a5b6d]"
                      >
                        <span className="h-1.5 w-1.5 rounded-full bg-[#ff7a00]" />
                        <span>{chip}</span>
                      </span>
                    ))}
                  </div>
                </form>
              )}
            </motion.div>

            {/* Right Interactive Before / After Visual Showcase */}
            <motion.div
              initial={{ opacity: 0, y: 18 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ duration: 0.55, delay: 0.08 }}
              className="min-w-0 w-full xl:w-[min(780px,calc(100%+max(0px,(100vw-1296px)/2)))]"
            >
              <HeroDarkDataShowcase />
            </motion.div>
          </div>
        </div>
      </section>

      {/* Three Value Pillars */}
      <section className="mx-auto max-w-[1280px] px-4 py-14 sm:px-6 lg:px-8">
        <div className="max-w-[660px]">
          <span className="text-[12px] font-bold uppercase tracking-[0.08em] text-[#ff7a00]">
            SEE YOUR DARK DATA
          </span>
          <h2 className="mt-2 font-editorial text-[30px] font-semibold text-black sm:text-[34px]">
            One category link in. Your dark data report out.
          </h2>
        </div>

        <div className="mt-8 grid grid-cols-1 gap-6 md:grid-cols-3">
          {[
            {
              icon: ArrowDownWideNarrow,
              title: '25 Products, Fairly Picked',
              body: 'Short head and long-tail products from your category, chosen by a fixed rule. No cherry-picking.',
            },
            {
              icon: SquareSplitHorizontal,
              title: 'Every Fact, Before and After',
              body: "See which product facts your filters and search use today, what's hidden in page text, and what changes once it's fixed.",
            },
            {
              icon: FileSearch,
              title: 'Searches and Pages, Side by Side',
              body: 'Real shopper searches tested on your live site, and every product page shown as it is today and as it could be.',
            },
          ].map((card) => {
            const Icon = card.icon;
            return (
              <div
                key={card.title}
                className="rounded-[21px] border border-[#e5e5e5] bg-[#f8f8f8] p-7 transition-colors hover:border-[#adbed0] hover:bg-white"
              >
                <div className="inline-flex h-11 w-11 items-center justify-center rounded-[10px] bg-[#2b3036] text-white">
                  <Icon className="h-5 w-5" />
                </div>
                <h3 className="mt-5 text-[18px] font-bold text-black">{card.title}</h3>
                <p className="mt-2 text-[14px] leading-relaxed text-[#4a5b6d]">{card.body}</p>
              </div>
            );
          })}
        </div>
      </section>

      {/* Saved Reports Showcase */}
      <section className="border-t border-[#e5e5e5] bg-[#f8f8f8]">
        <div className="mx-auto max-w-[1280px] px-4 py-14 sm:px-6 lg:px-8">
          <div className="flex flex-col items-start justify-between gap-4 sm:flex-row sm:items-end">
            <div>
              <span className="text-[12px] font-bold uppercase tracking-[0.08em] text-[#ff7a00]">
                YOUR REPORTS
              </span>
              <h2 className="mt-1.5 font-editorial text-[28px] font-semibold text-black sm:text-[32px]">
                Your Category Reports
              </h2>
            </div>
            <span className="text-[13px] font-medium text-[#4a5b6d]">
              {dashboards.length} {dashboards.length === 1 ? 'report' : 'reports'} ready
            </span>
          </div>

          {loadingDashboards ? (
            <div className="mt-7 grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-3">
              {[1, 2, 3].map((k) => (
                <div
                  key={k}
                  className="h-44 animate-pulse rounded-[16px] border border-[#e5e5e5] bg-white"
                />
              ))}
            </div>
          ) : dashboards.length === 0 ? (
            <div className="mt-7 rounded-[16px] border border-dashed border-[#cccccc] bg-white p-10 text-center">
              <p className="text-[15px] font-semibold text-black">
                No completed dashboards yet.
              </p>
              <p className="mt-1 text-[13px] text-[#4a5b6d]">
                Paste a store category URL above to launch your first agentic catalog audit.
              </p>
            </div>
          ) : (
            <div className="mt-7 grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-3">
              {dashboards.map((d) => (
                <motion.button
                  key={d.run_id}
                  type="button"
                  whileHover={{ y: -2 }}
                  onClick={() => onOpenDashboard(d.run_id)}
                  className="group flex flex-col justify-between rounded-[16px] border border-[#e5e5e5] bg-white p-5 text-left transition-all hover:border-[#d36500] hover:shadow-[0_4px_12px_rgba(0,0,0,0.06)]"
                >
                  <div>
                    <div className="flex items-start justify-between gap-3">
                      <div className="flex items-center gap-3 min-w-0">
                        <RetailerLogo
                          logoUrl={d.retailer_logo_url}
                          retailerName={d.retailer_name}
                          domain={d.domain}
                          size="md"
                        />
                        <div className="min-w-0">
                          <h3 className="truncate text-[17px] font-bold text-black group-hover:text-[#d36500]">
                            {d.retailer_name}
                          </h3>
                          <p className="truncate text-[12px] font-medium text-[#4a5b6d]">
                            {d.category_name}
                          </p>
                        </div>
                      </div>
                      <ArrowRight className="h-4 w-4 shrink-0 text-[#4a5b6d] transition-transform group-hover:translate-x-0.5 group-hover:text-[#ff7a00]" />
                    </div>

                    <div className="mt-4 flex flex-wrap items-center gap-2 text-[11px]">
                      <span className="rounded-[3px] bg-[#f2f3f5] px-2 py-0.5 font-semibold text-[#4a5b6d]">
                        {d.domain || d.run_id}
                      </span>
                      <span className="rounded-[3px] bg-[#f2f3f5] px-2 py-0.5 font-semibold text-[#4a5b6d]">
                        {d.sample_size} sampled / {d.total_catalog_products.toLocaleString()} catalog
                      </span>
                    </div>
                  </div>

                  <div className="mt-5 grid grid-cols-3 gap-2 border-t border-[#e5e5e5] pt-3.5 text-[12px]">
                    <div>
                      <span className="block text-[10px] font-semibold uppercase tracking-wider text-[#4a5b6d]">
                        Filter Coverage
                      </span>
                      <span className="font-bold text-black">
                        {d.kpi1_today_pct}% &rarr;{' '}
                        <span className="text-[#ff7a00]">{d.kpi1_after_pct}%</span>
                      </span>
                    </div>
                    <div>
                      <span className="block text-[10px] font-semibold uppercase tracking-wider text-[#4a5b6d]">
                        Search Lift
                      </span>
                      <span className="font-bold text-black">
                        {d.pilot_found_today} &rarr; {d.pilot_found_after}
                      </span>
                    </div>
                    <div>
                      <span className="block text-[10px] font-semibold uppercase tracking-wider text-[#4a5b6d]">
                        Review Queue
                      </span>
                      <span
                        className={`font-bold ${
                          d.approval_queue_count > 0 ? 'text-[#d36500]' : 'text-emerald-700'
                        }`}
                      >
                        {d.approval_queue_count > 0 ? `${d.approval_queue_count} open` : 'All Set'}
                      </span>
                    </div>
                  </div>
                </motion.button>
              ))}
            </div>
          )}
        </div>
      </section>
    </div>
  );
};
