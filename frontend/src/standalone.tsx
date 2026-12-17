import React, { useEffect, useState } from 'react';
import ReactDOM from 'react-dom/client';
import { submitBrandApprovals } from './api';
import { Footer } from './components/Footer';
import { Navbar } from './components/Navbar';
import { DashboardView } from './views/DashboardView';
import type { ApprovalUpdatePayload, DashboardDataset } from './types';
import './index.css';

declare global {
  interface Window {
    DASHBOARD_DATA?: DashboardDataset;
    DASHBOARD_DATA_EN?: DashboardDataset | null;
    __MOBIUS_LOGO_DATA_URI__?: string;
  }
}

function applyApprovalsLocally(
  prev: DashboardDataset,
  updates: ApprovalUpdatePayload[]
): DashboardDataset {
  const nowIso = new Date().toISOString();
  const nextProducts = prev.products.map((p) => ({
    ...p,
    after: { ...p.after },
    fixes: [...(p.fixes || [])],
  }));
  const byN = new Map(nextProducts.map((p) => [p.n, p]));
  const resolvedPairs = new Set<string>();
  const newHistory = [...(prev.approvals_history || [])];

  for (const upd of updates) {
    const product = byN.get(upd.product_n);
    if (!product) continue;
    const attr = upd.attribute.trim();
    if (!attr) continue;

    const prevAfter = product.after[attr];
    const prevToday = product.today[attr];
    const hadPageVal = Boolean(
      prevToday && (prevToday.st === 'filter' || prevToday.st === 'page' || prevToday.st === 'name')
    );
    const evText = (prevAfter?.ev || prevToday?.ev || '').trim();

    if (upd.status === 'not_applicable') {
      product.after[attr] = {
        v: '',
        status: 'Not applicable',
        src: 'Brand confirmed N/A',
        ev: evText,
        conf: 1.0,
        nba: false,
        nap: true,
      };
      newHistory.push({
        product_n: upd.product_n,
        attribute: attr,
        approved_value: null,
        status: 'not_applicable',
        updated_at: nowIso,
      });
    } else {
      const val = (upd.value || '').trim();
      if (!val) continue;
      product.after[attr] = {
        v: val,
        status: hadPageVal ? 'Confirmed' : 'Fixed',
        src: 'Brand approved',
        ev: evText,
        conf: 1.0,
        nba: false,
        nap: false,
      };
      newHistory.push({
        product_n: upd.product_n,
        attribute: attr,
        approved_value: val,
        status: 'approved',
        updated_at: nowIso,
      });
    }
    resolvedPairs.add(`${upd.product_n}:${attr}`);
  }

  const nextQueue = prev.brand_approval_queue.filter(
    (item) => !resolvedPairs.has(`${item.product_n}:${item.attribute}`)
  );

  // Recalculate KPI1 and per_attribute breakdown cleanly in local preview
  const decNames = prev.schema.decision_attrs.map((a) => a.name);
  const allAttrSpecs = [...prev.schema.filter_attrs, ...prev.schema.decision_attrs];
  const nextPerAttr: typeof prev.summary_metrics.per_attribute = {
    ...prev.summary_metrics.per_attribute,
  };

  let kpi1TodayCount = 0;
  let kpi1AfterCount = 0;
  let kpi1Denom = 0;

  for (const spec of allAttrSpecs) {
    let applicable = 0;
    let notApplicable = 0;
    let inFilter = 0;
    let darkOnPage = 0;
    let naToday = 0;
    let afterEnriched = 0;
    let nbaCount = 0;

    for (const p of nextProducts) {
      const t = p.today[spec.name];
      const a = p.after[spec.name];
      const isNap = t?.st === 'nap' || Boolean(a?.nap);
      if (isNap) {
        notApplicable += 1;
        continue;
      }
      applicable += 1;
      if (t?.st === 'filter') inFilter += 1;
      else if (t?.st === 'page' || t?.st === 'name') darkOnPage += 1;
      else naToday += 1;

      if (a && !a.nba && a.v) afterEnriched += 1;
      else nbaCount += 1;
    }

    if (decNames.includes(spec.name)) {
      kpi1Denom += applicable;
      kpi1TodayCount += inFilter;
      kpi1AfterCount += afterEnriched;
    }

    nextPerAttr[spec.name] = {
      name: spec.name,
      applicable,
      not_applicable: notApplicable,
      in_filter_today: inFilter,
      dark_data_on_page: darkOnPage,
      not_available_today: naToday,
      after_enrichment: afterEnriched,
      need_brand_approval: nbaCount,
      today_pct: applicable > 0 ? Math.round((inFilter / applicable) * 100) : 0,
      dark_pct: applicable > 0 ? Math.round((darkOnPage / applicable) * 100) : 0,
      after_pct: applicable > 0 ? Math.round((afterEnriched / applicable) * 100) : 0,
    };
  }

  return {
    ...prev,
    products: nextProducts,
    brand_approval_queue: nextQueue,
    approvals_history: newHistory,
    summary_metrics: {
      ...prev.summary_metrics,
      kpi1: {
        today_count: kpi1TodayCount,
        after_count: kpi1AfterCount,
        denom: kpi1Denom,
        today_pct: kpi1Denom > 0 ? Math.round((kpi1TodayCount / kpi1Denom) * 100) : 0,
        after_pct: kpi1Denom > 0 ? Math.round((kpi1AfterCount / kpi1Denom) * 100) : 0,
      },
      per_attribute: nextPerAttr,
    },
  };
}

