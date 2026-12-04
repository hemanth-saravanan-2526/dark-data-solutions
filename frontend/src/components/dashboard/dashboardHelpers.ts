import type {
  AfterAttributeState,
  AttributeSpec,
  AuditedProduct,
  SearchQueryResult,
  TodayStatus,
} from '../../types';

export function pct(num: number, denom: number): number {
  if (!denom || denom <= 0) return 0;
  return Math.round((num / denom) * 100);
}

export function isApplicable(product: AuditedProduct, attrName: string): boolean {
  const t = product.today[attrName];
  const a = product.after[attrName];
  if (t && t.st === 'nap') return false;
  if (a && a.nap) return false;
  return true;
}

export function isInFilter(product: AuditedProduct, attrName: string): boolean {
  if (!isApplicable(product, attrName)) return false;
  const t = product.today[attrName];
  return Boolean(t && t.st === 'filter');
}

export function isEnriched(product: AuditedProduct, attrName: string): boolean {
  if (!isApplicable(product, attrName)) return false;
  const a = product.after[attrName];
  return Boolean(a && !a.nba && !a.nap && Boolean(a.v));
}

export function isPendingApproval(product: AuditedProduct, attrName: string): boolean {
  if (!isApplicable(product, attrName)) return false;
  const a = product.after[attrName];
  return Boolean(a && a.nba && !a.nap);
}

export function getTodayChipInfo(st: TodayStatus | undefined): {
  label: string;
  cls: string;
} {
  switch (st) {
    case 'filter':
      return {
        label: 'Shopper filter',
        cls: 'bg-[#fff7f2] text-[#d36500] border border-[#d36500]/30',
      };
    case 'page':
      return {
        label: 'Product page',
        cls: 'bg-[#f8f8f8] text-[#212121] border border-[#cccccc]',
      };
    case 'name':
      return {
        label: 'Product name',
        cls: 'bg-[#f8f8f8] text-[#212121] border border-[#cccccc]',
      };
    case 'nap':
      return {
        label: 'Not applicable',
        cls: 'bg-[#f2f3f5] text-[#4a5b6d] border border-transparent',
      };
    default:
      return {
        label: 'Not available',
        cls: 'bg-[#e5e7eb] text-[#374151] border border-transparent',
      };
  }
}

export function getAfterChipInfo(state: AfterAttributeState | undefined): {
  kind: 'nap' | 'pending' | 'value';
  label: string;
  inReview: boolean;
} {
  if (!state) {
    return { kind: 'nap', label: '—', inReview: false };
  }
  if (state.nap) {
    return { kind: 'nap', label: 'Not applicable', inReview: false };
  }
  if (state.nba) {
    return { kind: 'pending', label: 'Need brand approval', inReview: false };
  }
  return {
    kind: 'value',
    label: state.v || '—',
    inReview: state.status === 'In review',
  };
}

export function summarizeAttributeSources(
  attrName: string,
  products: AuditedProduct[]
): string {
  const counts: Record<string, number> = {};
  for (const p of products) {
    if (!isApplicable(p, attrName)) continue;
    const a = p.after[attrName];
    if (!a) continue;
    let label = 'rule';
    if (a.nba) {
      label = 'need brand approval';
    } else if (a.src) {
      label = a.src
        .split(' · ')[0]
        .replace(/^Rule:.*/i, 'rule')
        .trim()
        .toLowerCase();
    }
    if (!label) label = 'page data';
    counts[label] = (counts[label] || 0) + 1;
  }
  const entries = Object.entries(counts).sort((a, b) => b[1] - a[1]);
  return entries.map(([k, n]) => `${k} (${n})`).join(' · ') || '—';
}

export interface BrandGroup {
  name: string;
  products: AuditedProduct[];
  distinctBrandCount: number;
}

