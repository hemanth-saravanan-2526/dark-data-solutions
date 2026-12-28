import React, { useMemo, useState } from 'react';
import { safeHttpUrl } from '../../utils/safeUrl';
import type { AttributeSpec, AuditedProduct, DashboardDataset } from '../../types';
import {
  buildQuerySearchUrl,
  cleanProductSizes,
  computeProductQueryDiagnostic,
  findBeforeHighlights,
  formatSegmentLabel,
  getAfterChipInfo,
  getTodayChipInfo,
  isApplicable,
  isEnriched,
  isInFilter,
  isPendingApproval,
  isShortHeadSegment,
  parseKvRows,
} from './dashboardHelpers';

interface ProductDetailTabProps {
  dataset: DashboardDataset;
  selectedProductN: number;
  onSelectProduct: (productN: number) => void;
  onOpenQuery: (queryId: string) => void;
}

type DetailViewMode = 'page' | 'table';

function formatMoney(symbol: string, value: number): string {
  const sym = (symbol || '$').trim();
  return `${sym}${value.toFixed(2)}`;
}

function getAfterChangeTag(
  todaySt: string | undefined,
  afterStatus: string | undefined,
  isPending: boolean
): { label: string; cls: string } {
  if (isPending) {
    return {
      label: 'Needs review',
      cls: 'border border-amber-300 bg-amber-50 text-amber-900',
    };
  }
  const st = (afterStatus || '').toLowerCase();
  if (st === 'clarified' || todaySt === 'filter') {
    return {
      label: 'Clarified',
      cls: 'border border-[#d36500]/30 bg-[#fff7f2] text-[#d36500]',
    };
  }
  if (st === 'fixed') {
    return {
      label: 'Fixed',
      cls: 'border border-[#d36500]/30 bg-[#fff7f2] text-[#d36500]',
    };
  }
  return {
    label: 'Added',
    cls: 'bg-[#ff7a00] text-white',
  };
}

