import React, { useEffect, useState } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import {
  BarChart3,
  CheckCircle2,
  ExternalLink,
  Layers,
  LayoutDashboard,
  Search,
  ShieldCheck,
} from 'lucide-react';
import type { ApprovalUpdatePayload, DashboardDataset } from '../types';
import { RetailerLogo } from '../components/RetailerLogo';
import { formatSearchModeLabel } from '../components/dashboard/dashboardHelpers';
import { ExecutiveSummaryTab } from '../components/dashboard/ExecutiveSummaryTab';
import { DataCoverageTab } from '../components/dashboard/DataCoverageTab';
import { SearchDiscoveryTab } from '../components/dashboard/SearchDiscoveryTab';
import { ProductDetailTab } from '../components/dashboard/ProductDetailTab';
import { BrandApprovalTab } from '../components/dashboard/BrandApprovalTab';

type TabId = 'summary' | 'coverage' | 'search' | 'products' | 'approvals';

interface DashboardViewProps {
  dataset: DashboardDataset;
  onApplyApprovals: (updates: ApprovalUpdatePayload[]) => Promise<void>;
  savingApprovals: boolean;
  toastMessage: string | null;
}

export const DashboardView: React.FC<DashboardViewProps> = ({
  dataset,
  onApplyApprovals,
  savingApprovals,
  toastMessage,
}) => {
  const [activeTab, setActiveTab] = useState<TabId>('summary');
  const [selectedProductN, setSelectedProductN] = useState<number>(
    dataset.products[0]?.n ?? 1
  );
  const [focusedQueryId, setFocusedQueryId] = useState<string | null>(null);
  const { meta } = dataset;

  useEffect(() => {
    setActiveTab('summary');
    setSelectedProductN(dataset.products[0]?.n ?? 1);
    setFocusedQueryId(null);
  }, [meta.run_id]);

  const logoSrc =
    meta.retailer_logo_url || `./api/runs/${encodeURIComponent(meta.run_id)}/logo`;

  const handleOpenProduct = (productN: number) => {
    setSelectedProductN(productN);
    setActiveTab('products');
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const handleOpenQuery = (queryId: string) => {
    setFocusedQueryId(queryId);
    setActiveTab('search');
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const tabs: Array<{
    id: TabId;
    label: string;
    icon: React.ComponentType<{ className?: string }>;
    badge?: number;
  }> = [
    { id: 'summary', label: 'Executive summary', icon: LayoutDashboard },
    { id: 'coverage', label: 'Data coverage', icon: BarChart3 },
    { id: 'search', label: 'Search discovery', icon: Search },
    { id: 'products', label: 'Product detail', icon: Layers },
    {
      id: 'approvals',
      label: 'Brand approval',
      icon: ShieldCheck,
      badge: dataset.brand_approval_queue.length,
    },
  ];

  return (
    <div className="min-h-[calc(100vh-140px)] bg-[#f8f8f8]">
      {/* Store Editorial Header (Website Logo + Website Name + 5-Tab Bar) */}
      <section className="border-b border-[#e5e5e5] bg-white">
        <div className="mx-auto max-w-[1280px] px-4 pt-6 pb-4 sm:px-6 lg:px-8">
          <div className="flex items-start gap-4 min-w-0">
            <RetailerLogo
              logoUrl={logoSrc}
              retailerName={meta.retailer_name}
              domain={meta.domain}
              size="lg"
            />
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <span className="rounded-[3px] bg-[#2b3036] px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider text-white">
                  {meta.domain}
                </span>
                <span className="rounded-[3px] border border-[#e5e5e5] bg-[#f8f8f8] px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider text-[#4a5b6d]">
                  Category: {meta.category_name}
                </span>
                <span className="rounded-[3px] border border-[#d36500]/30 bg-[#fff7f2] px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider text-[#d36500]">
                  {formatSearchModeLabel(meta.search_mode)}
                </span>
              </div>

              {/* Main Title: WEBSITE NAME */}
              <h1 className="mt-1.5 truncate font-editorial text-[30px] font-semibold leading-tight text-black sm:text-[36px]">
                {meta.retailer_name}
              </h1>

              <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] text-[#4a5b6d]">
                <span>
                  <strong className="text-black">{meta.sample_size}</strong>-product assessment
                </span>
                <span>·</span>
                <span>
                  <strong className="text-black">
                    {meta.total_catalog_products.toLocaleString()}
                  </strong>{' '}
                  catalog items
                </span>
                <span>·</span>
                <span>Captured {meta.captured_date}</span>
                {meta.input_url && (
                  <>
                    <span>·</span>
                    <a
                      href={meta.input_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1 font-semibold text-[#d36500] hover:underline"
                    >
                      <span>Open Category URL</span>
                      <ExternalLink className="h-3 w-3" />
                    </a>
                  </>
                )}
              </div>
            </div>
          </div>

          {/* 5-Tab Navigation Bar — Single Horizontal Row */}
          <nav
            className="mt-5 inline-flex max-w-full flex-nowrap items-center gap-1 overflow-x-auto rounded-[10px] border border-[#e5e5e5] bg-[#f8f8f8] p-1"
            aria-label="Pages"
          >
            {tabs.map((tab) => {
              const Icon = tab.icon;
              const active = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  aria-pressed={active}
                  onClick={() => setActiveTab(tab.id)}
                  className={`inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-[7px] px-3.5 py-1.5 text-[13px] transition-all ${
                    active
                      ? 'bg-white font-semibold text-black shadow-[0_1px_3px_rgba(0,0,0,0.08)] ring-1 ring-[#d36500]/30'
                      : 'font-medium text-[#4a5b6d] hover:text-black'
                  }`}
                >
                  <Icon className={`h-3.5 w-3.5 ${active ? 'text-[#ff7a00]' : ''}`} />
                  <span>{tab.label}</span>
                  {typeof tab.badge === 'number' && tab.badge > 0 && (
                    <span
                      className={`inline-flex min-w-[19px] items-center justify-center rounded-[3px] px-1.5 py-0.5 text-[10px] font-extrabold ${
                        active ? 'bg-[#ff7a00] text-white' : 'bg-[#fff7f2] text-[#d36500]'
                      }`}
                    >
                      {tab.badge}
                    </span>
                  )}
                </button>
              );
            })}
          </nav>
        </div>
      </section>

      {/* Real-time Approval Toast Banner */}
      <AnimatePresence>
        {toastMessage && (
          <motion.div
            initial={{ opacity: 0, y: -10 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -10 }}
            className="mx-auto mt-5 max-w-[1280px] px-4 sm:px-6 lg:px-8"
          >
            <div className="flex items-center gap-2.5 rounded-[10px] border border-emerald-200 bg-emerald-50 px-4 py-3 text-[13px] font-semibold text-emerald-900">
              <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
              <span>{toastMessage}</span>
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Main Content Area */}
      <main className="mx-auto max-w-[1280px] px-4 py-6 sm:px-6 lg:px-8">
        <AnimatePresence mode="wait">
          <motion.div
            key={activeTab}
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -4 }}
            transition={{ duration: 0.18 }}
          >
            {activeTab === 'summary' && <ExecutiveSummaryTab dataset={dataset} />}
            {activeTab === 'coverage' && (
              <DataCoverageTab dataset={dataset} onOpenProduct={handleOpenProduct} />
            )}
            {activeTab === 'search' && (
              <SearchDiscoveryTab
                dataset={dataset}
                onOpenProduct={handleOpenProduct}
                focusedQueryId={focusedQueryId}
                onClearFocusedQuery={() => setFocusedQueryId(null)}
              />
            )}
            {activeTab === 'products' && (
              <ProductDetailTab
                dataset={dataset}
                selectedProductN={selectedProductN}
                onSelectProduct={setSelectedProductN}
                onOpenQuery={handleOpenQuery}
              />
            )}
            {activeTab === 'approvals' && (
              <BrandApprovalTab
                dataset={dataset}
                onApplyApprovals={onApplyApprovals}
                saving={savingApprovals}
              />
            )}
          </motion.div>
        </AnimatePresence>
      </main>
    </div>
  );
};
