export type AttributeGroup = 'filter' | 'decision';
export type TodayStatus = 'filter' | 'page' | 'name' | 'conflict' | 'na' | 'nap';
export type VerdictCode = 'M' | 'N' | 'W';

export interface AttributeSpec {
  name: string;
  label?: string;
  group: AttributeGroup;
  description?: string;
  applicability_note?: string | null;
  allowed_values: string[];
  multi_value: boolean;
}

export interface CategorySchema {
  retailer_name: string;
  domain: string;
  category_name: string;
  currency_code: string;
  currency_symbol: string;
  search_url_template?: string | null;
  filter_attrs: AttributeSpec[];
  decision_attrs: AttributeSpec[];
}

export interface TodayAttributeState {
  st: TodayStatus;
  ev: string;
}

export interface AfterAttributeState {
  v: string;
  status: string;
  src: string;
  ev: string;
  conf: number | null;
  nba: boolean;
  nap: boolean;
}

export interface ProductSearchRef {
  id: string;
  q: string;
  attr: string;
  rel: boolean;
  pos: number | null;
  after_found: boolean;
}

export interface AuditedProduct {
  n: number;
  rank: number | null;
  seg: string;
  sku: string | null;
  brand: string;
  name: string;
  price: number | null;
  original_price: number | null;
  currency: string;
  url: string;
  img: string | null;
  col: string | null;
  sizes: string[];
  retailer_type: string | null;
  subtype: string;
  description: string | null;
  kv_pairs: string[];
  bullets: string[];
  today: Record<string, TodayAttributeState>;
  after: Record<string, AfterAttributeState>;
  issues: string[];
  fixes: string[][];
  sr: ProductSearchRef[];
}

export interface SearchResultRow {
  rank: number;
  product_name: string;
  verdict: VerdictCode;
  why: string;
  pilot_n: number | null;
}

export interface SearchQueryResult {
  id: string;
  attr: string;
  q: string;
  kind: 'Short' | 'Detailed';
  required_criteria: Record<string, string[]>;
  excluded_criteria: Record<string, string[]>;
  subtype_filter: string[];
  n_results: number;
  rows: SearchResultRow[];
  rel: number[];
  pos: Record<string, number | null>;
  after_found: number[];
  reason: string;
  simulated: boolean;
}

export interface BrandApprovalItem {
  product_n: number;
  brand: string;
  product_name: string;
  sku: string | null;
  attribute: string;
  action_type: 'missing_value' | 'fix_contradiction';
  current_page_evidence: string;
  reason: string;
  url: string;
}

export interface ApprovalRecord {
  product_n: number;
  attribute: string;
  approved_value: string | null;
  status: 'approved' | 'not_applicable';
  updated_at: string;
}

export interface AttributeBreakdown {
  name: string;
  applicable: number;
  not_applicable: number;
  in_filter_today: number;
  dark_data_on_page: number;
  not_available_today: number;
  after_enrichment: number;
  need_brand_approval: number;
  today_pct: number;
  dark_pct: number;
  after_pct: number;
}

export interface SubtypeBreakdown {
  name: string;
  count: number;
  today_pct: number;
  after_pct: number;
  main_gaps: string[];
}

export interface SearchTally {
  M: number;
  N: number;
  W: number;
  total: number;
  match_pct: number;
  not_confirmed_pct: number;
  wrong_pct: number;
  not_matching_pct: number;
}

export interface SummaryMetrics {
  kpi1: {
    today_pct: number;
    after_pct: number;
    today_count: number;
    after_count: number;
    denom: number;
  };
  kpi2_attr: AttributeBreakdown | null;
  kpi3_attr: AttributeBreakdown | null;
  filters_today_count: number;
  filters_after_count: number;
  search: {
    query_count: number;
    all: SearchTally;
    short: SearchTally;
    detailed: SearchTally;
  };
  pilot_lift: {
    total_pairs: number;
    found_today: number;
    found_after: number;
    by_attr: Record<string, { total: number; today: number; after: number }>;
  };
  per_attribute: Record<string, AttributeBreakdown>;
  per_subtype: SubtypeBreakdown[];
  issues_total: number;
}

export interface DashboardMeta {
  run_id: string;
  retailer_name: string;
  domain: string;
  category_name: string;
  input_url: string;
  retailer_logo_url?: string | null;
  captured_date: string;
  sample_size: number;
  total_catalog_products: number;
  currency_code: string;
  currency_symbol: string;
  search_mode: 'simulated' | 'live' | 'hybrid';
  model_used: string;
  generated_at: string;
}

export interface CompetitorAttributeScore {
  attribute: string;
  yes: number;
  checked: number;
}

export interface CompetitorBenchmarkSummary {
  competitor_count: number;
  checked_count: number;
  market: string;
  category_label: string;
  checked_date: string;
  attributes: CompetitorAttributeScore[];
}

export interface DashboardDataset {
  meta: DashboardMeta;
  schema: CategorySchema;
  products: AuditedProduct[];
  queries: SearchQueryResult[];
  key_findings: string[];
  listing_issues: string[];
  brand_approval_queue: BrandApprovalItem[];
  approvals_history?: ApprovalRecord[];
  summary_metrics: SummaryMetrics;
  competitor_benchmark?: CompetitorBenchmarkSummary | null;
}

export interface DashboardSummaryCard {
  run_id: string;
  retailer_name: string;
  domain: string;
  category_name: string;
  input_url: string;
  retailer_logo_url: string;
  has_cached_logo: boolean;
  captured_date: string;
  generated_at: string;
  sample_size: number;
  total_catalog_products: number;
  search_mode: 'simulated' | 'live' | 'hybrid';
  kpi1_today_pct: number;
  kpi1_after_pct: number;
  pilot_found_today: number;
  pilot_found_after: number;
  pilot_total_pairs: number;
  search_not_matching_pct: number;
  approval_queue_count: number;
  issues_total: number;
}

export interface AgentNodeState {
  id: string;
  title: string;
  subtitle: string;
  status: 'pending' | 'running' | 'completed' | 'failed';
  progress_pct: number;
  metric_label: string;
  detail_text: string;
}

export interface JobLogEntry {
  ts: string;
  stage: string;
  level: string;
  message: string;
}

export interface JobStageInfo {
  status: string;
  summary?: Record<string, unknown> | null;
}

export interface ScrapeJobState {
  job_id: string;
  run_id: string;
  kind: 'scrape' | 'analyze' | 'full';
  url: string;
  status: 'queued' | 'running' | 'completed' | 'failed';
  current_stage: string;
  active_agent: string;
  overall_progress_pct: number;
  limit?: number | null;
  retailer_preview: {
    domain?: string;
    retailer_name?: string;
    category_name?: string;
    logo_url?: string | null;
    total_catalog_products?: number;
    sample_size?: number;
  };
  agents: AgentNodeState[];
  stages?: Record<string, JobStageInfo>;
  logs?: JobLogEntry[];
  fetch_done: number;
  fetch_total: number;
  team_followup?: boolean;
  error: string | null;
  created_at?: string;
  updated_at?: string;
}

export interface ApprovalUpdatePayload {
  product_n: number;
  attribute: string;
  value?: string;
  status: 'approved' | 'not_applicable';
}