const StandaloneDashboardApp: React.FC = () => {
  const initialData = window.DASHBOARD_DATA || null;
  const [dataset, setDataset] = useState<DashboardDataset | null>(initialData);
  const [savingApprovals, setSavingApprovals] = useState(false);
  const [toastMessage, setToastMessage] = useState<string | null>(null);
  const mobiusLogo = window.__MOBIUS_LOGO_DATA_URI__ || './mobius-logo.png';

  useEffect(() => {
    if (dataset?.meta) {
      document.title = `${dataset.meta.retailer_name} ${dataset.meta.category_name} · Dark Data Solution`;
    }
  }, [dataset?.meta?.retailer_name, dataset?.meta?.category_name]);

  const handleApplyApprovals = async (updates: ApprovalUpdatePayload[]) => {
    if (!dataset) return;
    const prevAfter = dataset.summary_metrics.kpi1.after_pct;
    setSavingApprovals(true);
    try {
      let persisted = false;
      if (window.location.protocol === 'http:' || window.location.protocol === 'https:') {
        try {
          const updated = await submitBrandApprovals(dataset.meta.run_id, updates);
          setDataset(updated);
          persisted = true;
          const nextAfter = updated.summary_metrics.kpi1.after_pct;
          const liftMsg =
            nextAfter !== prevAfter
              ? `Coverage lifted from ${prevAfter}% to ${nextAfter}%.`
              : 'Catalog enriched and metrics recalculated.';
          setToastMessage(`Review saved. ${liftMsg}`);
        } catch {
          // Fall back to local preview state if backend API is unavailable
        }
      }
      if (!persisted) {
        setDataset((curr) => (curr ? applyApprovalsLocally(curr, updates) : curr));
        setToastMessage(
          'Review applied in this preview (open in the web console to persist to server).'
        );
      }
      window.setTimeout(() => setToastMessage(null), 5000);
    } finally {
      setSavingApprovals(false);
    }
  };

  if (!dataset) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[#f8f8f8] p-8 text-center">
        <div className="rounded-[16px] border border-[#e5e5e5] bg-white p-8">
          <h1 className="font-editorial text-[24px] font-semibold text-black">
            Dashboard data not found
          </h1>
          <p className="mt-2 text-[14px] text-[#4a5b6d]">
            Expected window.DASHBOARD_DATA to be embedded in this standalone report.
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="flex min-h-screen flex-col bg-white text-black">
      <Navbar standalone logoSrc={mobiusLogo} />
      <div className="flex-1">
        <DashboardView
          dataset={dataset}
          onApplyApprovals={handleApplyApprovals}
          savingApprovals={savingApprovals}
          toastMessage={toastMessage}
          initialEnglishDataset={window.DASHBOARD_DATA_EN ?? null}
        />
      </div>
      <Footer logoSrc={mobiusLogo} />
    </div>
  );
};

const rootEl = document.getElementById('root');
if (rootEl) {
  ReactDOM.createRoot(rootEl).render(
    <React.StrictMode>
      <StandaloneDashboardApp />
    </React.StrictMode>
  );
}
