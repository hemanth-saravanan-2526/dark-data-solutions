import React, { useEffect, useMemo, useRef, useState } from 'react';
import { safeHttpUrl } from '../../utils/safeUrl';
import type { AuditedProduct, DashboardDataset, SearchQueryResult } from '../../types';
import {
  buildQuerySearchUrl,
  computeProductQueryDiagnostic,
  getQueryKeywordsLabel,
  getQueryTodayFound,
  pct,
} from './dashboardHelpers';

interface SearchDiscoveryTabProps {
  dataset: DashboardDataset;
  onOpenProduct: (productN: number) => void;
  focusedQueryId: string | null;
  onClearFocusedQuery: () => void;
}

interface QueryFilterCard {
  id: string;
  title: string;
  subtitle: string;
  queries: SearchQueryResult[];
}

export const SearchDiscoveryTab: React.FC<SearchDiscoveryTabProps> = ({
  dataset,
  onOpenProduct,
  focusedQueryId,
  onClearFocusedQuery,
}) => {
  const { meta, schema, products, queries } = dataset;
  const [activeFilterId, setActiveFilterId] = useState<string>('ALL');
  const [openQueryId, setOpenQueryId] = useState<string | null>(null);
  const rowRefs = useRef<Record<string, HTMLTableRowElement | null>>({});

  const attrLabelByName = useMemo(() => {
    const map = new Map<string, string>();
    for (const a of [...schema.decision_attrs, ...schema.filter_attrs]) {
      map.set(a.name, a.label || a.name);
      map.set(a.name.toLowerCase(), a.label || a.name);
    }
    return map;
  }, [schema]);

  const productByN = useMemo(() => {
    const map = new Map<number, AuditedProduct>();
    for (const p of products) {
      map.set(p.n, p);
    }
    return map;
  }, [products]);

  useEffect(() => {
    if (focusedQueryId) {
      setActiveFilterId('ALL');
      setOpenQueryId(focusedQueryId);
      window.setTimeout(() => {
        const el = rowRefs.current[focusedQueryId];
        if (el) {
          el.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }
      }, 120);
      onClearFocusedQuery();
    }
  }, [focusedQueryId, onClearFocusedQuery]);

  // Build 4 dynamic zero-hardcoding filter cards
  const filterCards: QueryFilterCard[] = useMemo(() => {
    const shortQs = queries.filter((q) => q.kind === 'Short');
    const detailQs = queries.filter((q) => q.kind === 'Detailed');

    const sampleText = (list: SearchQueryResult[]) =>
      list.length > 0
        ? `e.g. ${list
            .slice(0, 2)
            .map((x) => `"${x.q}"`)
            .join(', ')}`
        : 'no queries';

    const cards: QueryFilterCard[] = [
      {
        id: 'kind:short',
        title: 'Short keywords',
        subtitle: `${shortQs.length} queries · ${sampleText(shortQs)}`,
        queries: shortQs,
      },
      {
        id: 'kind:detailed',
        title: 'Detailed queries',
        subtitle: `${detailQs.length} queries · ${sampleText(detailQs)}`,
        queries: detailQs,
      },
    ];

    const liveQs = queries.filter((q) => !q.simulated);
    const offlineQs = queries.filter((q) => q.simulated);

    if (liveQs.length > 0 && offlineQs.length > 0) {
      cards.push(
        {
          id: 'mode:live',
          title: 'Live search',
          subtitle: `${liveQs.length} queries · live storefront`,
          queries: liveQs,
        },
        {
          id: 'mode:offline',
          title: 'Offline search',
          subtitle: `${offlineQs.length} queries · offline fallback`,
          queries: offlineQs,
        }
      );
    } else {
      // Populate Cards 3 & 4 from the top 2 audited attributes by query count
      const byAttr = new Map<string, SearchQueryResult[]>();
      for (const q of queries) {
        const list = byAttr.get(q.attr) || [];
        list.push(q);
        byAttr.set(q.attr, list);
      }
      const topAttrs = Array.from(byAttr.entries())
        .sort((a, b) => b[1].length - a[1].length)
        .slice(0, 2);
      for (const [attrName, list] of topAttrs) {
        cards.push({
          id: `attr:${attrName}`,
          title: attrLabelByName.get(attrName) || attrLabelByName.get(attrName.toLowerCase()) || attrName,
          subtitle: `${list.length} queries · by attribute`,
          queries: list,
        });
      }
    }

    return cards;
  }, [queries, attrLabelByName]);

  const activeCard = filterCards.find((c) => c.id === activeFilterId);
  const displayedQueries = activeCard ? activeCard.queries : queries;

  const topMissedReason = (list: SearchQueryResult[]): string => {
    const counts = new Map<string, number>();
    for (const q of list) {
      if (q.reason) {
        counts.set(q.reason, (counts.get(q.reason) || 0) + 1);
      }
    }
    const sorted = Array.from(counts.entries()).sort((a, b) => b[1] - a[1]);
    return sorted[0]?.[0] || '—';
  };

  const renderQueryDrilldown = (q: SearchQueryResult) => {
    const ft = getQueryTodayFound(q);
    const fa = q.after_found.length;
    const afterSet = new Set(q.after_found);
    const searchUrl = buildQuerySearchUrl(schema.search_url_template, q.q);
    const wrongRows = q.rows.filter((r) => r.verdict === 'W').slice(0, 5);

    const relevantProducts = q.rel
      .map((pn) => productByN.get(pn))
      .filter((p): p is AuditedProduct => Boolean(p));

    return (
      <div className="my-2 rounded-[6px] border border-[#ff7a00] border-t-4 bg-white p-4">
        <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
          <div>
            <h4 className="text-[15px] font-bold text-black">
              &ldquo;{q.q}&rdquo; &middot; {q.rel.length} relevant products
            </h4>
            <div className="mt-0.5 text-[12.5px] text-[#4a5b6d]">
              Found today: {ft} &middot; Found after: {fa} &middot;{' '}
              {q.n_results > 0 ? `${q.n_results.toLocaleString()} results on ${meta.domain} · ` : ''}
              select a product to open its detail
            </div>
            {q.capture_status && q.capture_status !== 'ok' && q.capture_warning && (
              <div className="mt-1.5 inline-flex items-center rounded-[4px] border border-amber-300 bg-amber-50 px-2.5 py-1 text-[11.5px] font-semibold text-amber-900">
                {q.capture_warning}
              </div>
            )}
          </div>

          <div className="flex items-center gap-2">
            {searchUrl && (
              <a
                href={safeHttpUrl(searchUrl)}
                target="_blank"
                rel="noopener noreferrer"
                className="text-[12.5px] font-medium text-[#d36500] hover:underline whitespace-nowrap"
              >
                Search on {meta.domain} &#8599;
              </a>
            )}
            <button
              type="button"
              onClick={() => setOpenQueryId(null)}
              className="rounded-[4px] border border-[#e5e5e5] bg-white px-2.5 py-1 text-[12.5px] font-medium text-[#4a5b6d] hover:border-[#cccccc] hover:text-black"
            >
              Close &times;
            </button>
          </div>
        </div>

        {relevantProducts.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-[13px]">
              <thead>
                <tr className="border-b border-[#e5e5e5] text-[11px] font-semibold uppercase tracking-[0.05em] text-[#4a5b6d]">
                  <th className="px-2.5 py-2 text-left">Product</th>
                  <th className="px-2.5 py-2 text-left">Brand</th>
                  <th className="px-2.5 py-2 text-left">Today</th>
                  <th className="px-2.5 py-2 text-left">After enrichment</th>
                  <th className="px-2.5 py-2 text-left">Word / data that was missing</th>
                </tr>
              </thead>
              <tbody>
                {relevantProducts.map((prod) => {
                  const posVal = q.pos[String(prod.n)];
                  const foundToday = posVal !== null && posVal !== undefined && posVal <= 20;
                  const foundAfter = afterSet.has(prod.n);
                  const diagnostic = foundToday
                    ? '—'
                    : computeProductQueryDiagnostic(prod, q);

                  return (
                    <tr key={prod.n} className="border-b border-[#e5e5e5] hover:bg-[#f8f8f8]">
                      <td className="px-2.5 py-2.5">
                        <button
                          type="button"
                          onClick={() => onOpenProduct(prod.n)}
                          className="text-left font-medium text-[#d36500] hover:underline"
                        >
                          {prod.name} &rsaquo;
                        </button>{' '}
                        <a
                          href={safeHttpUrl(prod.url)}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="whitespace-nowrap text-[12px] text-[#4a5b6d] hover:text-[#ff7a00] hover:underline"
                        >
                          {meta.domain} &#8599;
                        </a>
                      </td>
                      <td className="px-2.5 py-2.5 text-[#6b7280]">{prod.brand || '—'}</td>
                      <td
                        className={`px-2.5 py-2.5 whitespace-nowrap ${
                          foundToday ? 'font-semibold text-[#d36500]' : 'text-[#4a5b6d]'
                        }`}
                      >
                        {foundToday ? `Found · #${posVal}` : 'Missed'}
                      </td>
                      <td
                        className={`px-2.5 py-2.5 whitespace-nowrap ${
                          foundAfter ? 'font-semibold text-[#d36500]' : 'text-[#4a5b6d]'
                        }`}
                      >
                        {foundAfter ? 'Found' : 'Pending'}
                      </td>
                      <td className="px-2.5 py-2.5 text-[#4b5563]">{diagnostic}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="text-[12.5px] text-[#4a5b6d]">
            No sampled product matches this query criteria.
          </p>
        )}

        {wrongRows.length > 0 && (
          <div className="mt-3 text-[12.5px] text-[#4a5b6d]">
            <b className="text-black">Non-matching results ranked on page 1:</b>{' '}
            {wrongRows.map((w) => `#${w.rank} ${w.product_name}`).join(' · ')}
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="space-y-4">
      {/* Card 1: Discovery by query type */}
      <section className="rounded-[6px] border border-[#e5e5e5] bg-white p-5">
        <h3 className="text-[15px] font-bold text-black">Discovery by query type</h3>
        <p className="mt-0.5 mb-3 text-[12.5px] text-[#4a5b6d]">
          Select a card to filter the queries
        </p>

        <div
          className={`grid grid-cols-1 gap-3 sm:grid-cols-2 ${
            filterCards.length === 3 ? 'lg:grid-cols-3' : 'lg:grid-cols-4'
          }`}
        >
          {filterCards.map((card) => {
            const isSel = activeFilterId === card.id;
            const totalRel = card.queries.reduce((acc, q) => acc + q.rel.length, 0);
            const totalToday = card.queries.reduce(
              (acc, q) => acc + getQueryTodayFound(q),
              0
            );
            const totalAfter = card.queries.reduce(
              (acc, q) => acc + q.after_found.length,
              0
            );
            const tPct = pct(totalToday, totalRel);
            const aPct = pct(totalAfter, totalRel);

            return (
              <button
                key={card.id}
                type="button"
                onClick={() => {
                  setActiveFilterId((prev) => (prev === card.id ? 'ALL' : card.id));
                  setOpenQueryId(null);
                }}
                className={`w-full rounded-[6px] text-left transition-all ${
                  isSel
                    ? 'border-2 border-[#ff7a00] bg-[#fff7f2] px-[15px] py-[13px] shadow-[0_0_0_3px_rgba(255,122,0,0.14)]'
                    : 'border border-[#e5e5e5] bg-white px-4 py-3.5 hover:border-[#adbed0]'
                }`}
              >
                <div className="text-[14px] font-bold text-black">{card.title}</div>
                <div className="mt-0.5 truncate text-[12px] text-[#4a5b6d]">{card.subtitle}</div>

                <div className="mt-2.5 flex justify-between text-[12px]">
                  <span className="text-[#4a5b6d]">Found today</span>
                  <b className="text-black">{tPct}%</b>
                </div>
                <div className="mt-1 mb-2 h-[8px] w-full overflow-hidden rounded-[4px] bg-[#e5e7eb]">
                  <div
                    style={{ width: `${Math.max(tPct, tPct > 0 ? 2 : 0)}%` }}
                    className="h-full rounded-[4px] bg-[#9ca3af] transition-all duration-300"
                  />
                </div>

                <div className="flex justify-between text-[12px]">
                  <span className="text-[#4a5b6d]">Found after</span>
                  <b className="text-[#d36500]">{aPct}%</b>
                </div>
                <div className="mt-1 mb-2.5 h-[8px] w-full overflow-hidden rounded-[4px] bg-[#e5e7eb]">
                  <div
                    style={{ width: `${Math.max(aPct, aPct > 0 ? 2 : 0)}%` }}
                    className="h-full rounded-[4px] bg-[#ff7a00] transition-all duration-300"
                  />
                </div>

                <div className="border-t border-[#e5e5e5] pt-2 text-[12px] leading-[1.45] text-[#4b5563]">
                  <b>Missed because:</b> {topMissedReason(card.queries)}
                </div>
              </button>
            );
          })}
        </div>
      </section>

      {/* Card 2: Query results */}
      <section className="rounded-[6px] border border-[#e5e5e5] bg-white p-5">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-[15px] font-bold text-black">Query results</h3>
            <p className="mt-0.5 text-[12.5px] text-[#4a5b6d]">
              Select a query to see its products
              {activeCard && (
                <>
                  {' '}
                  &middot; showing {activeCard.title.toLowerCase()} &middot;{' '}
                  <button
                    type="button"
                    onClick={() => {
                      setActiveFilterId('ALL');
                      setOpenQueryId(null);
                    }}
                    className="font-semibold text-[#d36500] hover:underline"
                  >
                    show all
                  </button>
                </>
              )}
            </p>
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-[13px]">
            <thead>
              <tr className="border-b border-[#e5e5e5] text-[11px] font-semibold uppercase tracking-[0.05em] text-[#4a5b6d]">
                <th className="px-2.5 py-2 text-left">Shopper query</th>
                <th className="px-2.5 py-2 text-left">Mode</th>
                <th className="px-2.5 py-2 text-left">Words that need data</th>
                <th className="px-2.5 py-2 text-right">Relevant</th>
                <th className="px-2.5 py-2 text-right">Found today</th>
                <th className="px-2.5 py-2 text-right">Found after</th>
                <th className="px-2.5 py-2 text-left">Main reason missed</th>
              </tr>
            </thead>
            <tbody>
              {displayedQueries.map((q) => {
                const isOpen = openQueryId === q.id;
                const ft = getQueryTodayFound(q);
                const fa = q.after_found.length;

                return (
                  <React.Fragment key={q.id}>
                    <tr
                      ref={(el) => {
                        rowRefs.current[q.id] = el;
                      }}
                      onClick={() => setOpenQueryId(isOpen ? null : q.id)}
                      className={`cursor-pointer border-b border-[#e5e5e5] transition-colors ${
                        isOpen ? 'bg-[#fff7f2]' : 'hover:bg-[#f8f8f8]'
                      }`}
                    >
                      <td className="px-2.5 py-2.5 font-bold text-black">
                        <div>{q.q}</div>
                        {q.capture_status === 'high_unconfirmed' && (
                          <span className="mt-1 inline-block rounded-full border border-amber-300 bg-amber-50 px-2 py-0.5 text-[10.5px] font-semibold text-amber-900">
                            {q.unconfirmed_pct ? `${q.unconfirmed_pct}% unconfirmed` : '>50% unconfirmed'}
                          </span>
                        )}
                        {q.capture_status === 'failed_capture' && (
                          <span className="mt-1 inline-block rounded-full border border-red-200 bg-red-50 px-2 py-0.5 text-[10.5px] font-semibold text-red-700">
                            Capture flagged
                          </span>
                        )}
                      </td>
                      <td className="px-2.5 py-2.5">
                        <span
                          className={`inline-block rounded-full px-2 py-0.5 text-[11px] font-semibold whitespace-nowrap ${
                            q.simulated
                              ? 'bg-[#f2f3f5] text-[#4a5b6d]'
                              : 'bg-[#fff7f2] text-[#d36500] border border-[#d36500]/30'
                          }`}
                        >
                          {q.simulated ? 'OFFLINE' : 'LIVE'}
                        </span>
                      </td>
                      <td className="px-2.5 py-2.5 text-[#6b7280]">
                        {getQueryKeywordsLabel(q)}
                      </td>
                      <td className="px-2.5 py-2.5 text-right tabular-nums text-black">
                        {q.rel.length}
                      </td>
                      <td className="px-2.5 py-2.5 text-right tabular-nums">
                        <span className="inline-block min-w-[26px] rounded-full bg-[#e5e7eb] px-2 py-0.5 text-center text-[12px] font-semibold text-[#374151]">
                          {ft}
                        </span>
                      </td>
                      <td className="px-2.5 py-2.5 text-right tabular-nums">
                        <span className="inline-block min-w-[26px] rounded-full bg-[#fff7f2] border border-[#d36500]/30 px-2 py-0.5 text-center text-[12px] font-semibold text-[#d36500]">
                          {fa}
                        </span>
                      </td>
                      <td className="px-2.5 py-2.5 text-[#6b7280]">
                        {q.capture_status && q.capture_status !== 'ok' && q.capture_warning
                          ? q.capture_warning
                          : q.reason || '—'}
                      </td>
                    </tr>
                    {isOpen && (
                      <tr>
                        <td colSpan={7} className="p-0 border-b border-[#e5e5e5]">
                          {renderQueryDrilldown(q)}
                        </td>
                      </tr>
                    )}
                  </React.Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
};
