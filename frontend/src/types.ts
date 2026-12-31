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
  detected_language?: string | null;
  detected_language_name?: string | null;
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
  capture_status?: 'ok' | 'failed_capture' | 'high_unconfirmed';
  capture_warning?: string | null;
  unconfirmed_pct?: number;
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
  detected_language?: string | null;
  detected_language_name?: string | null;
  has_english_translation?: boolean;
  search_mode: 'simulated' | 'live' | 'hybrid';
  category_scope?: string | null;
  export_filename?: string | null;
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
  status: 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';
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

export type UserRole = 'admin' | 'standard' | 'special';
export type DeliveryStatus = 'pending' | 'in_progress' | 'delivered';

export interface AuthUser {
  id: number;
  user_id: string;
  role: UserRole;
  special_access: boolean;
  full_name: string;
  company_website: string;
  email: string;
  is_active: boolean;
  run_limit: number | null;
  runs_used: number;
  can_run: boolean;
  source: string;
  sheet_row_index: number | null;
  sheet_sync_pending: boolean;
  welcome_email_sent_at?: string | null;
  welcome_email_error?: string | null;
  created_at: string;
  last_login_at: string | null;
}

export interface EmailServiceStatus {
  configured: boolean;
  provider: string;
  from_email: string;
}

export interface AuthMeResponse {
  authenticated: boolean;
  auth_required: boolean;
  user: AuthUser | null;
  support_contact_email: string;
  self_signup_enabled?: boolean;
}

export interface SignupPayload {
  email: string;
  website_confirm?: string;
}

export interface SignupResponse {
  ok: boolean;
  email: string;
  message: string;
}

export interface SheetsSyncStatus {
  configured: boolean;
  last_synced_at: string | null;
  last_error: string | null;
  imported_users: number;
  pushed_users: number;
  skipped_duplicates: number;
}

export interface SheetsSyncResult {
  ok: boolean;
  configured: boolean;
  synced_at: string;
  imported_users: number;
  pushed_users: number;
  skipped_duplicates: number;
  error: string | null;
}

export interface AdminOverview {
  total_users: number;
  standard_users: number;
  special_users: number;
  total_runs: number;
  completed_runs: number;
  active_runs: number;
  total_cost_usd: number;
  pending_delivery_count: number;
  total_delivery_count: number;
  sheets: SheetsSyncStatus;
  email?: EmailServiceStatus;
}

export interface AdminRunRecord {
  run_id: string;
  owner_user_id: string;
  owner_email: string;
  owner_role: string;
  input_url: string;
  domain: string;
  retailer_name: string;
  category_name: string;
  status: string;
  delivery_status: DeliveryStatus | null;
  has_dashboard: boolean;
  has_html: boolean;
  cost_usd: number | null;
  created_at: string;
  updated_at: string;
}

export interface DeliveryQueueItem {
  run_id: string;
  job_id: string;
  owner_user_id: string;
  owner_email: string;
  company_website: string;
  input_url: string;
  domain: string;
  retailer_name: string;
  stopped_at_stage: string;
  internal_reason: string;
  delivery_status: DeliveryStatus;
  admin_notes: string;
  created_at: string;
  updated_at: string;
}

export interface CreateUserPayload {
  email: string;
  special_access: boolean;
  send_email?: boolean;
  user_id?: string;
  company_website?: string;
  full_name?: string;
  password?: string;
}

export interface CreateUserResponse {
  ok: boolean;
  user: AuthUser;
  generated_password: string;
  sheet_synced: boolean;
  sheet_error: string | null;
  email_sent?: boolean;
  email_error?: string | null;
}

export interface SendUserEmailResponse {
  ok: boolean;
  user: AuthUser;
  generated_password?: string | null;
  password_was_reset: boolean;
  email_sent: boolean;
  email_error: string | null;
  sheet_synced: boolean;
  sheet_error: string | null;
}
