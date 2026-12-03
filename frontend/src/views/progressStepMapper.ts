import type { AgentNodeState, JobLogEntry, ScrapeJobState } from '../types';

export type StepIconId =
  | 'sampling'
  | 'deep_read'
  | 'dark_data'
  | 'enrichment'
  | 'search_test'
  | 'impact_report';

export type StepStatus = 'pending' | 'running' | 'completed' | 'failed';

export interface ProgressStepCard {
  id: string;
  stepNumber: number;
  icon: StepIconId;
  title: string;
  description: string;
  status: StepStatus;
  progressPct: number;
  boxText: string;
  footerLabel: string;
}

function asNumber(val: unknown): number | null {
  return typeof val === 'number' && Number.isFinite(val) ? val : null;
}

function lastLogMatching(logs: JobLogEntry[], regex: RegExp, stage?: string): RegExpMatchArray | null {
  for (let i = logs.length - 1; i >= 0; i -= 1) {
    const entry = logs[i];
    if (stage && entry.stage !== stage) continue;
    const match = entry.message.match(regex);
    if (match) return match;
  }
  return null;
}

function firstLogMatching(logs: JobLogEntry[], regex: RegExp, stage?: string): RegExpMatchArray | null {
  for (let i = 0; i < logs.length; i += 1) {
    const entry = logs[i];
    if (stage && entry.stage !== stage) continue;
    const match = entry.message.match(regex);
    if (match) return match;
  }
  return null;
}

