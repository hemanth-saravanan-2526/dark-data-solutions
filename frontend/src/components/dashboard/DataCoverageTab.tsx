import React, { useMemo, useState } from 'react';
import { safeHttpUrl } from '../../utils/safeUrl';
import type { AttributeSpec, AuditedProduct, DashboardDataset } from '../../types';
import {
  buildBrandGroups,
  formatSegmentLabel,
  getAfterChipInfo,
  getTodayChipInfo,
  isApplicable,
  isEnriched,
  isInFilter,
  isPendingApproval,
  isShortHeadSegment,
  pct,
  summarizeAttributeSources,
} from './dashboardHelpers';

interface DataCoverageTabProps {
  dataset: DashboardDataset;
  onOpenProduct: (productN: number) => void;
}

type SegmentFilter = 'All' | 'Short head' | 'Long tail';

export const DataCoverageTab: React.FC<DataCoverageTabProps> = ({
  dataset,
  onOpenProduct,
}) => {
  const { meta, schema, products } = dataset;
  const [seg, setSeg] = useState<SegmentFilter>('All');
  const [selectedCard, setSelectedCard] = useState<string | null>(null);

  const allAttrs: AttributeSpec[] = useMemo(
    () => [...schema.decision_attrs, ...schema.filter_attrs],
    [schema]
  );

  const bsCount = useMemo(
    () => products.filter((p) => isShortHeadSegment(p.seg)).length,
    [products]
  );
  const ltCount = useMemo(
    () => products.filter((p) => !isShortHeadSegment(p.seg)).length,
    [products]
  );

  const filteredProducts = useMemo(() => {
    if (seg === 'All') return products;
    if (seg === 'Short head') return products.filter((p) => isShortHeadSegment(p.seg));
    return products.filter((p) => !isShortHeadSegment(p.seg));
  }, [products, seg]);

  const brandGroups = useMemo(
    () => buildBrandGroups(filteredProducts),
    [filteredProducts]
  );

  const toggleCard = (key: string) => {
    setSelectedCard((prev) => (prev === key ? null : key));
  };

  const chunkedAttrRows = useMemo(() => {
    const rows: AttributeSpec[][] = [];
    for (let i = 0; i < allAttrs.length; i += 4) {
      rows.push(allAttrs.slice(i, i + 4));
    }
    return rows;
  }, [allAttrs]);

  const selectedAttrSpec =
    selectedCard && selectedCard.startsWith('a:')
      ? allAttrs.find((a) => `a:${a.name}` === selectedCard)
      : undefined;

  const selectedAttrRowIndex = selectedAttrSpec
    ? Math.floor(allAttrs.findIndex((a) => a.name === selectedAttrSpec.name) / 4)
    : -1;

  const selectedBrandGroup =
    selectedCard && selectedCard.startsWith('b:')
      ? brandGroups.find((g) => `b:${g.name}` === selectedCard)
      : undefined;

  const renderDualBars = (tPct: number, aPct: number, footerText: string) => (
    <>
      <div className="mt-2.5 flex justify-between text-[12px]">
        <span className="text-[#4a5b6d]">Today</span>
        <b className="text-black">{tPct}%</b>
      </div>
      <div className="mt-1 mb-2 h-[8px] w-full overflow-hidden rounded-[4px] bg-[#e5e7eb]">
        <div
          style={{ width: `${Math.max(tPct, tPct > 0 ? 2 : 0)}%` }}
          className="h-full rounded-[4px] bg-[#9ca3af] transition-all duration-300"
        />
      </div>

      <div className="flex justify-between text-[12px]">
        <span className="text-[#4a5b6d]">After enrichment</span>
        <b className="text-[#d36500]">{aPct}%</b>
      </div>
      <div className="mt-1 mb-2.5 h-[8px] w-full overflow-hidden rounded-[4px] bg-[#e5e7eb]">
        <div
          style={{ width: `${Math.max(aPct, aPct > 0 ? 2 : 0)}%` }}
          className="h-full rounded-[4px] bg-[#ff7a00] transition-all duration-300"
        />
      </div>

      <div className="border-t border-[#e5e5e5] pt-2 text-[12px] leading-[1.45] text-[#4b5563]">
        {footerText}
      </div>
    </>
  );

  const renderAttributeDrilldown = (spec: AttributeSpec) => {
    const attrName = spec.name;
    const enrichedCnt = filteredProducts.filter((p) => isEnriched(p, attrName)).length;
    const pendingCnt = filteredProducts.filter((p) => isPendingApproval(p, attrName)).length;

    return (
      <div className="my-3 rounded-[6px] border border-[#ff7a00] border-t-4 bg-white p-4">
        <div className="mb-3 flex items-start justify-between gap-3">
          <div>
            <h4 className="text-[15px] font-bold text-black">
              {spec.label || spec.name} &middot; {filteredProducts.length} products
            </h4>
            <div className="mt-0.5 text-[12.5px] text-[#4a5b6d]">
              {enrichedCnt} enriched
              {pendingCnt > 0 ? ` · ${pendingCnt} need review` : ''} &middot; select a
              product to open its detail
            </div>
          </div>
          <button
            type="button"
            onClick={() => setSelectedCard(null)}
            className="rounded-[4px] border border-[#e5e5e5] bg-white px-2.5 py-1 text-[12.5px] font-medium text-[#4a5b6d] hover:border-[#cccccc] hover:text-black"
          >
            Close &times;
          </button>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-[13px]">
            <thead>
              <tr className="border-b border-[#e5e5e5] text-[11px] font-semibold uppercase tracking-[0.05em] text-[#4a5b6d]">
                <th className="px-2.5 py-2 text-left">Product</th>
                <th className="px-2.5 py-2 text-left">Brand</th>
                <th className="px-2.5 py-2 text-left">Today</th>
                <th className="px-2.5 py-2 text-left">After enrichment</th>
                <th className="px-2.5 py-2 text-left">Where the value comes from</th>
              </tr>
            </thead>
            <tbody>
              {filteredProducts.map((p: AuditedProduct) => {
                const tState = p.today[attrName];
                const aState = p.after[attrName];
                const tChip = getTodayChipInfo(tState?.st);
                const aChip = getAfterChipInfo(aState);

                return (
                  <tr key={p.n} className="border-b border-[#e5e5e5] hover:bg-[#f8f8f8]">
                    <td className="px-2.5 py-2.5">
                      <button
                        type="button"
                        onClick={() => onOpenProduct(p.n)}
                        className="text-left font-medium text-[#d36500] hover:underline"
                      >
                        {p.name} &rsaquo;
                      </button>{' '}
                      <a
                        href={safeHttpUrl(p.url)}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="whitespace-nowrap text-[12px] text-[#4a5b6d] hover:text-[#ff7a00] hover:underline"
                      >
                        {meta.domain} &#8599;
                      </a>
                    </td>
                    <td className="px-2.5 py-2.5 text-[#6b7280]">{p.brand || '—'}</td>
                    <td className="px-2.5 py-2.5">
                      <span
                        className={`inline-block rounded-full px-2.5 py-0.5 text-[11px] font-semibold whitespace-nowrap ${tChip.cls}`}
                      >
                        {tChip.label}
                      </span>
                      {tState?.ev && (
                        <div className="mt-1 text-[12px] text-[#4a5b6d]">{tState.ev}</div>
                      )}
                    </td>
                    <td className="px-2.5 py-2.5">
                      <div className="flex flex-wrap items-center gap-1.5">
                        {aChip.kind === 'pending' ? (
                          <span className="inline-block rounded-full border border-dashed border-[#94a3b8] bg-white px-2.5 py-0.5 text-[11px] font-semibold text-[#475569] whitespace-nowrap">
                            {aChip.label}
                          </span>
                        ) : aChip.kind === 'nap' ? (
                          <span className="inline-block rounded-full bg-[#f2f3f5] px-2.5 py-0.5 text-[11px] font-semibold text-[#6b7280] whitespace-nowrap">
                            {aChip.label}
                          </span>
                        ) : (
                          <span className="inline-block rounded-full bg-[#fff7f2] border border-[#d36500]/30 px-2.5 py-0.5 text-[11px] font-semibold text-[#d36500] whitespace-nowrap">
                            {aChip.label}
                          </span>
                        )}
                        {aChip.inReview && (
                          <span className="inline-block rounded-full border border-dashed border-[#94a3b8] bg-white px-2 py-0.5 text-[10.5px] font-semibold text-[#475569]">
                            In review
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="px-2.5 py-2.5 text-[#4b5563]">{aState?.src || '—'}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
    );
  };

  const renderBrandDrilldown = () => {
    if (!selectedBrandGroup) return null;
    const list = selectedBrandGroup.products;

    return (
      <div className="mt-3 rounded-[6px] border border-[#ff7a00] border-t-4 bg-white p-4">
        <div className="mb-3 flex items-start justify-between gap-3">
          <div>
            <h4 className="text-[15px] font-bold text-black">
              {selectedBrandGroup.name} &middot; {list.length} product
              {list.length > 1 ? 's' : ''}
            </h4>
            <div className="mt-0.5 text-[12.5px] text-[#4a5b6d]">
              Attributes today &rarr; after enrichment &middot; select a product to open its detail
            </div>
          </div>
          <button
            type="button"
            onClick={() => setSelectedCard(null)}
            className="rounded-[4px] border border-[#e5e5e5] bg-white px-2.5 py-1 text-[12.5px] font-medium text-[#4a5b6d] hover:border-[#cccccc] hover:text-black"
          >
            Close &times;
          </button>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-[13px]">
            <thead>
              <tr className="border-b border-[#e5e5e5] text-[11px] font-semibold uppercase tracking-[0.05em] text-[#4a5b6d]">
                <th className="px-2.5 py-2 text-left">Product</th>
                <th className="px-2.5 py-2 text-left">Brand</th>
                <th className="px-2.5 py-2 text-left">Segment</th>
                <th className="px-2.5 py-2 text-right">Today &rarr; after enrichment</th>
                <th className="px-2.5 py-2 text-left">Still open</th>
              </tr>
            </thead>
            <tbody>
              {list.map((p) => {
                const appAttrs = allAttrs.filter((a) => isApplicable(p, a.name));
                const tCnt = appAttrs.filter((a) => isInFilter(p, a.name)).length;
                const aCnt = appAttrs.filter((a) => isEnriched(p, a.name)).length;
                const openAttrs = appAttrs.filter((a) => isPendingApproval(p, a.name));

                return (
                  <tr key={p.n} className="border-b border-[#e5e5e5] hover:bg-[#f8f8f8]">
                    <td className="px-2.5 py-2.5">
                      <button
                        type="button"
                        onClick={() => onOpenProduct(p.n)}
                        className="text-left font-medium text-[#d36500] hover:underline"
                      >
                        {p.name} &rsaquo;
                      </button>{' '}
                      <a
                        href={safeHttpUrl(p.url)}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="whitespace-nowrap text-[12px] text-[#4a5b6d] hover:text-[#ff7a00] hover:underline"
                      >
                        {meta.domain} &#8599;
                      </a>
                    </td>
                    <td className="px-2.5 py-2.5 text-[#6b7280]">{p.brand || '—'}</td>
                    <td className="px-2.5 py-2.5 text-[#6b7280]">{formatSegmentLabel(p.seg)}</td>
                    <td className="px-2.5 py-2.5 text-right font-semibold tabular-nums text-black">
                      {tCnt} &rarr; {aCnt} of {appAttrs.length}
                    </td>
                    <td className="px-2.5 py-2.5 text-[#4b5563]">
                      {openAttrs.length > 0
                        ? `${openAttrs.map((a) => a.name.toLowerCase()).join(', ')} (need review)`
                        : '—'}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
    );
  };

  return (
    <div className="space-y-4">
      {/* Card 1: Coverage by attribute */}
      <section className="rounded-[6px] border border-[#e5e5e5] bg-white p-5">
        <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
          <div>
            <h3 className="text-[15px] font-bold text-black">Coverage by attribute</h3>
            <p className="mt-0.5 text-[12.5px] text-[#4a5b6d]">
              Select a card to see its products
            </p>
          </div>

          {/* Segmented filter pill */}
          <div className="flex gap-1 rounded-[6px] bg-[#f2f3f5] p-0.5">
            {(
              [
                ['All', `All ${products.length}`],
                ['Short head', `Short head · ${bsCount}`],
                ['Long tail', `Long tail · ${ltCount}`],
              ] as Array<[SegmentFilter, string]>
            ).map(([val, label]) => {
              const active = seg === val;
              return (
                <button
                  key={val}
                  type="button"
                  aria-pressed={active}
                  onClick={() => {
                    setSeg(val);
                    setSelectedCard(null);
                  }}
                  className={`rounded-[4px] px-3 py-1.5 text-[12.5px] transition-all ${
                    active
                      ? 'bg-white font-semibold text-black shadow-[0_1px_2px_rgba(0,0,0,0.08)]'
                      : 'text-[#4a5b6d] hover:text-black'
                  }`}
                >
                  {label}
                </button>
              );
            })}
          </div>
        </div>

        <div className="space-y-3">
          {chunkedAttrRows.map((rowAttrs, rowIdx) => (
            <React.Fragment key={rowIdx}>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
                {rowAttrs.map((spec) => {
                  const key = `a:${spec.name}`;
                  const isSel = selectedCard === key;
                  const applicable = filteredProducts.filter((p) =>
                    isApplicable(p, spec.name)
                  );
                  const tCnt = applicable.filter((p) => isInFilter(p, spec.name)).length;
                  const aCnt = applicable.filter((p) => isEnriched(p, spec.name)).length;
                  const tPct = pct(tCnt, applicable.length);
                  const aPct = pct(aCnt, applicable.length);
                  const sources = summarizeAttributeSources(spec.name, applicable);

                  return (
                    <button
                      key={spec.name}
                      type="button"
                      onClick={() => toggleCard(key)}
                      className={`w-full rounded-[6px] text-left transition-all ${
                        isSel
                          ? 'border-2 border-[#ff7a00] bg-[#fff7f2] px-[15px] py-[13px] shadow-[0_0_0_3px_rgba(255,122,0,0.14)]'
                          : 'border border-[#e5e5e5] bg-white px-4 py-3.5 hover:border-[#adbed0]'
                      }`}
                    >
                      <div className="text-[14px] font-bold text-black">
                        {spec.label || spec.name}
                      </div>
                      <div className="mt-0.5 text-[12px] text-[#4a5b6d]">
                        {applicable.length} products
                      </div>
                      {renderDualBars(tPct, aPct, `Comes from: ${sources}`)}
                    </button>
                  );
                })}
              </div>
              {selectedAttrSpec && selectedAttrRowIndex === rowIdx && renderAttributeDrilldown(selectedAttrSpec)}
            </React.Fragment>
          ))}
        </div>
      </section>

      {/* Card 2: Coverage by brand */}
      <section className="rounded-[6px] border border-[#e5e5e5] bg-white p-5">
        <div className="mb-3">
          <h3 className="text-[15px] font-bold text-black">Coverage by brand</h3>
          <p className="mt-0.5 text-[12.5px] text-[#4a5b6d]">
            Select a card to see its products
          </p>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {brandGroups.map((grp) => {
            const key = `b:${grp.name}`;
            const isSel = selectedCard === key;
            const totalCells = grp.products.reduce(
              (acc, p) => acc + allAttrs.filter((a) => isApplicable(p, a.name)).length,
              0
            );
            const todayCells = grp.products.reduce(
              (acc, p) =>
                acc +
                allAttrs.filter((a) => isApplicable(p, a.name) && isInFilter(p, a.name))
                  .length,
              0
            );
            const afterCells = grp.products.reduce(
              (acc, p) =>
                acc +
                allAttrs.filter((a) => isApplicable(p, a.name) && isEnriched(p, a.name))
                  .length,
              0
            );
            const tPct = pct(todayCells, totalCells);
            const aPct = pct(afterCells, totalCells);

            const gapAttrs = allAttrs
              .map((a) => ({
                name: a.name,
                missing: grp.products.filter(
                  (p) => isApplicable(p, a.name) && !isInFilter(p, a.name)
                ).length,
              }))
              .filter((x) => x.missing > 0)
              .sort((a, b) => b.missing - a.missing)
              .slice(0, 2)
              .map((x) => x.name.toLowerCase());

            const groupBs = grp.products.filter((p) => isShortHeadSegment(p.seg)).length;
            const segDesc =
              groupBs > 0
                ? `${groupBs} short head`
                : 'long tail';
            const extraBrand =
              grp.distinctBrandCount > 1 ? ` · ${grp.distinctBrandCount} brands` : '';

            return (
              <button
                key={grp.name}
                type="button"
                onClick={() => toggleCard(key)}
                className={`w-full rounded-[6px] text-left transition-all ${
                  isSel
                    ? 'border-2 border-[#ff7a00] bg-[#fff7f2] px-[15px] py-[13px] shadow-[0_0_0_3px_rgba(255,122,0,0.14)]'
                    : 'border border-[#e5e5e5] bg-white px-4 py-3.5 hover:border-[#adbed0]'
                }`}
              >
                <div className="truncate text-[14px] font-bold text-black">{grp.name}</div>
                <div className="mt-0.5 text-[12px] text-[#4a5b6d]">
                  {grp.products.length} product{grp.products.length > 1 ? 's' : ''} &middot;{' '}
                  {segDesc}
                  {extraBrand}
                </div>
                {renderDualBars(tPct, aPct, `Main gap: ${gapAttrs.join(', ') || '—'}`)}
              </button>
            );
          })}
        </div>

        {renderBrandDrilldown()}
      </section>
    </div>
  );
};
