import React, { useMemo, useState } from 'react';
import { safeHttpUrl } from '../../utils/safeUrl';
import { Check, CheckCircle2, ExternalLink, History, ShieldCheck, XCircle } from 'lucide-react';
import type {
  ApprovalUpdatePayload,
  BrandApprovalItem,
  DashboardDataset,
} from '../../types';

interface BrandApprovalTabProps {
  dataset: DashboardDataset;
  onApplyApprovals: (updates: ApprovalUpdatePayload[]) => Promise<void>;
  saving: boolean;
}

export const BrandApprovalTab: React.FC<BrandApprovalTabProps> = ({
  dataset,
  onApplyApprovals,
  saving,
}) => {
  const [attrFilter, setAttrFilter] = useState<string>('ALL');
  const [customValues, setCustomValues] = useState<Record<string, string>>({});
  const [activeKey, setActiveKey] = useState<string | null>(null);
  const [showHistory, setShowHistory] = useState(false);

  const attrLabelByName = useMemo(() => {
    const map = new Map<string, string>();
    for (const a of [...dataset.schema.decision_attrs, ...dataset.schema.filter_attrs]) {
      map.set(a.name, a.label || a.name);
      map.set(a.name.toLowerCase(), a.label || a.name);
    }
    return map;
  }, [dataset.schema]);

  const schemaAllowedMap = useMemo(() => {
    const map: Record<string, string[]> = {};
    for (const a of [...dataset.schema.decision_attrs, ...dataset.schema.filter_attrs]) {
      const merged = new Set<string>(a.allowed_values || []);
      for (const p of dataset.products) {
        const afterVal = p.after[a.name];
        if (afterVal && !afterVal.nba && !afterVal.nap && afterVal.v && afterVal.v.length <= 42) {
          merged.add(afterVal.v);
        }
      }
      const list = Array.from(merged).slice(0, 10);
      map[a.name] = list;
      if (a.label) {
        map[a.label] = list;
      }
    }
    return map;
  }, [dataset.schema, dataset.products]);

  const queueAttrs = useMemo(
    () => Array.from(new Set(dataset.brand_approval_queue.map((i) => i.attribute))),
    [dataset.brand_approval_queue]
  );

  const filteredQueue = useMemo(() => {
    if (attrFilter === 'ALL') return dataset.brand_approval_queue;
    return dataset.brand_approval_queue.filter((item) => item.attribute === attrFilter);
  }, [dataset.brand_approval_queue, attrFilter]);

  const productByN = useMemo(() => {
    const m = new Map(dataset.products.map((p) => [p.n, p]));
    return m;
  }, [dataset.products]);

  const handleAction = async (
    item: BrandApprovalItem,
    payload: ApprovalUpdatePayload
  ) => {
    const k = `${item.product_n}:${item.attribute}`;
    setActiveKey(k);
    try {
      await onApplyApprovals([payload]);
      setCustomValues((prev) => {
        const next = { ...prev };
        delete next[k];
        return next;
      });
    } finally {
      setActiveKey(null);
    }
  };

  return (
    <div className="space-y-6">
      {/* Top Explanation & Status Header */}
      <div className="flex flex-col justify-between gap-4 rounded-[21px] border border-[#e5e5e5] bg-[#f8f8f8] p-6 sm:flex-row sm:items-center">
        <div>
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-5 w-5 text-[#ff7a00]" />
            <h3 className="text-[18px] font-bold text-black">
              Interactive Review
            </h3>
          </div>
          <p className="mt-1 max-w-[680px] text-[13px] text-[#4a5b6d]">
            Resolve unconfirmed specifications or contradictory page values below. Every review
            updates the catalog enrichment metrics and search visibility score across this dashboard
            in real time.
          </p>
        </div>

        <div className="flex shrink-0 items-center gap-3">
          {dataset.approvals_history && dataset.approvals_history.length > 0 && (
            <button
              type="button"
              onClick={() => setShowHistory((v) => !v)}
              className="inline-flex items-center gap-1.5 rounded-[5px] border border-[#cccccc] bg-white px-3.5 py-2 text-[12px] font-bold text-black hover:border-[#ff7a00]"
            >
              <History className="h-3.5 w-3.5 text-[#ff7a00]" />
              <span>
                {showHistory
                  ? 'Hide Review Log'
                  : `Review History (${dataset.approvals_history.length})`}
              </span>
            </button>
          )}
        </div>
      </div>

      {/* Attribute Filter Bar */}
      {queueAttrs.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setAttrFilter('ALL')}
            className={`rounded-[5px] px-3.5 py-1.5 text-[12px] font-bold transition-colors ${
              attrFilter === 'ALL'
                ? 'bg-[#ff7a00] text-white'
                : 'border border-[#e5e5e5] bg-white text-[#4a5b6d] hover:text-black'
            }`}
          >
            All Pending ({dataset.brand_approval_queue.length})
          </button>
          {queueAttrs.map((attr) => {
            const cnt = dataset.brand_approval_queue.filter((i) => i.attribute === attr).length;
            return (
              <button
                key={attr}
                type="button"
                onClick={() => setAttrFilter(attr)}
                className={`rounded-[5px] px-3.5 py-1.5 text-[12px] font-bold transition-colors ${
                  attrFilter === attr
                    ? 'bg-[#ff7a00] text-white'
                    : 'border border-[#e5e5e5] bg-white text-[#4a5b6d] hover:text-black'
                }`}
              >
                {attrLabelByName.get(attr) || attrLabelByName.get(attr.toLowerCase()) || attr} ({cnt})
              </button>
            );
          })}
        </div>
      )}

      {/* Optional History Panel */}
      {showHistory && dataset.approvals_history && dataset.approvals_history.length > 0 && (
        <div className="rounded-[18px] border border-emerald-200 bg-emerald-50/40 p-5">
          <h4 className="text-[14px] font-bold text-emerald-950">
            Completed Reviews ({dataset.approvals_history.length})
          </h4>
          <div className="mt-3 grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
            {dataset.approvals_history.map((rec) => {
              const p = productByN.get(rec.product_n);
              return (
                <div
                  key={`${rec.product_n}:${rec.attribute}`}
                  className="rounded-[10px] border border-emerald-200 bg-white px-3.5 py-2.5 text-[12px]"
                >
                  <div className="font-bold text-black truncate">
                    #{rec.product_n} {p?.name || ''}
                  </div>
                  <div className="mt-0.5 text-[#4a5b6d]">
                    {rec.attribute}:{' '}
                    <strong className="text-emerald-700">
                      {rec.status === 'not_applicable' ? 'Not Applicable' : rec.approved_value}
                    </strong>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Empty State vs Approval Queue Cards */}
      {filteredQueue.length === 0 ? (
        <div className="rounded-[21px] border border-emerald-200 bg-white p-12 text-center">
          <CheckCircle2 className="mx-auto h-10 w-10 text-emerald-600" />
          <h4 className="mt-3 font-editorial text-[24px] font-semibold text-black">
            All brand doubts resolved
          </h4>
          <p className="mt-1 text-[14px] text-[#4a5b6d]">
            Every attribute in this queue has been verified. Your catalog enrichment metrics are
            up to date.
          </p>
        </div>
      ) : (
        <div className="space-y-4">
          {filteredQueue.map((item) => {
            const key = `${item.product_n}:${item.attribute}`;
            const options = schemaAllowedMap[item.attribute] || [];
            const prod = productByN.get(item.product_n);
            const busy = saving && activeKey === key;
            const customVal = customValues[key] || '';

            return (
              <div
                key={key}
                className="rounded-[18px] border border-[#e5e5e5] bg-white p-5 sm:p-6 transition-all hover:border-[#adbed0]"
              >
                <div className="flex flex-col justify-between gap-4 border-b border-[#e5e5e5] pb-4 sm:flex-row sm:items-start">
                  <div className="flex items-start gap-3.5 min-w-0">
                    {prod?.img && (
                      <img
                        src={prod.img}
                        alt={item.product_name}
                        className="h-16 w-14 shrink-0 rounded-[8px] border border-[#e5e5e5] object-cover bg-[#f8f8f8]"
                      />
                    )}
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2 text-[11px] font-bold">
                        <span className="rounded-[3px] bg-[#2b3036] px-2 py-0.5 text-white">
                          Product #{item.product_n}
                        </span>
                        <span className="uppercase text-[#4a5b6d]">{item.brand}</span>
                        {item.sku && (
                          <span className="text-[#4a5b6d]">SKU: {item.sku}</span>
                        )}
                        <span
                          className={`rounded-[3px] px-2 py-0.5 uppercase ${
                            item.action_type === 'fix_contradiction'
                              ? 'bg-red-50 text-red-700 border border-red-200'
                              : 'bg-[#fff7f2] text-[#d36500] border border-[#d36500]/30'
                          }`}
                        >
                          {item.action_type === 'fix_contradiction'
                            ? 'Contradiction Doubt'
                            : 'Missing Confirmation'}
                        </span>
                      </div>
                      <h4 className="mt-1 text-[16px] font-bold text-black">
                        {item.product_name}
                      </h4>
                      <p className="mt-0.5 text-[12px] text-[#4a5b6d]">
                        Attribute needed:{' '}
                        <strong className="text-[#d36500]">
                          {attrLabelByName.get(item.attribute) ||
                            attrLabelByName.get(item.attribute.toLowerCase()) ||
                            item.attribute}
                        </strong>{' '}
                        · {item.reason}
                      </p>
                    </div>
                  </div>

                  {item.url && (
                    <a
                      href={safeHttpUrl(item.url)}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex shrink-0 items-center gap-1 rounded-[5px] border border-[#e5e5e5] bg-[#f8f8f8] px-3 py-1.5 text-[11px] font-semibold text-[#4a5b6d] hover:text-black"
                    >
                      <span>Product Page</span>
                      <ExternalLink className="h-3 w-3" />
                    </a>
                  )}
                </div>

                {item.current_page_evidence && (
                  <div className="mt-3 rounded-[10px] border border-[#e5e5e5] bg-[#f8f8f8] px-3.5 py-2.5 text-[12px] text-[#212121]">
                    <span className="font-bold text-[#4a5b6d]">Observed Page Context: </span>
                    <span className="italic">&ldquo;{item.current_page_evidence}&rdquo;</span>
                  </div>
                )}

                {/* One-click Canonical Option Pills + Custom Input + N/A */}
                <div className="mt-4">
                  <span className="block text-[11px] font-bold uppercase tracking-wider text-[#4a5b6d]">
                    Select Approved Value to Enrich Immediately
                  </span>

                  <div className="mt-2.5 flex flex-wrap items-center gap-2">
                    {options.map((opt) => (
                      <button
                        key={opt}
                        type="button"
                        disabled={busy || saving}
                        onClick={() =>
                          handleAction(item, {
                            product_n: item.product_n,
                            attribute: item.attribute,
                            value: opt,
                            status: 'approved',
                          })
                        }
                        className="inline-flex items-center gap-1.5 rounded-[5px] border border-[#cccccc] bg-white px-3.5 py-1.5 text-[12px] font-bold text-black transition-all hover:border-[#d36500] hover:bg-[#fff7f2] hover:text-[#d36500] disabled:opacity-50"
                      >
                        <Check className="h-3.5 w-3.5 text-[#ff7a00]" />
                        <span>{opt}</span>
                      </button>
                    ))}

                    <button
                      type="button"
                      disabled={busy || saving}
                      onClick={() =>
                        handleAction(item, {
                          product_n: item.product_n,
                          attribute: item.attribute,
                          status: 'not_applicable',
                        })
                      }
                      className="inline-flex items-center gap-1.5 rounded-[5px] border border-[#e5e5e5] bg-[#f2f3f5] px-3 py-1.5 text-[12px] font-semibold text-[#4a5b6d] transition-colors hover:border-[#4a5b6d] hover:text-black disabled:opacity-50"
                    >
                      <XCircle className="h-3.5 w-3.5" />
                      <span>Not Applicable</span>
                    </button>
                  </div>

                  {/* Custom Value Fallback */}
                  <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:items-center">
                    <input
                      type="text"
                      value={customVal}
                      onChange={(e) =>
                        setCustomValues((prev) => ({ ...prev, [key]: e.target.value }))
                      }
                      placeholder={`Or enter custom ${item.attribute} value...`}
                      className="flex-1 rounded-[5px] border border-[#cccccc] bg-white px-3 py-1.5 text-[12px] text-black placeholder-[#4a5b6d]/60 focus:border-[#ff7a00] focus:outline-none"
                    />
                    <button
                      type="button"
                      disabled={busy || saving || !customVal.trim()}
                      onClick={() =>
                        handleAction(item, {
                          product_n: item.product_n,
                          attribute: item.attribute,
                          value: customVal.trim(),
                          status: 'approved',
                        })
                      }
                      className="shrink-0 rounded-[5px] bg-[#ff7a00] px-4 py-1.5 text-[12px] font-bold text-white transition-colors hover:bg-[#e56d00] disabled:cursor-not-allowed disabled:opacity-45"
                    >
                      {busy ? 'Applying...' : 'Approve Custom Value'}
                    </button>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