export function buildBrandGroups(products: AuditedProduct[]): BrandGroup[] {
  const byBrand = new Map<string, AuditedProduct[]>();
  for (const p of products) {
    const key = (p.brand || 'Unbranded').trim();
    const list = byBrand.get(key) || [];
    list.push(p);
    byBrand.set(key, list);
  }

  const sorted = Array.from(byBrand.entries()).sort((a, b) => {
    if (b[1].length !== a[1].length) return b[1].length - a[1].length;
    return a[0].localeCompare(b[0]);
  });

  const multi = sorted.filter(([, list]) => list.length >= 2);
  const primaries = (multi.length > 0 ? multi : sorted).slice(0, 7);
  const primarySet = new Set(primaries.map(([name]) => name));

  const groups: BrandGroup[] = primaries.map(([name, list]) => ({
    name,
    products: list,
    distinctBrandCount: 1,
  }));

  const rest = sorted.filter(([name]) => !primarySet.has(name));
  if (rest.length > 0) {
    const combinedProducts = rest.flatMap(([, list]) => list);
    groups.push({
      name: 'Other brands',
      products: combinedProducts,
      distinctBrandCount: rest.length,
    });
  }

  return groups;
}

export function buildQuerySearchUrl(
  template: string | null | undefined,
  queryText: string
): string | null {
  if (!template) return null;
  const encoded = encodeURIComponent(queryText).replace(/%20/g, '+');
  if (template.includes('{q}')) {
    return template.replace('{q}', encoded);
  }
  return `${template}${encoded}`;
}

export function getQueryTodayFound(query: SearchQueryResult): number {
  let count = 0;
  for (const pn of query.rel) {
    const pos = query.pos[String(pn)];
    if (pos !== null && pos !== undefined && pos <= 20) {
      count += 1;
    }
  }
  return count;
}

export function getQueryKeywordsLabel(query: SearchQueryResult): string {
  const parts: string[] = [];
  for (const [attr, vals] of Object.entries(query.required_criteria || {})) {
    if (Array.isArray(vals) && vals.length > 0) {
      parts.push(`${attr}: ${vals.join(' / ')}`);
    }
  }
  if (parts.length > 0) return parts.join(', ');
  return query.attr;
}

export function computeProductQueryDiagnostic(
  product: AuditedProduct,
  query: SearchQueryResult
): string {
  const reqKeys = Object.keys(query.required_criteria || {});
  const targetAttrs = reqKeys.length > 0 ? reqKeys : [query.attr];
  const reasons: string[] = [];

  for (const attr of targetAttrs) {
    const t = product.today[attr];
    const a = product.after[attr];
    if (a?.nba) {
      reasons.push(`no confirmed ${attr.toLowerCase()} value`);
    } else if (t?.st === 'page') {
      reasons.push(`${attr.toLowerCase()} on product page only`);
    } else if (t?.st === 'name') {
      reasons.push(`${attr.toLowerCase()} in product name only`);
    } else if (!t || t.st === 'na') {
      reasons.push(`no ${attr.toLowerCase()} value`);
    }
  }

  if (reasons.length > 0) return reasons.join(' · ');
  return query.reason || 'Not indexed in top results';
}

export function formatSearchModeLabel(
  mode: 'live' | 'hybrid' | 'simulated'
): string {
  if (mode === 'live') return 'Live Search';
  if (mode === 'hybrid') return 'Hybrid Live Audit';
  return 'Offline Search';
}

export function parseKvRows(product: AuditedProduct): Array<[string, string]> {
  const map = new Map<string, string>();
  for (const entry of product.kv_pairs || []) {
    const idx = entry.indexOf('=');
    if (idx <= 0) continue;
    const key = entry.slice(0, idx).trim();
    const val = entry.slice(idx + 1).trim();
    if (!key || !val) continue;
    const existing = map.get(key);
    if (existing) {
      if (!existing.includes(val)) {
        map.set(key, `${existing} · ${val}`);
      }
    } else {
      map.set(key, val);
    }
  }

  // Fallback to product bullets only when structured KV pairs are sparse
  if (map.size < 4 && Array.isArray(product.bullets) && product.bullets.length > 0) {
    let highlightIdx = 1;
    for (const rawBullet of product.bullets) {
      const bullet = (rawBullet || '').trim();
      if (!bullet) continue;
      const colonIdx = bullet.indexOf(':');
      if (colonIdx > 1 && colonIdx <= 32) {
        const k = bullet.slice(0, colonIdx).trim();
        const v = bullet.slice(colonIdx + 1).trim();
        if (k && v && !map.has(k)) {
          map.set(k, v);
          continue;
        }
      }
      if (!Array.from(map.values()).some((existing) => existing.includes(bullet))) {
        const label = highlightIdx === 1 ? 'Product detail' : `Detail ${highlightIdx}`;
        map.set(label, bullet);
        highlightIdx += 1;
      }
      if (map.size >= 10) break;
    }
  }

  return Array.from(map.entries());
}