export const ProductDetailTab: React.FC<ProductDetailTabProps> = ({
  dataset,
  selectedProductN,
  onSelectProduct,
  onOpenQuery,
}) => {
  const { meta, schema, products, queries, summary_metrics: sm } = dataset;
  const [viewMode, setViewMode] = useState<DetailViewMode>('page');
  const [imgFailed, setImgFailed] = useState<Record<number, boolean>>({});

  const allAttrs: AttributeSpec[] = useMemo(
    () => [...schema.decision_attrs, ...schema.filter_attrs],
    [schema]
  );

  const activeIndex = useMemo(() => {
    const idx = products.findIndex((p) => p.n === selectedProductN);
    return idx >= 0 ? idx : 0;
  }, [products, selectedProductN]);

  const product: AuditedProduct | undefined = products[activeIndex];
  if (!product) {
    return (
      <div className="rounded-[6px] border border-[#e5e5e5] bg-white p-8 text-center text-[#4a5b6d]">
        No sampled products found for this run.
      </div>
    );
  }

  const prevProduct = products[(activeIndex + products.length - 1) % products.length];
  const nextProduct = products[(activeIndex + 1) % products.length];

  const groupedProducts = useMemo(() => {
    const groups = new Map<string, AuditedProduct[]>();
    for (const p of products) {
      const key = formatSegmentLabel(p.seg);
      const list = groups.get(key) || [];
      list.push(p);
      groups.set(key, list);
    }
    return Array.from(groups.entries());
  }, [products]);

  const applicableAttrs = allAttrs.filter((a) => isApplicable(product, a.name));
  const todayCount = applicableAttrs.filter((a) => isInFilter(product, a.name)).length;
  const afterCount = applicableAttrs.filter((a) => isEnriched(product, a.name)).length;
  const pendingCount = applicableAttrs.filter((a) =>
    isPendingApproval(product, a.name)
  ).length;

  const relevantQueries = useMemo(
    () => queries.filter((q) => q.rel.includes(product.n)),
    [queries, product.n]
  );

  const nonRelRankedQueries = useMemo(
    () =>
      queries.filter((q) => {
        if (q.rel.includes(product.n)) return false;
        const pos = q.pos[String(product.n)];
        return pos !== null && pos !== undefined && pos <= 20;
      }),
    [queries, product.n]
  );

  const searchesFoundToday = relevantQueries.filter((q) => {
    const pos = q.pos[String(product.n)];
    return pos !== null && pos !== undefined && pos <= 20;
  }).length;
  const searchesFoundAfter = relevantQueries.filter((q) =>
    q.after_found.includes(product.n)
  ).length;

  const kvRows = useMemo(() => parseKvRows(product), [product]);
  const cleanSizes = useMemo(() => cleanProductSizes(product.sizes || []), [product]);
  const { highlightedKeys, missingAttrs } = useMemo(
    () => findBeforeHighlights(product, schema.decision_attrs, kvRows),
    [product, schema.decision_attrs, kvRows]
  );

  // Filterable facts already live today (typically none for decision attrs)
  const todayFilterFacts = useMemo(
    () =>
      schema.decision_attrs
        .filter((a) => isApplicable(product, a.name) && isInFilter(product, a.name))
        .map((a) => `${a.label || a.name}: ${product.after[a.name]?.v || product.today[a.name]?.ev}`),
    [product, schema.decision_attrs]
  );

  // Enriched key-fact pills shown above the fold in AFTER pane
  const afterKeyFactPills = useMemo(
    () =>
      schema.decision_attrs
        .filter((a) => isEnriched(product, a.name))
        .map((a) => `${a.label || a.name}: ${product.after[a.name]?.v}`),
    [product, schema.decision_attrs]
  );

  // Filter panel preview across all sampled products for schema.decision_attrs
  const filterPanelGroups = useMemo(() => {
    return schema.decision_attrs.map((spec) => {
      const valCounts = new Map<string, number>();
      let nbaTotal = 0;

      for (const item of products) {
        if (!isApplicable(item, spec.name)) continue;
        const st = item.after[spec.name];
        if (!st || st.nba || !st.v) {
          nbaTotal += 1;
          continue;
        }
        if (spec.multi_value && st.v.includes(',')) {
          for (const part of st.v.split(',')) {
            const c = part.trim();
            if (c) valCounts.set(c, (valCounts.get(c) || 0) + 1);
          }
        } else {
          valCounts.set(st.v.trim(), (valCounts.get(st.v.trim()) || 0) + 1);
        }
      }

      let options: Array<[string, number]>;
      if (spec.allowed_values && spec.allowed_values.length > 0) {
        const orderIdx = new Map<string, number>();
        spec.allowed_values.forEach((v, i) => orderIdx.set(v.toLowerCase(), i));
        options = Array.from(valCounts.entries()).sort((a, b) => {
          const ia = orderIdx.get(a[0].toLowerCase()) ?? 999;
          const ib = orderIdx.get(b[0].toLowerCase()) ?? 999;
          if (ia !== ib) return ia - ib;
          return b[1] - a[1];
        });
      } else {
        options = Array.from(valCounts.entries()).sort((a, b) => b[1] - a[1]);
      }

      const activeRaw = product.after[spec.name]?.nba ? '' : product.after[spec.name]?.v || '';
      const activeTokens = new Set(
        activeRaw
          .split(',')
          .map((x) => x.trim().toLowerCase())
          .filter(Boolean)
      );

      const inFilterToday = (sm.per_attribute[spec.name]?.in_filter_today || 0) > 0;

      return {
        spec,
        tag: inFilterToday ? 'CLARIFIED' : 'NEW',
        options: options.slice(0, 6),
        nbaTotal,
        currentPending: Boolean(product.after[spec.name]?.nba),
        activeTokens,
      };
    });
  }, [schema.decision_attrs, products, product, sm.per_attribute]);

  const leftFilterGroups = filterPanelGroups.slice(
    0,
    Math.ceil(filterPanelGroups.length / 2)
  );
  const rightFilterGroups = filterPanelGroups.slice(
    Math.ceil(filterPanelGroups.length / 2)
  );

  // Search preview query & matching peers
  const searchPreview = useMemo(() => {
    const chosenQ =
      relevantQueries.find((q) => !product.after[q.attr]?.nba && product.after[q.attr]?.v) ||
      relevantQueries[0];
    if (!chosenQ) return null;

    const preferredAttr =
      schema.decision_attrs.find((a) => a.name === chosenQ.attr && isEnriched(product, a.name))
        ?.name ||
      schema.decision_attrs.find((a) => isEnriched(product, a.name))?.name ||
      chosenQ.attr;

    const filterVal = product.after[preferredAttr]?.v || '';
    const peers = products
      .filter((other) => {
        if (other.n === product.n) return false;
        if (!filterVal) return chosenQ.rel.includes(other.n);
        const oVal = other.after[preferredAttr];
        return Boolean(
          oVal &&
            !oVal.nba &&
            oVal.v &&
            oVal.v.toLowerCase() === filterVal.toLowerCase()
        );
      })
      .slice(0, 3);

    const posVal = chosenQ.pos[String(product.n)];
    const foundToday = posVal !== null && posVal !== undefined && posVal <= 20;

    return {
      query: chosenQ,
      searchUrl: buildQuerySearchUrl(schema.search_url_template, chosenQ.q),
      filterAttr: preferredAttr,
      filterVal,
      foundToday,
      posVal,
      tiles: [product, ...peers],
    };
  }, [relevantQueries, product, products, schema]);

  const allPageIssues = useMemo(() => {
    const out = [...(product.issues || [])];
    for (const q of nonRelRankedQueries) {
      out.push(
        `Search ranks this product #${q.pos[String(product.n)]} for "${q.q}", which it does not fit`
      );
    }
    return out;
  }, [product.issues, nonRelRankedQueries]);

  const renderPdpHead = (isAfter: boolean) => (
    <div className="grid grid-cols-1 gap-3.5 p-4 sm:grid-cols-[150px_1fr]">
      <div className="overflow-hidden rounded-[4px] border border-[#e5e5e5] bg-[#f2f3f5]">
        {product.img && !imgFailed[product.n] ? (
          <img
            src={product.img}
            alt={product.name}
            loading="lazy"
            onError={() =>
              setImgFailed((prev) => ({ ...prev, [product.n]: true }))
            }
            className="block h-[200px] w-full object-cover"
          />
        ) : (
          <div className="flex h-[200px] w-full items-center justify-center bg-gradient-to-br from-[#f2f3f5] to-[#e5e7eb] text-[11px] font-semibold text-[#4a5b6d]">
            No image preview
          </div>
        )}
      </div>

      <div className="min-w-0">
        <div className="text-[13px] font-bold text-black">{product.brand || 'Brand'}</div>
        <div className="mt-0.5 text-[15px] font-medium leading-snug text-[#212121]">
          {product.name}
        </div>
        {product.price !== null && product.price !== undefined && (
          <div className="mt-1.5 text-[17px] font-bold text-black">
            {formatMoney(meta.currency_symbol, product.price)}
          </div>
        )}
        {product.col && (
          <div className="mt-1 text-[12px] text-[#4a5b6d]">Colour: {product.col}</div>
        )}
        {cleanSizes.length > 0 && (
          <div className="my-2 flex flex-wrap gap-1">
            {cleanSizes.map((sz) => (
              <span
                key={sz}
                className="border border-[#cbd5e1] bg-white px-2 py-0.5 text-[11px] text-[#212121]"
              >
                {sz}
              </span>
            ))}
          </div>
        )}

        {isAfter ? (
          <>
            {afterKeyFactPills.length > 0 && (
              <div className="mt-2 flex flex-wrap gap-1.5">
                {afterKeyFactPills.map((chip) => (
                  <span
                    key={chip}
                    className="inline-block rounded-full border border-[#d36500]/30 bg-[#fff7f2] px-2.5 py-0.5 text-[11px] font-medium text-[#d36500]"
                  >
                    {chip}
                  </span>
                ))}
              </div>
            )}
            <div className="mt-1.5 text-[12px] text-[#4a5b6d]">
              Key facts shown above the fold
            </div>
          </>
        ) : (
          <>
            {todayFilterFacts.length > 0 && (
              <div className="mt-2 flex flex-wrap gap-1.5">
                {todayFilterFacts.map((chip) => (
                  <span
                    key={chip}
                    className="inline-block rounded-full border border-[#cbd5e1] bg-[#f8f8f8] px-2.5 py-0.5 text-[11px] font-medium text-[#212121]"
                  >
                    {chip}
                  </span>
                ))}
              </div>
            )}
            <div className="mt-2 text-[12px] text-[#4a5b6d]">
              {todayFilterFacts.length > 0
                ? 'Existing storefront filter facts shown'
                : 'No key facts shown'}
            </div>
          </>
        )}
      </div>
    </div>
  );

  return (
    <div className="space-y-4">
      {/* Top Picker Bar */}
      <div className="flex flex-wrap items-center gap-2.5">
        <button
          type="button"
          onClick={() => onSelectProduct(prevProduct.n)}
          className="rounded-[4px] border border-[#e5e5e5] bg-white px-3 py-2 text-[13px] font-medium text-black hover:border-[#ff7a00] hover:text-[#d36500]"
        >
          &#9664; Previous
        </button>

        <select
          aria-label="Choose a product"
          value={product.n}
          onChange={(e) => onSelectProduct(Number(e.target.value))}
          className="min-w-[240px] flex-1 rounded-[4px] border border-[#e5e5e5] bg-white px-3 py-2 text-[13px] text-black focus:border-[#ff7a00] focus:outline-none"
        >
          {groupedProducts.map(([segLabel, items]) => (
            <optgroup key={segLabel} label={segLabel}>
              {items.map((p) => (
                <option key={p.n} value={p.n}>
                  {p.name} · {formatSegmentLabel(p.seg)}
                </option>
              ))}
            </optgroup>
          ))}
        </select>

        <button
          type="button"
          onClick={() => onSelectProduct(nextProduct.n)}
          className="rounded-[4px] border border-[#e5e5e5] bg-white px-3 py-2 text-[13px] font-medium text-black hover:border-[#ff7a00] hover:text-[#d36500]"
        >
          Next &#9654;
        </button>
      </div>

      {/* Product Fact Header Card */}
      <div className="rounded-[6px] border border-[#e5e5e5] bg-white px-5 py-4">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="min-w-0">
            <div className="mb-1.5 text-[16px] font-bold text-black">{product.name}</div>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[13px] text-[#4b5563]">
              <span>
                <b className="text-black">{product.brand || 'Unbranded'}</b>
              </span>
              <span
                className={`inline-block rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                  isShortHeadSegment(product.seg)
                    ? 'border border-[#d36500]/30 bg-[#fff7f2] text-[#d36500]'
                    : 'bg-[#f2f3f5] text-[#4a5b6d]'
                }`}
              >
                {formatSegmentLabel(product.seg)} &middot; #{product.rank || product.n}
              </span>
              {product.price !== null && product.price !== undefined && (
                <span>
                  Price{' '}
                  <b className="text-black">
                    {formatMoney(meta.currency_symbol, product.price)}
                  </b>
                </span>
              )}
              <span>
                {meta.retailer_name} type: &ldquo;{product.subtype}&rdquo;
              </span>
              <span>Captured {meta.captured_date}</span>
            </div>
          </div>

          <a
            href={safeHttpUrl(product.url)}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-block shrink-0 whitespace-nowrap rounded-[4px] bg-[#ff7a00] px-4 py-2 text-[13px] font-semibold text-white transition-colors hover:bg-[#e56d00]"
          >
            View on {meta.domain} &#8599;
          </a>
        </div>
      </div>

      {/* Sub-View Switcher: Product page: before / after | Attribute table */}
      <div className="flex items-center gap-3">
        <div
          className="inline-flex rounded-[6px] border border-[#e5e5e5] bg-[#f2f3f5] p-0.5"
          role="tablist"
          aria-label="Product detail view mode"
        >
          <button
            type="button"
            role="tab"
            aria-selected={viewMode === 'page'}
            onClick={() => setViewMode('page')}
            className={`rounded-[5px] px-3.5 py-1.5 text-[13px] transition-all ${
              viewMode === 'page'
                ? 'bg-white font-semibold text-black shadow-[0_1px_2px_rgba(0,0,0,0.08)] ring-1 ring-[#d36500]/30'
                : 'text-[#4a5b6d] hover:text-black'
            }`}
          >
            Product page: before / after
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={viewMode === 'table'}
            onClick={() => setViewMode('table')}
            className={`rounded-[5px] px-3.5 py-1.5 text-[13px] transition-all ${
              viewMode === 'table'
                ? 'bg-white font-semibold text-black shadow-[0_1px_2px_rgba(0,0,0,0.08)] ring-1 ring-[#d36500]/30'
                : 'text-[#4a5b6d] hover:text-black'
            }`}
          >
            Attribute table
          </button>
        </div>
      </div>

      {viewMode === 'page' ? (
        <div className="space-y-4">
          {/* Row 1: Side-by-side BEFORE and AFTER Product Pages */}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            {/* BEFORE Pane */}
            <div className="rounded-[6px] border border-[#e5e5e5] bg-white">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#e5e5e5] px-4 py-2.5 text-[12px]">
                <b className="text-[13px] text-black">
                  BEFORE &middot; as published today
                </b>
                <span className="text-[#4a5b6d]">
                  Captured from {meta.domain}, {meta.captured_date} &middot;{' '}
                  <a
                    href={safeHttpUrl(product.url)}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="font-semibold text-[#d36500] hover:underline"
                  >
                    Open live page &#8599;
                  </a>
                </span>
              </div>

              {renderPdpHead(false)}

              <div className="px-4 pb-4">
                <h4 className="border-t border-[#e5e5e5] pt-3 pb-2 text-[13px] font-bold text-black">
                  Details
                </h4>

                <div className="text-[12.5px]">
                  {kvRows.map(([k, v]) => {
                    const flag = highlightedKeys[k];
                    return (
                      <div
                        key={k}
                        className={`grid grid-cols-[minmax(110px,38%)_1fr_auto] items-start gap-2 border-b border-[#f1f5f9] px-2 py-1.5 ${
                          flag
                            ? 'bg-amber-50/90 shadow-[inset_3px_0_0_#f59e0b,inset_0_1px_0_#f59e0b,inset_0_-1px_0_#f59e0b]'
                            : ''
                        }`}
                      >
                        <div className={flag ? 'font-medium text-black' : 'text-[#4a5b6d]'}>
                          {k}
                        </div>
                        <div className="text-[#212121] break-words">{v}</div>
                        <div>
                          {flag && (
                            <span className="inline-block whitespace-nowrap rounded-full border border-amber-300 bg-white px-2 py-0.5 text-[10px] font-semibold text-amber-900">
                              {flag}
                            </span>
                          )}
                        </div>
                      </div>
                    );
                  })}

                  {missingAttrs.map((spec) => (
                    <div
                      key={spec.name}
                      className="grid grid-cols-[minmax(110px,38%)_1fr_auto] items-start gap-2 border-b border-[#f1f5f9] bg-amber-50/90 px-2 py-1.5 shadow-[inset_3px_0_0_#f59e0b,inset_0_1px_0_#f59e0b,inset_0_-1px_0_#f59e0b]"
                    >
                      <div className="font-medium text-black">
                        {spec.label || spec.name}
                      </div>
                      <div className="italic text-[#6b7280]">Not stated</div>
                      <div>
                        <span className="inline-block whitespace-nowrap rounded-full border border-amber-300 bg-white px-2 py-0.5 text-[10px] font-semibold text-amber-900">
                          Missing
                        </span>
                      </div>
                    </div>
                  ))}
                </div>

                <p className="mt-2.5 text-[12px] text-[#4a5b6d]">
                  Highlighted rows = where a shopper&apos;s question goes unanswered or cannot be
                  filtered.
                </p>
              </div>
            </div>

            {/* AFTER Pane */}
            <div className="rounded-[6px] border border-[#e5e5e5] bg-white">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#e5e5e5] px-4 py-2.5 text-[12px]">
                <b className="text-[13px] text-[#d36500]">
                  AFTER &middot; with enriched data
                </b>
                <span className="text-[#4a5b6d]">
                  Enriched with Mobius Dark Data
                </span>
              </div>

              {renderPdpHead(true)}

              <div className="px-4 pb-4">
                <h4 className="border-t border-[#e5e5e5] pt-3 pb-2 text-[13px] font-bold text-black">
                  Details
                </h4>

                <div className="text-[12.5px]">
                  {schema.decision_attrs
                    .filter((a) => isApplicable(product, a.name))
                    .map((spec) => {
                      const aState = product.after[spec.name];
                      const tState = product.today[spec.name];
                      const pending = Boolean(aState?.nba);
                      const tag = getAfterChangeTag(
                        tState?.st,
                        aState?.status,
                        pending
                      );

                      return (
                        <div
                          key={spec.name}
                          className="grid grid-cols-[minmax(110px,38%)_1fr_auto] items-start gap-2 border-b border-[#e5e5e5]/70 bg-[#fff7f2] px-2 py-1.5 shadow-[inset_3px_0_0_#ff7a00]"
                        >
                          <div className="font-semibold text-[#d36500]">
                            {spec.label || spec.name}
                          </div>
                          <div className="font-semibold text-black">
                            {pending ? (
                              <span className="font-normal italic text-[#4a5b6d]">
                                Needs review
                              </span>
                            ) : (
                              aState?.v || '—'
                            )}
                          </div>
                          <div>
                            <span
                              className={`inline-block whitespace-nowrap rounded-full px-2 py-0.5 text-[10px] font-semibold ${tag.cls}`}
                            >
                              {tag.label}
                            </span>
                          </div>
                        </div>
                      );
                    })}

                  {kvRows.map(([k, v]) => (
                    <div
                      key={k}
                      className="grid grid-cols-[minmax(110px,38%)_1fr_auto] items-start gap-2 border-b border-[#f1f5f9] px-2 py-1.5"
                    >
                      <div className="text-[#4a5b6d]">{k}</div>
                      <div className="text-[#212121] break-words">{v}</div>
                      <div />
                    </div>
                  ))}
                </div>
              </div>
            </div>
          </div>

          {/* Row 2: Filter Panel Preview + Live Search Preview */}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            {/* Bottom-Left: Filter Panel Preview */}
            <div className="rounded-[6px] border border-[#e5e5e5] bg-white p-5">
              <h3 className="text-[15px] font-bold text-black">
                Where the new data shows up &middot; filter panel
              </h3>
              <p className="mt-0.5 mb-3 text-[12px] text-[#4a5b6d]">
                {meta.category_name} listing &middot; enriched filters
              </p>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                {[leftFilterGroups, rightFilterGroups].map((colGroups, colIdx) => (
                  <div
                    key={colIdx}
                    className="rounded-[4px] border border-[#e5e5e5] px-3 py-2.5 text-[12.5px]"
                  >
                    {colGroups.map((grp, gIdx) => (
                      <div key={grp.spec.name} className={gIdx > 0 ? 'mt-3' : ''}>
                        <h5 className="mb-1 text-[12px] font-bold text-black">
                          {grp.spec.label || grp.spec.name}{' '}
                          <span className="ml-1 text-[10px] font-bold text-[#ff7a00]">
                            {grp.tag}
                          </span>
                        </h5>
                        {grp.options.map(([opt, count]) => {
                          const checked = grp.activeTokens.has(opt.toLowerCase());
                          return (
                            <div
                              key={opt}
                              className="flex items-center gap-2 py-0.5 text-[12.5px]"
                            >
                              <span
                                className={`inline-block h-3 w-3 shrink-0 border ${
                                  checked
                                    ? 'border-[#ff7a00] bg-[#ff7a00]'
                                    : 'border-[#94a3b8] bg-white'
                                }`}
                              />
                              <span className={checked ? 'font-bold text-black' : 'text-[#212121]'}>
                                {opt} ({count})
                              </span>
                            </div>
                          );
                        })}
                        {grp.nbaTotal > 0 && (
                          <div className="mt-0.5 text-[11.5px] text-[#4a5b6d]">
                            {grp.nbaTotal} need review
                            {grp.currentPending ? ' (incl. this product)' : ''}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                ))}
              </div>
            </div>

            {/* Bottom-Right: Search Results Preview */}
            <div className="rounded-[6px] border border-[#e5e5e5] bg-white p-5">
              <h3 className="text-[15px] font-bold text-black">
                Where the new data shows up &middot; search
              </h3>

              {searchPreview ? (
                <>
                  <p className="mt-0.5 mb-2 text-[12px] text-[#4a5b6d]">
                    &ldquo;{searchPreview.query.q}&rdquo; on {meta.domain}
                    {searchPreview.searchUrl && (
                      <>
                        {' '}
                        &middot;{' '}
                        <a
                          href={safeHttpUrl(searchPreview.searchUrl)}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="font-semibold text-[#d36500] hover:underline"
                        >
                          View live results &#8599;
                        </a>
                      </>
                    )}
                  </p>

                  <div className="mb-2.5 text-[12px] text-[#212121]">
                    <b>Today:</b>{' '}
                    {searchPreview.foundToday
                      ? `found at #${searchPreview.posVal}`
                      : 'not in top results'}{' '}
                    &middot;{' '}
                    <b className="text-[#d36500]">After enrichment:</b> included when the
                    shopper adds {searchPreview.filterAttr}
                    {searchPreview.filterVal ? `: ${searchPreview.filterVal}` : ''}
                  </div>

                  <div className="mb-3 flex flex-wrap gap-1.5">
                    <span className="inline-block rounded-full border border-[#d36500]/30 bg-[#fff7f2] px-2.5 py-0.5 text-[11px] font-medium text-[#d36500]">
                      {searchPreview.query.q}
                    </span>
                    {searchPreview.filterVal && (
                      <span className="inline-block rounded-full border border-[#d36500]/30 bg-[#fff7f2] px-2.5 py-0.5 text-[11px] font-medium text-[#d36500]">
                        {searchPreview.filterAttr}: {searchPreview.filterVal} &#10005;
                      </span>
                    )}
                  </div>

                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                    {searchPreview.tiles.map((tileProd, idx) => (
                      <button
                        key={tileProd.n}
                        type="button"
                        onClick={() => onSelectProduct(tileProd.n)}
                        className={`rounded-[4px] bg-white p-1.5 text-left text-[11px] transition-all hover:border-[#ff7a00] ${
                          idx === 0
                            ? 'border-2 border-[#ff7a00]'
                            : 'border border-[#e5e5e5]'
                        }`}
                      >
                        <div className="mb-1.5 h-[92px] w-full overflow-hidden bg-[#f2f3f5]">
                          {tileProd.img && !imgFailed[tileProd.n] ? (
                            <img
                              src={tileProd.img}
                              alt={tileProd.name}
                              loading="lazy"
                              onError={() =>
                                setImgFailed((prev) => ({ ...prev, [tileProd.n]: true }))
                              }
                              className="h-full w-full object-cover"
                            />
                          ) : (
                            <div className="flex h-full w-full items-center justify-center text-[10px] text-[#4a5b6d]">
                              No image
                            </div>
                          )}
                        </div>
                        <div className="truncate font-bold text-black">
                          {tileProd.brand || 'Brand'}
                        </div>
                        <div className="line-clamp-2 text-[#212121]">{tileProd.name}</div>
                        {tileProd.price !== null && tileProd.price !== undefined && (
                          <div className="mt-0.5 font-semibold text-[#4a5b6d]">
                            {formatMoney(meta.currency_symbol, tileProd.price)}
                          </div>
                        )}
                      </button>
                    ))}
                  </div>
                </>
              ) : (
                <p className="mt-1.5 text-[12.5px] text-[#4a5b6d]">
                  None of the {queries.length} benchmark queries targets this product&apos;s
                  enriched values.
                </p>
              )}
            </div>
          </div>
        </div>
      ) : (
        /* Attribute Table Sub-View */
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-[230px_1fr]">
          {/* Left Sidebar */}
          <div className="space-y-3">
            <div className="overflow-hidden rounded-[4px] border border-[#e5e5e5] bg-white">
              {product.img && !imgFailed[product.n] ? (
                <img
                  src={product.img}
                  alt={product.name}
                  loading="lazy"
                  onError={() =>
                    setImgFailed((prev) => ({ ...prev, [product.n]: true }))
                  }
                  className="block aspect-[4/5] w-full bg-[#f2f3f5] object-cover"
                />
              ) : (
                <div className="flex aspect-[4/5] w-full items-center justify-center bg-gradient-to-br from-[#f2f3f5] to-[#e5e7eb] text-[12px] font-semibold text-[#4a5b6d]">
                  No image preview
                </div>
              )}
            </div>

            <div className="rounded-[6px] border border-[#e5e5e5] bg-white p-4">
              <div className="text-[11px] font-semibold uppercase tracking-[0.05em] text-[#4a5b6d]">
                Attributes in filters
              </div>
              <div className="mt-1 flex items-baseline gap-2 text-[13px]">
                <span className="text-[20px] font-bold text-[#6b7280]">{todayCount}</span>
                <span>&rarr;</span>
                <span className="text-[20px] font-bold text-[#ff7a00]">{afterCount}</span>
                <span className="text-[#4a5b6d]">
                  of {applicableAttrs.length}
                  {pendingCount > 0 ? ` · ${pendingCount} need review` : ''}
                </span>
              </div>

              {relevantQueries.length > 0 && (
                <>
                  <div className="mt-3.5 text-[11px] font-semibold uppercase tracking-[0.05em] text-[#4a5b6d]">
                    Searches found
                  </div>
                  <div className="mt-1 flex items-baseline gap-2 text-[13px]">
                    <span className="text-[20px] font-bold text-[#6b7280]">
                      {searchesFoundToday}
                    </span>
                    <span>&rarr;</span>
                    <span className="text-[20px] font-bold text-[#ff7a00]">
                      {searchesFoundAfter}
                    </span>
                    <span className="text-[#4a5b6d]">of {relevantQueries.length}</span>
                  </div>
                </>
              )}
            </div>
          </div>

          {/* Right Stack */}
          <div className="space-y-4">
            {/* Card 1: Attributes Table */}
            <div className="rounded-[6px] border border-[#e5e5e5] bg-white p-5">
              <h3 className="mb-3 text-[15px] font-bold text-black">Attributes</h3>
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-[13px]">
                  <thead>
                    <tr className="border-b border-[#e5e5e5] text-[11px] font-semibold uppercase tracking-[0.05em] text-[#4a5b6d]">
                      <th className="w-[155px] px-2.5 py-2 text-left">Attribute</th>
                      <th className="px-2.5 py-2 text-left">Today</th>
                      <th className="px-2.5 py-2 text-left">After enrichment</th>
                      <th className="w-[230px] px-2.5 py-2 text-left">
                        Source &middot; confidence
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {allAttrs.map((spec) => {
                      const tState = product.today[spec.name];
                      const aState = product.after[spec.name];
                      const tChip = getTodayChipInfo(tState?.st);
                      const aChip = getAfterChipInfo(aState);

                      return (
                        <tr key={spec.name} className="border-b border-[#e5e5e5]">
                          <td className="px-2.5 py-2.5 font-bold text-black">
                            {spec.label || spec.name}
                          </td>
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
                            {aChip.kind === 'nap' ? (
                              <span className="inline-block rounded-full bg-[#f2f3f5] px-2.5 py-0.5 text-[11px] font-semibold text-[#6b7280]">
                                Not applicable
                              </span>
                            ) : aChip.kind === 'pending' ? (
                              <span className="inline-block rounded-full border border-dashed border-[#94a3b8] bg-white px-2.5 py-0.5 text-[11px] font-semibold text-[#475569]">
                                Needs review
                              </span>
                            ) : (
                              <div className="flex flex-wrap items-center gap-1.5">
                                <b className="text-black">{aChip.label}</b>
                                {aChip.inReview && (
                                  <span className="inline-block rounded-full border border-dashed border-[#94a3b8] bg-white px-2 py-0.5 text-[10.5px] font-semibold text-[#475569]">
                                    In review
                                  </span>
                                )}
                              </div>
                            )}
                          </td>
                          <td className="px-2.5 py-2.5 text-[12.5px] text-[#4b5563]">
                            <div>{aState?.src || '—'}</div>
                            {aState?.conf !== null && aState?.conf !== undefined && (
                              <div
                                className="mt-1.5 inline-block h-[6px] w-[54px] overflow-hidden rounded-[3px] bg-[#e5e7eb]"
                                title={`Confidence ${aState.conf.toFixed(2)}`}
                              >
                                <div
                                  style={{ width: `${Math.round(aState.conf * 100)}%` }}
                                  className="h-full rounded-[3px] bg-[#ff7a00]"
                                />
                              </div>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>

            {/* Card 2: Data issues on this page */}
            <div className="rounded-[6px] border border-[#e5e5e5] bg-white p-5">
              <h3 className="text-[15px] font-bold text-black">
                Data issues on this page
              </h3>
              {allPageIssues.length > 0 ? (
                <ul className="mt-2.5 list-disc space-y-1.5 pl-4 text-[13px] text-[#212121]">
                  {allPageIssues.map((iss, i) => (
                    <li key={i}>{iss}</li>
                  ))}
                </ul>
              ) : (
                <p className="mt-1 text-[12.5px] text-[#4a5b6d]">
                  No contradictions found on this page.
                </p>
              )}
            </div>

            {/* Card 3: Searches this product should appear in */}
            <div className="rounded-[6px] border border-[#e5e5e5] bg-white p-5">
              <h3 className="text-[15px] font-bold text-black">
                Searches this product should appear in
              </h3>
              <p className="mt-0.5 mb-3 text-[12.5px] text-[#4a5b6d]">
                {relevantQueries.length > 0
                  ? 'Select a query to open it on the Search discovery page'
                  : `This product does not match any of the ${queries.length} benchmark queries`}
              </p>

              {relevantQueries.length > 0 && (
                <div className="overflow-x-auto">
                  <table className="w-full border-collapse text-[13px]">
                    <thead>
                      <tr className="border-b border-[#e5e5e5] text-[11px] font-semibold uppercase tracking-[0.05em] text-[#4a5b6d]">
                        <th className="px-2.5 py-2 text-left">Shopper query</th>
                        <th className="px-2.5 py-2 text-left">Mode</th>
                        <th className="px-2.5 py-2 text-left">Today</th>
                        <th className="px-2.5 py-2 text-left">After enrichment</th>
                        <th className="px-2.5 py-2 text-left">Word that was missing</th>
                      </tr>
                    </thead>
                    <tbody>
                      {relevantQueries.map((q) => {
                        const posVal = q.pos[String(product.n)];
                        const foundToday =
                          posVal !== null && posVal !== undefined && posVal <= 20;
                        const foundAfter = q.after_found.includes(product.n);
                        const diag = foundToday
                          ? '—'
                          : computeProductQueryDiagnostic(product, q);

                        return (
                          <tr key={q.id} className="border-b border-[#e5e5e5] hover:bg-[#f8f8f8]">
                            <td className="px-2.5 py-2.5">
                              <button
                                type="button"
                                onClick={() => onOpenQuery(q.id)}
                                className="text-left font-medium text-[#d36500] hover:underline"
                              >
                                {q.q} &rsaquo;
                              </button>
                            </td>
                            <td className="px-2.5 py-2.5">
                              <span
                                className={`inline-block rounded-full px-2 py-0.5 text-[11px] font-semibold whitespace-nowrap ${
                                  q.simulated
                                    ? 'bg-[#f2f3f5] text-[#4a5b6d]'
                                    : 'border border-[#d36500]/30 bg-[#fff7f2] text-[#d36500]'
                                }`}
                              >
                                {q.simulated ? 'OFFLINE' : 'LIVE'}
                              </span>
                            </td>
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
                            <td className="px-2.5 py-2.5 text-[#4b5563]">{diag}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