export function formatStartTime(iso?: string): string | null {
  if (!iso) return null;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleTimeString([], {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
}

function footerForStatus(status: StepStatus): string {
  if (status === 'completed') return 'Done';
  if (status === 'running') return 'In progress…';
  if (status === 'failed') return 'Attention needed';
  return 'Queued';
}

export function buildProgressSteps(job: ScrapeJobState): {
  steps: ProgressStepCard[];
  activeStepNumber: number;
} {
  const byId = new Map<string, AgentNodeState>();
  for (const agent of job.agents || []) {
    byId.set(agent.id, agent);
  }

  const scout = byId.get('scout');
  const collector = byId.get('collector');
  const architect = byId.get('architect');
  const auditor = byId.get('auditor');
  const searcher = byId.get('searcher');
  const composer = byId.get('composer');

  const logs = job.logs || [];
  const discoverSummary = job.stages?.discover?.summary || {};
  const extractSummary = job.stages?.extract?.summary || {};
  const preview = job.retailer_preview || {};

  const sampleTarget =
    asNumber(discoverSummary.sampled_count) ||
    asNumber(preview.sample_size) ||
    (job.fetch_total > 0 ? job.fetch_total : null) ||
    (job.limit && job.limit > 0 ? job.limit : null) ||
    25;

  // ── STEP 1: Smart Sampling ─────────────────────────────────────────────────
  const step1Status: StepStatus = scout?.status || 'pending';
  const totalCatalog =
    asNumber(discoverSummary.total_products_detected) ||
    asNumber(preview.total_catalog_products);
  const sampledFinal =
    asNumber(discoverSummary.sampled_count) ||
    asNumber(preview.sample_size) ||
    sampleTarget;

  let step1Box = 'Opening your category page';
  if (step1Status === 'completed') {
    step1Box =
      totalCatalog && totalCatalog > 0
        ? `${sampledFinal} products selected from ${totalCatalog.toLocaleString()}`
        : `${sampledFinal} products selected`;
  } else if (step1Status === 'failed') {
    step1Box = scout?.detail_text || 'Unable to inspect category listings';
  } else if (step1Status === 'running') {
    const savedMatch = lastLogMatching(logs, /Saved (\d+) eligible PDP URLs/i, 'discover');
    const verifyingMatch = lastLogMatching(logs, /verif|check\s*5e|check 5e|opening pdp/i, 'discover');
    const curatingMatch = lastLogMatching(logs, /curating|eligibility|sample/i, 'discover');
    const dedupMatch = lastLogMatching(logs, /(\d+)\s+ID dupes removed/i, 'discover');
    const crawlMatch = lastLogMatching(
      logs,
      /(?:Full-list crawl page \d+:\s*(\d+) unique products|Reusing saved full list.*N=(\d+))/i,
      'discover'
    );
    const crawlCount = crawlMatch ? Number(crawlMatch[1] || crawlMatch[2]) : null;

    if (savedMatch) {
      step1Box = `Saving the ${Number(savedMatch[1])} product pages`;
    } else if (verifyingMatch) {
      step1Box = 'Checking each product page opens';
    } else if (curatingMatch || (scout?.progress_pct ?? 0) >= 80) {
      step1Box = 'Picking best sellers and long-tail products';
    } else if (dedupMatch) {
      step1Box = 'Removing repeated products';
    } else if (crawlCount !== null && Number.isFinite(crawlCount) && crawlCount > 0) {
      step1Box = `Reading the full product list (${crawlCount.toLocaleString()} products so far)`;
    } else {
      step1Box = 'Opening your category page';
    }
  }

  const step1: ProgressStepCard = {
    id: 'sampling',
    stepNumber: 1,
    icon: 'sampling',
    title: 'Smart Sampling',
    description: `Ranking your category and picking ${sampleTarget} products, best sellers to long tail, by a fixed rule`,
    status: step1Status,
    progressPct: step1Status === 'completed' ? 100 : scout?.progress_pct ?? 0,
    boxText: step1Box,
    footerLabel: footerForStatus(step1Status),
  };

  // ── STEP 2: Deep Page Read (collector + architect) ─────────────────────────
  const step2Status: StepStatus =
    collector?.status === 'failed' || architect?.status === 'failed'
      ? 'failed'
      : architect?.status === 'completed'
        ? 'completed'
        : collector?.status === 'running' ||
            collector?.status === 'completed' ||
            architect?.status === 'running'
          ? 'running'
          : 'pending';

  let step2Pct = 0;
  if (step2Status === 'completed') {
    step2Pct = 100;
  } else if (architect?.status === 'running') {
    step2Pct = Math.min(99, 70 + Math.round((architect.progress_pct || 0) * 0.3));
  } else if (collector?.status === 'completed') {
    step2Pct = 70;
  } else if (collector?.status === 'running') {
    step2Pct = Math.max(2, Math.round((collector.progress_pct || 0) * 0.7));
  }

  const totalPagesToFetch = job.fetch_total > 0 ? job.fetch_total : sampledFinal;
  const parsedSnapshotMatch = lastLogMatching(logs, /Parsed (\d+) HTML snapshots/i, 'extract');
  const extractedPages =
    asNumber(extractSummary.total_pages) ||
    (parsedSnapshotMatch ? Number(parsedSnapshotMatch[1]) : null) ||
    (job.fetch_done > 0 ? job.fetch_done : totalPagesToFetch);

  let step2Box = 'Waiting for step 1';
  if (step2Status === 'completed') {
    step2Box = `${extractedPages} product pages read · specs & descriptions captured`;
  } else if (step2Status === 'failed') {
    step2Box =
      architect?.status === 'failed'
        ? architect.detail_text || 'Failed while reading product specifications'
        : collector?.detail_text || 'Failed while opening product pages';
  } else if (step2Status === 'running') {
    if (architect?.status === 'running' || collector?.status === 'completed') {
      const reExtracted = lastLogMatching(logs, /Re-extracted (\d+) products/i, 'extract');
      const llmCalling = lastLogMatching(logs, /calling|synthesiz/i, 'extract');
      if (reExtracted || parsedSnapshotMatch) {
        step2Box = 'Building one list of attributes for the category';
      } else if (llmCalling) {
        step2Box = 'Capturing specs and composition details';
      } else {
        step2Box = 'Capturing facts from descriptions and size notes';
      }
    } else if (job.fetch_done > 0) {
      step2Box = `Capturing attributes from page ${job.fetch_done} of ${totalPagesToFetch}`;
    } else {
      step2Box = `Reading product pages (0 of ${totalPagesToFetch})`;
    }
  }

  const step2: ProgressStepCard = {
    id: 'deep_read',
    stepNumber: 2,
    icon: 'deep_read',
    title: 'Deep Page Read',
    description: 'Every fact from descriptions, size notes and specs, captured in one list',
    status: step2Status,
    progressPct: step2Pct,
    boxText: step2Box,
    footerLabel: footerForStatus(step2Status),
  };

  // ── Parse Phase 2 auditor logs shared by Step 3 (Dark Data) & Step 4 (Enrichment) ──
  const schemaDiscoveredMatch = lastLogMatching(
    logs,
    /Schema discovered[^:]*:\s*(\d+)\s+baseline filters,\s*(\d+)\s+decision attributes/i,
    'phase2'
  );
  const schemaStartingMatch = lastLogMatching(logs, /Discovering category schema/i, 'phase2');
  const firstBatchMatch = firstLogMatching(
    logs,
    /Auditing & enriching products batch\s+(\d+)\/(\d+)\s+\((\d+)\s+items\)/i,
    'phase2'
  );
  const lastBatchMatch = lastLogMatching(
    logs,
    /Auditing & enriching products batch\s+(\d+)\/(\d+)\s+\((\d+)\s+items\)/i,
    'phase2'
  );
  const auditedSummaryMatch = lastLogMatching(
    logs,
    /Audited\s+(\d+)\s+products\s*·\s*flagged\s+(\d+)\s+issues\s*·\s*queued\s+(\d+)\s+items/i,
    'phase2'
  );

  const filterFacetsCount =
    asNumber(discoverSummary.filter_facets_count) ??
    (schemaDiscoveredMatch ? Number(schemaDiscoveredMatch[1]) : null);
  const decisionAttrCount = schemaDiscoveredMatch ? Number(schemaDiscoveredMatch[2]) : null;
  const hasEnrichmentBatchesStarted = lastBatchMatch !== null;

  // ── STEP 3: Dark Data Detection ────────────────────────────────────────────
  let step3Status: StepStatus = 'pending';
  if (auditor?.status === 'completed' || hasEnrichmentBatchesStarted) {
    step3Status = 'completed';
  } else if (auditor?.status === 'failed') {
    step3Status = 'failed';
  } else if (auditor?.status === 'running') {
    step3Status = 'running';
  }

  let step3Pct = 0;
  if (step3Status === 'completed') {
    step3Pct = 100;
  } else if (step3Status === 'running') {
    if (schemaDiscoveredMatch) {
      step3Pct = 80;
    } else if (schemaStartingMatch) {
      step3Pct = 45;
    } else {
      step3Pct = Math.max(20, auditor?.progress_pct ?? 25);
    }
  }

  const flaggedIssuesCount = auditedSummaryMatch ? Number(auditedSummaryMatch[2]) : null;
  let step3Box = 'Waiting for step 2';
  if (step3Status === 'completed') {
    if (flaggedIssuesCount !== null && filterFacetsCount !== null && filterFacetsCount > 0) {
      step3Box = `${filterFacetsCount} filters checked · ${flaggedIssuesCount} data issues flagged`;
    } else if (flaggedIssuesCount !== null) {
      step3Box = `${flaggedIssuesCount} data issues flagged`;
    } else if (filterFacetsCount !== null && filterFacetsCount > 0 && decisionAttrCount !== null) {
      step3Box = `${filterFacetsCount} filters checked · ${decisionAttrCount} attributes mapped`;
    } else if (decisionAttrCount !== null) {
      step3Box = `${decisionAttrCount} attributes compared with your filters`;
    } else {
      step3Box = 'Page facts compared with your filters';
    }
  } else if (step3Status === 'failed') {
    step3Box = auditor?.detail_text || 'Failed while detecting dark data gaps';
  } else if (step3Status === 'running') {
    if (schemaDiscoveredMatch) {
      step3Box = 'Comparing page facts with your filters';
    } else if (schemaStartingMatch && filterFacetsCount !== null && filterFacetsCount > 0) {
      step3Box = 'Reading your category filters';
    } else if (schemaStartingMatch) {
      step3Box = 'Checking which facts are missing from your filters';
    } else {
      step3Box = 'Comparing page facts with your filters';
    }
  }

  const step3: ProgressStepCard = {
    id: 'dark_data',
    stepNumber: 3,
    icon: 'dark_data',
    title: 'Dark Data Detection',
    description: "Facts on your pages that your filters and search can't use",
    status: step3Status,
    progressPct: step3Pct,
    boxText: step3Box,
    footerLabel: footerForStatus(step3Status),
  };

  // ── STEP 4: Enrichment (Option A: follows Step 3 cleanly before Search) ────
  let step4Status: StepStatus = 'pending';
  if (auditor?.status === 'completed' || searcher?.status === 'running' || searcher?.status === 'completed') {
    step4Status = 'completed';
  } else if (auditor?.status === 'failed' && hasEnrichmentBatchesStarted) {
    step4Status = 'failed';
  } else if (auditor?.status === 'running' && hasEnrichmentBatchesStarted) {
    step4Status = 'running';
  }

  let step4Pct = 0;
  let step4Box = 'Waiting for step 3';
  const enrichTotal = extractedPages > 0 ? extractedPages : sampledFinal;

  if (step4Status === 'completed') {
    step4Pct = 100;
    const auditedCount = auditedSummaryMatch ? Number(auditedSummaryMatch[1]) : enrichTotal;
    const queueCount = auditedSummaryMatch ? Number(auditedSummaryMatch[3]) : null;
    if (queueCount !== null && queueCount > 0) {
      step4Box = `${auditedCount} products enriched · ${queueCount} ${queueCount === 1 ? 'request' : 'requests'} for brands`;
    } else {
      step4Box = `${auditedCount} products enriched`;
    }
  } else if (step4Status === 'failed') {
    step4Box = auditor?.detail_text || 'Failed while enriching product attributes';
  } else if (step4Status === 'running' && lastBatchMatch) {
    const batchIdx = Number(lastBatchMatch[1]);
    const totalBatches = Math.max(1, Number(lastBatchMatch[2]));
    const chunkItems = Number(lastBatchMatch[3]);
    const batchSize = firstBatchMatch ? Number(firstBatchMatch[3]) : chunkItems;
    const startIdx = (batchIdx - 1) * batchSize + 1;
    const endIdx = Math.min(enrichTotal, startIdx + chunkItems - 1);
    step4Pct = Math.min(95, Math.max(12, Math.round(((batchIdx - 0.5) / totalBatches) * 100)));
    step4Box =
      startIdx === endIdx
        ? `Enriching product ${startIdx} of ${enrichTotal}`
        : `Enriching products ${startIdx}–${endIdx} of ${enrichTotal}`;
  }

  const step4: ProgressStepCard = {
    id: 'enrichment',
    stepNumber: 4,
    icon: 'enrichment',
    title: 'Enrichment',
    description: 'Hidden facts turned into clean filter values, each with its source',
    status: step4Status,
    progressPct: step4Pct,
    boxText: step4Box,
    footerLabel: footerForStatus(step4Status),
  };

  // ── STEP 5: Search Stress Test (Option A: runs after Enrichment) ───────────
  const step5Status: StepStatus = searcher?.status || 'pending';
  const queryCountMatch = lastLogMatching(
    logs,
    /Running search audit across (\d+) queries/i,
    'phase2'
  );
  const queryCount = queryCountMatch ? Number(queryCountMatch[1]) : null;

  let step5Box = 'Waiting for step 4';
  if (step5Status === 'completed') {
    step5Box = queryCount ? `${queryCount} searches tested` : 'Shopper searches tested';
  } else if (step5Status === 'failed') {
    step5Box = searcher?.detail_text || 'Failed while testing shopper searches';
  } else if (step5Status === 'running') {
    if ((searcher?.progress_pct ?? 0) >= 70 && queryCount) {
      step5Box = `Checking results from ${queryCount} searches against product pages`;
    } else if (queryCount) {
      step5Box = `Running ${queryCount} shopper searches on your site`;
    } else {
      step5Box = 'Writing short and detailed shopper searches';
    }
  }

  const step5: ProgressStepCard = {
    id: 'search_test',
    stepNumber: 5,
    icon: 'search_test',
    title: 'Search Stress Test',
    description: 'Short and detailed shopper searches, every result checked',
    status: step5Status,
    progressPct: step5Status === 'completed' ? 100 : searcher?.progress_pct ?? 0,
    boxText: step5Box,
    footerLabel: footerForStatus(step5Status),
  };

  // ── STEP 6: Impact Report ──────────────────────────────────────────────────
  const step6Status: StepStatus = composer?.status || 'pending';
  let step6Box = 'Waiting for step 5';
  if (step6Status === 'completed') {
    step6Box = 'Your report is ready · View report →';
  } else if (step6Status === 'failed') {
    step6Box = composer?.detail_text || 'Failed while building report';
  } else if (step6Status === 'running') {
    const exportingMatch = lastLogMatching(logs, /Exporting/i, 'phase2');
    const summaryMatch = lastLogMatching(logs, /Synthesizing executive/i, 'phase2');
    if (exportingMatch) {
      step6Box = 'Preparing product pages, before and after';
    } else if (summaryMatch) {
      step6Box = 'Building your summary';
    } else {
      step6Box = 'Building your 4-view report';
    }
  }

  const step6: ProgressStepCard = {
    id: 'impact_report',
    stepNumber: 6,
    icon: 'impact_report',
    title: 'Impact Report',
    description: 'Summary, data coverage, search and product detail, before and after',
    status: step6Status,
    progressPct: step6Status === 'completed' ? 100 : composer?.progress_pct ?? 0,
    boxText: step6Box,
    footerLabel: footerForStatus(step6Status),
  };

  const steps = [step1, step2, step3, step4, step5, step6];
  const current =
    steps.find((s) => s.status === 'running' || s.status === 'failed') ||
    (steps.every((s) => s.status === 'completed') ? step6 : step1);

  return {
    steps,
    activeStepNumber: current.stepNumber,
  };
}