export function cleanProductSizes(sizes: string[]): string[] {
  const seen = new Set<string>();
  const cleaned: string[] = [];
  for (const raw of sizes || []) {
    const trimmed = (raw || '').trim();
    if (!trimmed) continue;
    if (/size\s*&\s*fit|size\s*guide|select\s*size|choose/i.test(trimmed)) continue;
    const noStock = trimmed
      .replace(/\s*-\s*out of stock$/i, '')
      .replace(/\s*\(out of stock\)$/i, '')
      .trim();
    if (!noStock || seen.has(noStock)) continue;
    seen.add(noStock);
    cleaned.push(noStock);
    if (cleaned.length >= 10) break;
  }
  return cleaned;
}

export function findBeforeHighlights(
  product: AuditedProduct,
  decisionAttrs: AttributeSpec[],
  kvRows: Array<[string, string]>
): {
  highlightedKeys: Record<string, string>;
  missingAttrs: AttributeSpec[];
} {
  const highlightedKeys: Record<string, string> = {};
  const missingAttrs: AttributeSpec[] = [];
  const lowerIssues = (product.issues || []).map((x) => x.toLowerCase());

  for (const spec of decisionAttrs) {
    if (!isApplicable(product, spec.name)) continue;
    if (isInFilter(product, spec.name)) continue;

    const tState = product.today[spec.name];
    const aState = product.after[spec.name];
    const labelText = (spec.label || spec.name).toLowerCase();
    const attrTokens = labelText
      .split(/[^a-z0-9]+/)
      .filter((tok) => tok.length >= 4);

    const hasIssue =
      aState?.status === 'In review' ||
      lowerIssues.some(
        (iss) =>
          iss.includes(spec.name.toLowerCase()) ||
          iss.includes(labelText) ||
          attrTokens.some((tok) => iss.includes(tok))
      );

    const evPieces = [tState?.ev || '', aState?.ev || '']
      .join(';')
      .split(/[;·.\n]+/)
      .map((s) => s.trim().toLowerCase())
      .filter((s) => s.length >= 4);

    const matchedKeys: string[] = [];
    for (const [k, v] of kvRows) {
      const kl = k.toLowerCase();
      const vl = v.toLowerCase();
      const keyHit = attrTokens.some((tok) => kl.includes(tok));
      const evHit = evPieces.some(
        (piece) =>
          kl === piece ||
          vl.includes(piece) ||
          piece.includes(`${kl}:`) ||
          piece.includes(`${kl} ${vl}`)
      );
      if (keyHit || evHit) {
        matchedKeys.push(k);
      }
    }

    if (matchedKeys.length > 0) {
      for (const mk of matchedKeys) {
        if (highlightedKeys[mk]) continue;
        const rowVal = kvRows.find(([rk]) => rk === mk)?.[1] || '';
        if (hasIssue) {
          highlightedKeys[mk] = 'Conflicting';
        } else if (
          /^(normal|standard|regular)\b/i.test(rowVal) &&
          (tState?.st === 'na' || /carries no information|not stated/i.test(tState?.ev || ''))
        ) {
          highlightedKeys[mk] = 'No information';
        } else {
          highlightedKeys[mk] = 'Not a filter';
        }
      }
    } else if (!tState || tState.st === 'na' || aState?.nba) {
      missingAttrs.push(spec);
    }
  }

  return { highlightedKeys, missingAttrs };
}

export function isShortHeadSegment(seg?: string | null): boolean {
  const norm = (seg || '').trim().toLowerCase();
  return norm === 'best seller' || norm === 'best sellers' || norm === 'short head';
}

export function formatSegmentLabel(seg?: string | null): string {
  if (isShortHeadSegment(seg)) return 'Short head';
  const trimmed = (seg || '').trim();
  if (!trimmed) return 'Other';
  if (trimmed.toLowerCase() === 'long tail') return 'Long tail';
  return trimmed;
}
