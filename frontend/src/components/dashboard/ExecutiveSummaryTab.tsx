import React, { useEffect, useMemo, useState } from 'react';
import type { AttributeSpec, CompetitorAttributeScore, DashboardDataset } from '../../types';
import { pct } from './dashboardHelpers';

interface ExecutiveSummaryTabProps {
  dataset: DashboardDataset;
}

interface BreakdownTile {
  count: number;
  label: string;
  bg: string;
  fg: string;
  dashed?: boolean;
}

const VALUE_RAMP: Array<[string, string]> = [
  ['#b85600', '#ffffff'],
  ['#d36500', '#ffffff'],
  ['#ff7a00', '#ffffff'],
  ['#ff9e44', '#1f2937'],
  ['#ffd7b0', '#7c2d12'],
  ['#e5e7eb', '#374151'],
];

export const ExecutiveSummaryTab: React.FC<ExecutiveSummaryTabProps> = ({ dataset }) => {
  const { meta, schema, products, queries, key_findings, summary_metrics: sm, competitor_benchmark } = dataset;

  const competitorByAttr = useMemo(() => {
    const map = new Map<string, CompetitorAttributeScore>();
    if (!competitor_benchmark?.attributes) return map;
    for (const item of competitor_benchmark.attributes) {
      map.set(item.attribute, item);
      map.set(item.attribute.toLowerCase(), item);
    }
    return map;
  }, [competitor_benchmark]);

  const hasCompetitors = Boolean(
    competitor_benchmark && competitor_benchmark.attributes && competitor_benchmark.attributes.length > 0
  );
  const tableColSpan = hasCompetitors ? 4 : 3;

  const allOrderedAttrs = useMemo(
    () => [...schema.decision_attrs, ...schema.filter_attrs],
    [schema]
  );

  const attrLabelByName = useMemo(() => {
    const map = new Map<string, string>();
    for (const a of allOrderedAttrs) {
      map.set(a.name, a.label || a.name);
      map.set(a.name.toLowerCase(), a.label || a.name);
    }
    return map;
  }, [allOrderedAttrs]);

  const [selectedAttrName, setSelectedAttrName] = useState<string>(
    allOrderedAttrs[0]?.name || ''
  );

  useEffect(() => {
    setSelectedAttrName(allOrderedAttrs[0]?.name || '');
  }, [meta.run_id, allOrderedAttrs]);

  const selectedSpec: AttributeSpec | undefined =
    allOrderedAttrs.find((a) => a.name === selectedAttrName) || allOrderedAttrs[0];

  const kpi1 = sm.kpi1;
  const kpi2 = sm.kpi2_attr;
  const pilot = sm.pilot_lift;

  const activeFiltersTodayList = useMemo(() => {
    return allOrderedAttrs
      .filter((a) => (sm.per_attribute[a.name]?.in_filter_today || 0) > 0)
      .map((a) => a.label || a.name);
  }, [allOrderedAttrs, sm.per_attribute]);

  const foundTodayPct = pct(pilot.found_today, pilot.total_pairs);
  const foundAfterPct = pct(pilot.found_after, pilot.total_pairs);

  const searchModeSubtitle =
    meta.search_mode === 'live'
      ? `today = live search on ${meta.domain}, after = enriched`
      : meta.search_mode === 'hybrid'
        ? `today = live & offline audit on ${meta.domain}, after = enriched`
        : `today = offline audit for ${meta.domain}, after = enriched`;

  // Compute TODAY tiles and AFTER ENRICHMENT tiles for selected attribute
  const { todayTiles, afterTiles } = useMemo(() => {
    if (!selectedSpec) return { todayTiles: [] as BreakdownTile[], afterTiles: [] as BreakdownTile[] };
    const attrName = selectedSpec.name;

    // 1. TODAY source buckets
    const todayCounts = {
      filter: 0,
      page: 0,
      name: 0,
      na: 0,
      nap: 0,
    };
    for (const p of products) {
      const st = p.today[attrName]?.st || 'na';
      if (st === 'filter') todayCounts.filter += 1;
      else if (st === 'page') todayCounts.page += 1;
      else if (st === 'name') todayCounts.name += 1;
      else if (st === 'nap') todayCounts.nap += 1;
      else todayCounts.na += 1;
    }

    const todayDefs: Array<[keyof typeof todayCounts, string, string, string]> = [
      ['filter', 'Shopper filter', '#b85600', '#ffffff'],
      ['page', 'Product page', '#ff7a00', '#ffffff'],
      ['name', 'Product name', '#ffd7b0', '#7c2d12'],
      ['na', 'Not available', '#e5e7eb', '#374151'],
      ['nap', 'Not applicable', '#f2f3f5', '#4a5b6d'],
    ];
    const tTiles: BreakdownTile[] = todayDefs
      .filter(([key]) => todayCounts[key] > 0)
      .map(([key, label, bg, fg]) => ({
        count: todayCounts[key],
        label,
        bg,
        fg,
      }));

    // 2. AFTER ENRICHMENT value distribution tiles
    const valCounts = new Map<string, number>();
    let pendingCount = 0;
    let napCount = 0;

    for (const p of products) {
      const a = p.after[attrName];
      const t = p.today[attrName];
      if ((t && t.st === 'nap') || (a && a.nap)) {
        napCount += 1;
        continue;
      }
      if (!a || a.nba || !a.v) {
        pendingCount += 1;
        continue;
      }
      if (selectedSpec.multi_value && a.v.includes(',')) {
        for (const part of a.v.split(',')) {
          const clean = part.trim();
          if (clean) {
            valCounts.set(clean, (valCounts.get(clean) || 0) + 1);
          }
        }
      } else {
        const clean = a.v.trim();
        valCounts.set(clean, (valCounts.get(clean) || 0) + 1);
      }
    }

    let orderedEntries: Array<[string, number]>;
    if (selectedSpec.allowed_values && selectedSpec.allowed_values.length > 0) {
      const orderIndex = new Map<string, number>();
      selectedSpec.allowed_values.forEach((v, idx) => orderIndex.set(v.toLowerCase(), idx));
      orderedEntries = Array.from(valCounts.entries()).sort((a, b) => {
        const ia = orderIndex.get(a[0].toLowerCase()) ?? 999;
        const ib = orderIndex.get(b[0].toLowerCase()) ?? 999;
        if (ia !== ib) return ia - ib;
        return b[1] - a[1];
      });
    } else {
      orderedEntries = Array.from(valCounts.entries()).sort((a, b) => b[1] - a[1]);
    }

    if (orderedEntries.length > 6) {
      const otherTotal = orderedEntries.slice(5).reduce((sum, [, n]) => sum + n, 0);
      orderedEntries = [...orderedEntries.slice(0, 5), ['Other', otherTotal]];
    }

    const aTiles: BreakdownTile[] = orderedEntries.map(([label, count], idx) => {
      const [bg, fg] = VALUE_RAMP[Math.min(idx, VALUE_RAMP.length - 1)];
      return { count, label, bg, fg };
    });

    if (pendingCount > 0) {
      aTiles.push({
        count: pendingCount,
        label: 'Needs review',
        bg: '#ffffff',
        fg: '#4a5b6d',
        dashed: true,
      });
    }
    if (napCount > 0) {
      aTiles.push({
        count: napCount,
        label: 'Not applicable',
        bg: '#f2f3f5',
        fg: '#4a5b6d',
      });
    }

    return { todayTiles: tTiles, afterTiles: aTiles };
  }, [products, selectedSpec]);

  const renderTileGrid = (tiles: BreakdownTile[]) => {
    const cols = Math.min(Math.max(tiles.length, 3), 5);
    return (
      <div
        className="grid gap-2"
        style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` }}
      >
        {tiles.map((tile) => (
          <div
            key={tile.label}
            style={{
              backgroundColor: tile.bg,
              color: tile.fg,
              border: tile.dashed ? '1.5px dashed #94a3b8' : `1px solid ${tile.bg}`,
            }}
            className="rounded-[5px] px-2 py-2.5 text-center"
          >
            <b className="block text-[20px] font-bold leading-tight">{tile.count}</b>
            <span className="mt-0.5 block text-[11.5px] font-medium leading-snug opacity-95">
              {tile.label}
            </span>
          </div>
        ))}
      </div>
    );
  };

  return (
    <div className="space-y-4">
      {/* Top 4 KPI Cards (exact reference structure with orange top border) */}
      <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-4">
        {/* KPI 1 */}
        <div className="rounded-[6px] border border-[#e5e5e5] border-t-4 border-t-[#ff7a00] bg-white px-4 py-3.5">
          <div className="text-[11px] font-bold uppercase tracking-[0.06em] text-[#4a5b6d]">
            Attribute coverage
          </div>
          <div className="mt-1.5 flex items-baseline gap-1.5 text-[24px] font-bold leading-none">
            <span className="text-[#6b7280]">{kpi1.today_pct}%</span>
            <span className="text-[14px] font-normal text-[#4a5b6d]">&rarr;</span>
            <span className="text-[#ff7a00]">{kpi1.after_pct}%</span>
          </div>
          <div className="mt-1.5 text-[12.5px] text-[#4a5b6d]">
            {schema.decision_attrs.length} decision attributes &times; {meta.sample_size} products
          </div>
        </div>

        {/* KPI 2 */}
        <div className="rounded-[6px] border border-[#e5e5e5] border-t-4 border-t-[#ff7a00] bg-white px-4 py-3.5">
          <div className="text-[11px] font-bold uppercase tracking-[0.06em] text-[#4a5b6d]">
            {kpi2 ? `Products with ${attrLabelByName.get(kpi2.name) || kpi2.name}` : 'Top attribute recovery'}
          </div>
          <div className="mt-1.5 flex items-baseline gap-1.5 text-[24px] font-bold leading-none">
            <span className="text-[#6b7280]">{kpi2 ? kpi2.in_filter_today : 0}</span>
            <span className="text-[14px] font-normal text-[#4a5b6d]">&rarr;</span>
            <span className="text-[#ff7a00]">{kpi2 ? kpi2.after_enrichment : 0}</span>
            <span className="text-[14px] font-normal text-[#4a5b6d]">
              of {kpi2 ? kpi2.applicable : meta.sample_size}
            </span>
          </div>
          <div className="mt-1.5 text-[12.5px] text-[#4a5b6d]">
            {kpi2
              ? `${kpi2.dark_data_on_page} in page text only · ${kpi2.need_brand_approval} need review`
              : 'No attribute data'}
          </div>
        </div>

        {/* KPI 3 */}
        <div className="rounded-[6px] border border-[#e5e5e5] border-t-4 border-t-[#ff7a00] bg-white px-4 py-3.5">
          <div className="text-[11px] font-bold uppercase tracking-[0.06em] text-[#4a5b6d]">
            Shopper filters available
          </div>
          <div className="mt-1.5 flex items-baseline gap-1.5 text-[24px] font-bold leading-none">
            <span className="text-[#6b7280]">{sm.filters_today_count}</span>
            <span className="text-[14px] font-normal text-[#4a5b6d]">&rarr;</span>
            <span className="text-[#ff7a00]">{sm.filters_after_count}</span>
          </div>
          <div className="mt-1.5 line-clamp-1 text-[12.5px] text-[#4a5b6d]">
            {activeFiltersTodayList.length > 0
              ? `today: ${activeFiltersTodayList.join(', ')}`
              : 'today: no storefront filters detected'}
          </div>
        </div>

        {/* KPI 4 */}
        <div className="rounded-[6px] border border-[#e5e5e5] border-t-4 border-t-[#ff7a00] bg-white px-4 py-3.5">
          <div className="text-[11px] font-bold uppercase tracking-[0.06em] text-[#4a5b6d]">
            Relevant products found by search
          </div>
          <div className="mt-1.5 flex items-baseline gap-1.5 text-[24px] font-bold leading-none">
            <span className="text-[#6b7280]">{foundTodayPct}%</span>
            <span className="text-[14px] font-normal text-[#4a5b6d]">&rarr;</span>
            <span className="text-[#ff7a00]">{foundAfterPct}%</span>
          </div>
          <div className="mt-1.5 text-[12.5px] text-[#4a5b6d]">
            {queries.length} queries · {searchModeSubtitle}
          </div>
        </div>
      </div>

      {/* Main 2-Column Split: Attribute Table Left + Live Selected Tile Card & Key Findings Right */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        {/* Left: Attribute Availability Table */}
        <div className="rounded-[6px] border border-[#e5e5e5] bg-white p-5 lg:col-span-7">
          <h3 className="text-[15px] font-bold text-black">
            Attribute availability &middot; today vs after enrichment
          </h3>
          <p className="mb-3 text-[12.5px] text-[#4a5b6d]">
            Select an attribute to see the breakdown
          </p>

          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-[13px]">
              <thead>
                <tr className="border-b border-[#e5e5e5] text-[11px] font-semibold uppercase tracking-[0.05em] text-[#4a5b6d]">
                  <th className={`${hasCompetitors ? 'w-[145px]' : 'w-[180px]'} px-2.5 py-2 text-left`}>
                    Attribute
                  </th>
                  {hasCompetitors && (
                    <th className="w-[115px] px-2.5 py-2 text-left">Competitors</th>
                  )}
                  <th className="px-2.5 py-2 text-left">Today</th>
                  <th className="px-2.5 py-2 text-left">After enrichment</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td
                    colSpan={tableColSpan}
                    className="px-2.5 pt-3 pb-1 text-[11px] font-bold uppercase tracking-[0.05em] text-[#d36500]"
                  >
                    Attributes shoppers choose on
                  </td>
                </tr>
                {schema.decision_attrs.map((spec) => {
                  const row = sm.per_attribute[spec.name];
                  const tPct = row?.today_pct ?? 0;
                  const aPct = row?.after_pct ?? 0;
                  const isSel = selectedSpec?.name === spec.name;
                  const compScore =
                    competitorByAttr.get(spec.name) || competitorByAttr.get(spec.name.toLowerCase());
                  const totalSlots = Math.max(competitor_benchmark?.competitor_count || 5, 1);
                  const checkedCount = compScore ? Math.min(Math.max(compScore.checked, 0), totalSlots) : 0;
                  const yesCount = compScore ? Math.min(Math.max(compScore.yes, 0), checkedCount) : 0;
                  return (
                    <tr
                      key={spec.name}
                      onClick={() => setSelectedAttrName(spec.name)}
                      className={`cursor-pointer border-b border-[#e5e5e5] transition-colors ${
                        isSel ? 'bg-[#fff7f2]' : 'hover:bg-[#f8f8f8]'
                      }`}
                    >
                      <td
                        className={`px-2.5 py-2.5 ${
                          isSel
                            ? 'font-bold text-black shadow-[inset_3px_0_0_#ff7a00]'
                            : 'font-medium text-[#212121]'
                        }`}
                      >
                        {spec.label || spec.name}
                      </td>
                      {hasCompetitors && (
                        <td className="px-2.5 py-2.5">
                          {compScore ? (
                            <div
                              className="flex items-center gap-[5px]"
                              aria-label={`${yesCount} of ${checkedCount} checked competitors offer ${spec.label || spec.name} filter`}
                            >
                              {Array.from({ length: totalSlots }).map((_, dotIdx) => {
                                let dotClass = 'border border-dashed border-[#cbd5e1] bg-transparent';
                                if (dotIdx < yesCount) {
                                  dotClass = 'bg-[#ff7a00]';
                                } else if (dotIdx < checkedCount) {
                                  dotClass = 'bg-[#e5e7eb]';
                                }
                                return (
                                  <span
                                    key={dotIdx}
                                    className={`inline-block h-[10px] w-[10px] shrink-0 rounded-full ${dotClass}`}
                                  />
                                );
                              })}
                            </div>
                          ) : (
                            <span className="text-[#6b7280]">&mdash;</span>
                          )}
                        </td>
                      )}
                      <td className="px-2.5 py-2.5">
                        <div className="flex items-center gap-2">
                          <div className="h-[14px] flex-1 overflow-hidden rounded-[2px] bg-[#f2f3f5]">
                            <div
                              style={{ width: `${tPct}%` }}
                              className="h-full bg-[#64748b] transition-all duration-300"
                            />
                          </div>
                          <span className="w-[38px] text-right text-[12.5px] font-semibold tabular-nums text-[#475569]">
                            {tPct}%
                          </span>
                        </div>
                      </td>
                      <td className="px-2.5 py-2.5">
                        <div className="flex items-center gap-2">
                          <div className="h-[14px] flex-1 overflow-hidden rounded-[2px] bg-[#f2f3f5]">
                            <div
                              style={{ width: `${aPct}%` }}
                              className="h-full bg-[#ff7a00] transition-all duration-300"
                            />
                          </div>
                          <span className="w-[38px] text-right text-[12.5px] font-semibold tabular-nums text-[#d36500]">
                            {aPct}%
                          </span>
                        </div>
                      </td>
                    </tr>
                  );
                })}

                {schema.filter_attrs.length > 0 && (
                  <>
                    <tr>
                      <td
                        colSpan={tableColSpan}
                        className="px-2.5 pt-4 pb-1 text-[11px] font-bold uppercase tracking-[0.05em] text-[#4a5b6d]"
                      >
                        Shopper filters on {meta.domain} today
                      </td>
                    </tr>
                    {schema.filter_attrs.map((spec) => {
                      const row = sm.per_attribute[spec.name];
                      const tPct = row?.today_pct ?? 0;
                      const aPct = row?.after_pct ?? 0;
                      const isSel = selectedSpec?.name === spec.name;
                      return (
                        <tr
                          key={spec.name}
                          onClick={() => setSelectedAttrName(spec.name)}
                          className={`cursor-pointer border-b border-[#e5e5e5] transition-colors ${
                            isSel ? 'bg-[#fff7f2]' : 'hover:bg-[#f8f8f8]'
                          }`}
                        >
                          <td
                            className={`px-2.5 py-2.5 ${
                              isSel
                                ? 'font-bold text-black shadow-[inset_3px_0_0_#ff7a00]'
                                : 'font-medium text-[#212121]'
                            }`}
                          >
                            {spec.label || spec.name}
                          </td>
                          {hasCompetitors && (
                            <td className="px-2.5 py-2.5 text-[#6b7280]">&mdash;</td>
                          )}
                          <td className="px-2.5 py-2.5">
                            <div className="flex items-center gap-2">
                              <div className="h-[14px] flex-1 overflow-hidden rounded-[2px] bg-[#f2f3f5]">
                                <div
                                  style={{ width: `${tPct}%` }}
                                  className="h-full bg-[#64748b] transition-all duration-300"
                                />
                              </div>
                              <span className="w-[38px] text-right text-[12.5px] font-semibold tabular-nums text-[#475569]">
                                {tPct}%
                              </span>
                            </div>
                          </td>
                          <td className="px-2.5 py-2.5">
                            <div className="flex items-center gap-2">
                              <div className="h-[14px] flex-1 overflow-hidden rounded-[2px] bg-[#f2f3f5]">
                                <div
                                  style={{ width: `${aPct}%` }}
                                  className="h-full bg-[#ff7a00] transition-all duration-300"
                                />
                              </div>
                              <span className="w-[38px] text-right text-[12.5px] font-semibold tabular-nums text-[#d36500]">
                                {aPct}%
                              </span>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </>
                )}
              </tbody>
            </table>
          </div>
          {hasCompetitors && competitor_benchmark && (
            <div className="mt-3 border-t border-[#f0f0f0] pt-2.5">
              <p className="text-[12px] text-[#4a5b6d]">
                Competitors: {competitor_benchmark.competitor_count} {competitor_benchmark.market} retailers selling{' '}
                {competitor_benchmark.category_label}, filters checked on {competitor_benchmark.checked_date}.
              </p>
              <div className="mt-1.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11.5px] text-[#4a5b6d]">
                <span className="inline-flex items-center gap-1.5">
                  <span className="inline-block h-[9px] w-[9px] rounded-full bg-[#ff7a00]" />
                  <span>Filter available on competitor website</span>
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <span className="inline-block h-[9px] w-[9px] rounded-full bg-[#e5e7eb]" />
                  <span>Not in competitor filters</span>
                </span>
                {competitor_benchmark.checked_count < competitor_benchmark.competitor_count && (
                  <span className="inline-flex items-center gap-1.5">
                    <span className="inline-block h-[9px] w-[9px] rounded-full border border-dashed border-[#cbd5e1] bg-transparent" />
                    <span>Not checked</span>
                  </span>
                )}
              </div>
            </div>
          )}
        </div>

        {/* Right Stack: Selected Attribute Tile Breakdown + Key Findings */}
        <div className="space-y-4 lg:col-span-5">
          {selectedSpec && (
            <div className="rounded-[6px] border border-[#e5e5e5] bg-white p-5">
              <h3 className="text-[15px] font-bold text-black">
                {selectedSpec.label || selectedSpec.name}
              </h3>

              <div className="mt-3 mb-1.5 text-[11px] font-bold uppercase tracking-[0.05em] text-[#4a5b6d]">
                Today
              </div>
              {renderTileGrid(todayTiles)}

              <div className="mt-4 mb-1.5 text-[11px] font-bold uppercase tracking-[0.05em] text-[#4a5b6d]">
                After enrichment
              </div>
              {renderTileGrid(afterTiles)}
            </div>
          )}

          <div className="rounded-[6px] border border-[#e5e5e5] bg-white p-5">
            <h3 className="text-[15px] font-bold text-black">Key findings</h3>
            <ul className="mt-2.5 list-disc space-y-2 pl-4 text-[13px] leading-[1.5] text-[#212121]">
              {key_findings.map((finding, idx) => (
                <li key={idx}>{finding}</li>
              ))}
            </ul>
          </div>
        </div>
      </div>
    </div>
  );
};
