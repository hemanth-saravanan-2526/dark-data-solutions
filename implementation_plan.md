# Implementation Plan: Automated E-Commerce Dark Data Scraping Workflow

## Goal Description

Design and implement an end-to-end, modular automated scraping pipeline that takes an e-commerce site root URL or product listing/category page URL, extracts **only Product Detail Page (PDP) URLs**, fetches their live HTML through the internal **Orchestration Agent API** (`POST /v1/fetch`), persists raw HTML snapshots with full audit manifests, and runs a **rule-driven HTML Content Extractor** to produce structured and dark-data-ready outputs.

Because the Orchestration Agent API is currently offline and the final HTML extraction rules will be provided later, this plan establishes:
1. A production-ready architecture aligned strictly with the Orchestration Agent's real API contract and runtime behavior.
2. Strict decoupling between **URL Discovery**, **HTML Fetching**, and **HTML Content Extraction** via persisted run artifacts, allowing extraction rules to be added and iterated offline without re-fetching pages.
3. A **Mock Orchestrator** mode so every stage can be built and verified end-to-end before the live API is operational.

---

## User Review Required

> [!IMPORTANT]
> **Key Architectural Decisions to Confirm Before Implementation**
> 1. **Decoupled Artifact-Driven Pipeline (Save HTML Locally)**: The reference `call_api.py` script is a test utility that prints results and discards page HTML. Our production fetcher will still consume/produce `call_api.py`-compatible `.txt` URL lists, **and** persist decoded HTML files + a JSONL manifest per run so Stage 3 (Content Extraction) can be developed and re-run locally with zero redundant API calls.
> 2. **Hybrid Listing-Page Fetch for Stage 1**: E-commerce listing pages may themselves be JS-rendered or bot-protected. Stage 1 will support a pluggable fetcher (direct HTTP for `robots.txt`/sitemaps, with optional Orchestrator API fetch or local fixture fallback for protected listing pages).
> 3. **Rule-Driven Stage 3 Scaffold**: Until you share the exact field/rule specification, Stage 3 will ship with a declarative YAML rule engine + universal metadata pre-extractors (JSON-LD, OpenGraph/meta, CSS/XPath, specification tables, and unstructured dark-data text blocks) ready to plug your rules straight in.

---

## Open Questions

> [!NOTE]
> Answering these will let us tailor the implementation cleanly during execution (sensible defaults are noted in parentheses):
> 1. **Target E-Commerce Platforms / Sample Sites**: Are we starting with specific sites (e.g., Shopify storefronts like boAt, WooCommerce, Magento, custom SPAs), or should we build platform-agnostic heuristics first? *(Default: platform-agnostic with built-in Shopify/WooCommerce/generic accelerators.)*
> 2. **Site Analyzer Output (`analyzer` JSON)**: Do you already have `analyzer_output.json` files from the Site Analyzer tool for target domains, or will we run without `analyzer` initially? *(Default: optional `--analyzer path/to/analyzer.json` flag; omitted when not provided.)*
> 3. **Variant URL Policy**: When a listing exposes color/size variants (e.g., `/products/item?variant=123`), should the Link Extractor collapse them to one canonical PDP URL or keep every variant URL? *(Default: collapse to canonical PDP URL, configurable per site.)*
> 4. **Preferred Output Formats**: Should Stage 3 output JSONL, JSON, CSV, Excel (`.xlsx`), or a combination? *(Default: `extracted.jsonl` + `extracted.csv` + `extraction_qa_report.json`.)*
> 5. **Concurrency & Run Size**: Roughly how many PDP URLs per run are typical (dozens, hundreds, or 10k+), and is a small default concurrency (e.g., 2–3 workers leveraging route rotation) acceptable? *(Default: configurable `--concurrency`, default `2`.)*

---

## Orchestration Agent Analysis (Reference Findings)

From [Orchestration Agent User Guide-noapi_v2.pdf](file:///c:/Users/Mob260005997/Dark%20data%20solutions/orchestrator%20ref/Orchestration%20Agent%20User%20Guide-noapi_v2.pdf) and [call_api.py](file:///c:/Users/Mob260005997/Dark%20data%20solutions/orchestrator%20ref/call_api.py):

| Aspect | Specification & Operational Implications |
| :--- | :--- |
| **Endpoint** | `POST http://34.200.125.158:8050/v1/fetch` (VPN required; one URL per request). Health check: `GET /v1/health`; Docs: `/api/docs`; Dashboard: `/`. |
| **Request Payload** | `{"url": "<required>", "analyzer": <optional site analyzer JSON>, "run_id": "<[A-Za-z0-9._-]+>"}`. Optional `X-API-Key` header support (`ORCH_API_KEY`) should be preserved in config. |
| **Client Timeout** | **`250` seconds** per HTTP request (agent runs up to 4 internal attempts within a 90s budget). |
| **Decision & Escalation** | AI (`Jev` -> `OpenAI`) -> `Rules`, always bounded by `Safety rules` (recent rate-limit starts on proxy; persistent failures trigger circuit breaker). Escalates `requests` -> `playwright` / `selenium` -> `nodriver`. |
| **Route Rotation** | Per-site URLs alternate `Lambda` <-> `Proxy`, **shared across parallel calls**. A small worker pool (2–4) naturally distributes across both routes without tripping circuit breakers. |
| **Verdict Header (Critical)** | **Never trust HTTP `200` alone.** Must verify `r.status_code == 200` **and** `X-Agent-Result == "success"`. Also capture `X-Agent-Strategy` and `X-Agent-Attempts` for observability. |
| **Content Decoding (Critical)** | Response JSON has `content`, `content_encoding` (`"text"` or `"base64"`), `status_code`, `final_url`, `error`. **Must check `content_encoding == "base64"` and decode before parsing HTML.** |
| **Failure Labels** | **Permanent (do not retry):** `not_found` (404). **Retryable later:** `blocked`, `captcha`, `rate_limited`, `empty_content`, `wrong_page`, `server_error`, `timeout`, `network_error`, `service_error`. |
| **Gap in `call_api.py`** | `call_api.py` sends URLs sequentially, discards `content`, lacks `analyzer` payload, `base64` decoding, checkpoint/resume, and failed-URL export. We keep `.txt` format compatibility with `call_api.py` while building a full production client. |

---

## End-to-End Workflow Flowchart

> [!TIP]
> A clean, interactive, presentation-ready visual flowchart is also available in the standalone artifact: [workflow_flowchart.html](file:///C:/Users/Mob260005997/.gemini/antigravity/brain/8b36afcf-a3db-40b5-9b07-46429f04f8f9/workflow_flowchart.html).

```mermaid
flowchart TD
    U["User Input: Site URL or Listing URL + Optional Site Config / Analyzer JSON"] --> INIT["Stage 0: Init Run Workspace & Sanitized run_id"]

    INIT --> MODE{"Input Type?"}
    MODE -- "Listing / Category URL" --> LIST["Fetch Listing Pages & Follow Pagination"]
    MODE -- "Root Domain / Homepage" --> SITEMAP["Check robots.txt / Product Sitemaps / Category Seeds"]

    LIST --> NORM["Stage 1: Normalize, Dedupe & Filter PDP-Only URLs"]
    SITEMAP --> NORM

    NORM --> PDP_TXT["Save pdp_urls.txt (call_api.py compatible) + pdp_urls_meta.jsonl + rejected_urls.jsonl"]

    PDP_TXT --> HEALTH{"Fetch Mode?"}
    HEALTH -- "Live Mode" --> PREFLIGHT["Pre-flight Check: GET /v1/health"]
    HEALTH -- "Offline / Mock Mode" --> MOCK["Local Fixture / Mock Orchestrator"]

    PREFLIGHT --> BATCH["Stage 2: Batch Orchestrator Client (POST /v1/fetch, run_id, analyzer, timeout=250s)"]
    MOCK --> BATCH

    subgraph ORCH["Orchestration Agent (Server-Side)"]
        DECIDE["Decide Service & Route: AI Jev -> OpenAI -> Rules + Safety Guard"]
        FETCH["Execute Fetch: requests / playwright / selenium / nodriver via Lambda <-> Proxy"]
        JUDGE{"Real Page? (Check Content)"}
        DECIDE --> FETCH --> JUDGE
        JUDGE -- "No & Attempts < 4 & < 90s" --> DECIDE
    end

    BATCH --> DECIDE
    JUDGE -- "X-Agent-Result == success" --> DECODE["Decode content (text or base64) & Save raw_html/<hash>.html"]
    JUDGE -- "Failure Label" --> FAIL_CHK{"not_found (404)?"}

    FAIL_CHK -- "Yes (Permanent)" --> MANIFEST["Append to fetch_manifest.jsonl"]
    FAIL_CHK -- "No (Retryable)" --> DLQ["Write to failed_urls.txt (Retry Queue)"] --> MANIFEST
    DECODE --> MANIFEST

    MANIFEST --> PARSE["Stage 3: HTML Parser & Pre-Extractors (JSON-LD, Meta, DOM, Spec Tables)"]
    PARSE --> RULES["Apply Configurable Rule Engine (rules/*.yaml) + Dark Data Capture"]
    RULES --> EXPORT["Stage 4: Export extracted.jsonl / .csv + extraction_qa_report.json + run_summary.json"]
```

---

## Proposed Changes

All project code will live in a clean Python 3.12 package inside `c:\Users\Mob260005997\Dark data solutions`, leaving the existing `orchestrator ref/` folder untouched as reference material.

### Directory & Module Structure

```text
c:\Users\Mob260005997\Dark data solutions\
├── orchestrator ref/                     # Existing reference docs (untouched)
├── pyproject.toml                        # Dependencies, CLI entrypoint, pytest config
├── README.md                             # Usage guide (Windows PowerShell examples)
├── configs/
│   ├── default_site.yaml                 # Default PDP URL patterns & discovery limits
│   └── rules/
│       └── default_pdp_rules.yaml        # Starter extraction rules (replaced/extended later)
├── src/
│   └── darkdata_scraper/
│       ├── __init__.py
│       ├── config.py                     # Pydantic settings, site profile & run workspace manager
│       ├── models.py                     # Typed dataclasses/Pydantic models for all stages
│       ├── cli.py                        # Unified CLI: discover | fetch | extract | run
│       ├── discovery/
│       │   ├── __init__.py
│       │   ├── page_fetcher.py           # Pluggable listing fetcher (direct / orchestrator / mock)
│       │   ├── strategies.py             # Listing crawler, pagination follower, sitemap parser
│       │   ├── pdp_classifier.py         # URL normalizer, negative/positive rules, DOM card scorer
│       │   └── link_extractor.py         # Stage 1 coordinator -> writes pdp_urls.txt & meta
│       ├── orchestrator/
│       │   ├── __init__.py
│       │   ├── client.py                 # Live POST /v1/fetch client (base64, headers, health check)
│       │   ├── mock_client.py            # Offline mock orchestrator reading fixture HTMLs
│       │   └── batch_runner.py           # Stage 2 runner: checkpoint/resume, concurrency, DLQ
│       └── extraction/
│           ├── __init__.py
│           ├── pre_extractors.py         # JSON-LD, OpenGraph/Meta, Spec Tables, Dark Data blocks
│           ├── transforms.py             # Price, whitespace, URL, regex, list normalizers
│           ├── rule_engine.py            # Declarative YAML rule evaluator + custom hook registry
│           ├── exporters.py              # JSONL, JSON, CSV + Attribute Quality QA report
│           └── content_extractor.py      # Stage 3 coordinator (operates on local raw_html/)
├── tests/
│   ├── fixtures/                         # Sample listing HTML, sitemap XML, PDP HTML (text & base64)
│   ├── test_pdp_classifier.py
│   ├── test_link_extractor.py
│   ├── test_orchestrator_client.py
│   ├── test_batch_runner.py
│   ├── test_rule_engine.py
│   └── test_pipeline_e2e.py
└── runs/                                 # Gitignored runtime outputs per run_id
    └── <run_id>/
        ├── pdp_urls.txt                  # One PDP URL per line (call_api.py compatible)
        ├── pdp_urls_meta.jsonl           # Discovery provenance & confidence scores
        ├── rejected_urls.jsonl           # Non-PDP URLs dropped (for rule debugging)
        ├── raw_html/                     # Decoded HTML snapshots (<sha256_16>.html)
        ├── fetch_manifest.jsonl          # Per-URL agent result, strategy, attempts, html_path
        ├── failed_urls.txt               # Retryable failed URLs (excludes 404 not_found)
        ├── extracted.jsonl               # Extracted product + dark-data records
        ├── extracted.csv                 # Flattened tabular review export
        ├── extraction_qa_report.json     # Field fill-rate & validation report
        └── run_summary.json              # End-to-end metrics & dashboard URL
```

---

### Core Infrastructure & Models

#### [NEW] `pyproject.toml`
Defines Python `>=3.11` package metadata, CLI entrypoint (`darkdata-scraper = "darkdata_scraper.cli:main"`), and core dependencies:
- `requests>=2.32` (Orchestrator API & HTTP client)
- `beautifulsoup4>=4.12` + `lxml>=5.2` (fast HTML/XML parsing & XPath/CSS support)
- `pydantic>=2.7` (strict schema validation for configs, API responses, and outputs)
- `pyyaml>=6.0` (site configs and declarative extraction rules)
- `typer>=0.12` + `rich>=13.7` (clean CLI with progress tables and Windows PowerShell support)
- Dev: `pytest>=8.2`, `responses>=0.25` (HTTP mocking without hitting live endpoints)

#### [NEW] `src/darkdata_scraper/config.py` & `models.py`
- `RunContext`: Generates/sanitizes `run_id` matching `^[A-Za-z0-9._-]+$` (per PDF Section 7.1) and creates `runs/<run_id>/` directories.
- `OrchestratorConfig`:
  - `base_url`: default `"http://34.200.125.158:8050"` (overridable via `ORCH_API_URL`)
  - `api_key`: optional (`ORCH_API_KEY` env var -> sent as `X-API-Key` header if non-empty)
  - `timeout_seconds`: `250`
  - `concurrency`: default `2`
  - `consecutive_error_pause_threshold`: `5` (backoff guard if site circuit breaker trips)
- `SiteProfile`: Per-domain overrides for discovery mode (`auto`, `listing`, `sitemap`), `include_patterns`, `exclude_patterns`, `strip_query_params`, `collapse_variants`, `max_pages`, `max_products`, and optional `analyzer_path`.
- Typed models: `DiscoveredUrl`, `FetchRecord`, `ExtractedProduct`, `RunSummary`.

---

### Stage 1: PDP-Only Link Extractor (`src/darkdata_scraper/discovery/`)

#### [NEW] `page_fetcher.py`
Pluggable interface `ListingPageFetcher` with 3 implementations:
1. `DirectHttpFetcher`: Fast `requests.Session` with browser-like headers (ideal for `robots.txt`, sitemaps, and unprotected pages).
2. `OrchestratorListingFetcher`: Routes listing page URLs through `POST /v1/fetch` (using `run_id = f"{run_id}-discover"`) when listing pages require JS rendering or bot-protection bypass.
3. `MockFixtureFetcher`: Loads local fixture HTML/XML files for offline tests.

#### [NEW] `strategies.py`
Implements three complementary discovery strategies:
1. **Listing Page & Pagination Strategy** (default when URL path is not root `/`):
   - Extracts product links from: (a) JSON-LD `ItemList` / `Product` blocks, (b) embedded JSON state (e.g., `__NEXT_DATA__`), and (c) DOM `<a href>` inside product grids.
   - Detects & follows pagination via `<link rel="next">`, `a[rel="next"]`, common next-page selectors/query params (`?page=`, `?p=`, `?start=`), and Shopify `/collections/<handle>/products.json?page=N&limit=250` shortcut when detected.
   - Enforces `visited_pages` set, `max_pages` cap, and early termination if a page adds 0 new PDP URLs.
2. **Sitemap Strategy** (default when input is a site homepage / root domain):
   - Parses `robots.txt` for `Sitemap:` entries (fallback `/sitemap.xml`).
   - Recursively expands sitemap indexes, prioritizing product sitemaps (`*product*`, `*pdp*`, `*item*`).
3. **Homepage Category Seed Fallback**:
   - If a root domain has no accessible sitemap, extracts top-level category/collection URLs and delegates bounded crawls to the Listing Strategy.

#### [NEW] `pdp_classifier.py`
Guarantees **only Product Detail Page URLs** pass to Stage 2:
- **Normalization**:
  - `urljoin` relative links, enforce same registrable domain, strip fragments (`#...`), drop tracking query params (`utm_*`, `fbclid`, `gclid`, `ref`, `srsltid`, `pos`, etc.).
  - Rewrite collection-scoped product URLs (e.g., `/collections/earbuds/products/rockerz-205` -> `/products/rockerz-205`) to prevent duplicates.
  - Configurable variant query-param collapsing (`variant`, `sku`, `color`, `size`).
- **Rule & Heuristic Classification**:
  - **Hard Negative Exclusions**: `/cart`, `/checkout`, `/account`, `/login`, `/search`, `/blog`, `/pages/`, `/policies/`, `/about`, `/contact`, `/faq`, `/collections$` (collection index itself), static media/doc extensions.
  - **Positive PDP Patterns**: Platform-aware regexes (`/products/[^/]+`, `/product/[^/]+`, `/p/[^/]+`, `/dp/[A-Z0-9]+`, `/item/[^/]+`, `/pd/[^/]+`) plus custom site `include_patterns`.
  - **DOM Context Scoring** (for sites with flat/custom URL slugs): Scores links by structural signals (inside JSON-LD `ItemList` = +5; inside repeated sibling card with price + image = +3; matches PDP URL regex = +3; inside `<nav>`/`<header>`/`<footer>` = -4). Links meeting `min_confidence` pass; others are logged to `rejected_urls.jsonl` with reason codes.

#### [NEW] `link_extractor.py`
Coordinates discovery -> normalization -> PDP classification -> deduplication and outputs:
- `runs/<run_id>/pdp_urls.txt` (UTF-8, `#` metadata header, one PDP URL per line — directly usable with `orchestrator ref/call_api.py`).
- `runs/<run_id>/pdp_urls_meta.jsonl` & `runs/<run_id>/rejected_urls.jsonl`.

---

### Stage 2: Orchestrator Batch Fetcher (`src/darkdata_scraper/orchestrator/`)

#### [NEW] `client.py`
Clean wrapper around the Orchestration Agent API:
```python
class OrchestratorClient:
    def health_check(self) -> tuple[bool, str]:
        """GET /v1/health with short timeout (10s) before starting a batch."""

    def fetch_url(
        self,
        url: str,
        run_id: str,
        analyzer: dict | None = None,
    ) -> FetchResult:
        """
        POST /v1/fetch (timeout=250s).
        Checks BOTH status_code == 200 AND X-Agent-Result == 'success'.
        Decodes content_encoding == 'base64' automatically.
        Captures X-Agent-Strategy, X-Agent-Attempts, final_url, upstream status_code, error.
        """
```
Key defensive behaviors built in:
- Decodes `content_encoding == "base64"` via `base64.b64decode(raw).decode("utf-8", errors="replace")`.
- Handles malformed/non-JSON error responses gracefully without crashing the batch.
- Classifies failure labels into `PERMANENT_FAILURES = {"not_found"}` vs `RETRYABLE_FAILURES`.

#### [NEW] `mock_client.py`
Implements the exact same `OrchestratorClient` interface for offline development & CI:
- Serves HTML from a fixture directory mapped by URL pattern/hash.
- Can simulate `success` (`text` and `base64`), `not_found`, `captcha`, `rate_limited`, and `blocked` responses with realistic `X-Agent-*` headers.

#### [NEW] `batch_runner.py`
Production replacement for `call_api.py` (while staying 100% `.txt`-compatible):
- Loads URLs with `encoding="utf-8-sig"`, ignoring blank lines and `#` comments.
- **Checkpoint & Resume**: Reads existing `fetch_manifest.jsonl` on `--resume` and skips URLs already in `{success, not_found}`.
- **Controlled Concurrency**: Uses `ThreadPoolExecutor(max_workers=config.concurrency)` so calls naturally leverage the Orchestrator's shared per-site `Lambda <-> Proxy` route rotation.
- **Circuit-Breaker Backoff**: Tracks consecutive `rate_limited`/`service_error` responses and pauses with exponential backoff (`10s`, `30s`, `60s`) to avoid hammering a paused domain.
- **Atomic HTML Persistence**: Writes each successful HTML page to `runs/<run_id>/raw_html/<sha256(url)[:16]>.html` and appends a structured JSON line to `fetch_manifest.jsonl`.
- **Retry Queue Export**: Writes all retryable failed URLs to `runs/<run_id>/failed_urls.txt` so they can be re-run in one command (`darkdata-scraper fetch --urls runs/<id>/failed_urls.txt --run-id <id>-retry`).

---

### Stage 3: Rule-Driven HTML Content Extractor (`src/darkdata_scraper/extraction/`)

Designed specifically so your upcoming extraction rules drop cleanly into `configs/rules/<site>.yaml` with zero pipeline rewrites.

#### [NEW] `pre_extractors.py`
Runs once per HTML document and builds a structured `ParsedPage` context:
- `soup` (`BeautifulSoup` with `lxml`) & `lxml_tree` (for XPath)
- `json_ld`: All parsed JSON-LD blocks (with helpers for `Product`, `Offer`, `BreadcrumbList`, `AggregateRating`)
- `meta`: OpenGraph (`og:*`), Twitter cards, `<meta>` tags, `<link rel="canonical">`, `<title>`
- `spec_tables`: Automatically extracts HTML `<table>` / `<dl>` / key-value lists into normalized `{key: value}` pairs (essential for e-commerce technical specs / dark data)
- `dark_data_blocks`: Captures raw unstructured sections (product description text, feature bullets, accordion/tab panels, linked spec PDFs/manuals) for downstream attribute-enrichment workflows.

#### [NEW] `rule_engine.py` & `transforms.py`
Declarative YAML rule specification where each output field specifies an ordered fallback chain:
```yaml
# Example schema in configs/rules/default_pdp_rules.yaml (customizable once rules are provided)
fields:
  product_name:
    required: true
    sources:
      - { type: json_ld, path: "Product.name" }
      - { type: meta, name: "og:title" }
      - { type: css, selector: "h1" }
    transforms: [strip, normalize_whitespace]

  price:
    required: true
    sources:
      - { type: json_ld, path: "Product.offers.price" }
      - { type: meta, name: "product:price:amount" }
      - { type: css, selector: "[itemprop='price']", attr: "content" }
    transforms: [parse_float]

  specifications:
    sources:
      - { type: spec_table }
    transforms: [clean_dict]
```
- Supports custom Python extractor hooks (`@register_extractor("name")`) for complex site-specific rules that go beyond CSS/XPath/JSON-LD.

#### [NEW] `exporters.py` & `content_extractor.py`
- Iterates over all `success` entries in `fetch_manifest.jsonl`, loads each local HTML snapshot, runs the rule engine, and emits:
  - `extracted.jsonl` (one structured product record per line, including `source_url`, `final_url`, `extracted_fields`, `dark_data`, `missing_required_fields`)
  - `extracted.csv` (flattened tabular export)
  - `extraction_qa_report.json` (total pages processed, per-field fill rate %, missing required fields list — directly measuring attribute completeness!)

---

### Stage 4: CLI & Observability (`src/darkdata_scraper/cli.py`)

#### [NEW] `cli.py`
Clean Typer CLI supporting both full-pipeline runs and independent stage re-runs:
```powershell
# 1. End-to-end run (offline mock mode until API is operational)
python -m darkdata_scraper run "https://www.example.com/collections/audio" --mode mock --run-id demo-01

# 2. End-to-end run (live mode once Orchestrator API + VPN are active)
python -m darkdata_scraper run "https://www.boat-lifestyle.com/collections/wireless-earbuds" `
  --analyzer ".\configs\boat_analyzer.json" --run-id boat-20261126-01 --concurrency 2

# 3. Stage-by-stage execution (e.g., re-run extraction after updating rules — zero API calls!)
python -m darkdata_scraper discover "https://www.example.com/collections/audio" --run-id boat-01
python -m darkdata_scraper fetch --urls ".\runs\boat-01\pdp_urls.txt" --run-id boat-01 --resume
python -m darkdata_scraper extract --run-dir ".\runs\boat-01" --rules ".\configs\rules\boat_rules.yaml"
```

---

## Verification Plan

> [!WARNING]
> **Live API Constraint**: Per your instructions, **no requests will be sent to `http://34.200.125.158:8050`** during development or testing while the API is offline. All verification uses unit tests, HTTP mocks (`responses`), and offline HTML/XML fixture packs.

### Automated Tests (`pytest`)
Once implemented, run:
```powershell
pytest -v
```
Test suite coverage:
1. `test_pdp_classifier.py`: Verifies URL normalization, tracking-param stripping, collection-to-PDP rewriting, variant collapsing, hard negative exclusions (cart/login/blog/category), and DOM card scoring precision.
2. `test_link_extractor.py`: Tests listing pagination traversal, cycle detection, sitemap index expansion, and `pdp_urls.txt` format compatibility with `call_api.py`.
3. `test_orchestrator_client.py`: Mocks `POST /v1/fetch` via `responses` to verify:
   - `X-Agent-Result == "success"` with `content_encoding: "text"` AND `content_encoding: "base64"`
   - HTTP `200` with `X-Agent-Result: "captcha"` is correctly rejected as failure (not parsed as a real page!)
   - `analyzer` JSON and `run_id` are transmitted accurately; `timeout=250` is enforced
   - `not_found` (404) is marked permanent while `rate_limited`/`blocked`/`timeout` route to `failed_urls.txt`
4. `test_batch_runner.py`: Tests checkpoint/resume (already-fetched URLs skipped), concurrency, HTML snapshot persistence, and `failed_urls.txt` generation.
5. `test_rule_engine.py`: Tests JSON-LD, OpenGraph, CSS, XPath, spec-table extraction, fallback precedence, transforms, and QA fill-rate calculation.
6. `test_pipeline_e2e.py`: Runs the full `discover -> fetch (mock) -> extract` pipeline end-to-end on realistic e-commerce fixtures and validates every artifact under `runs/<run_id>/`.

### Manual Verification (Once Live API Is Operational)
1. Connect to VPN and verify `curl.exe http://34.200.125.158:8050/v1/health`.
2. Run `discover` on 1 target listing URL and inspect `runs/<run_id>/pdp_urls.txt` and `rejected_urls.jsonl` to confirm 100% PDP-only accuracy.
3. Run `fetch` on a small smoke batch (`--limit 5`) and inspect both `runs/<run_id>/fetch_manifest.jsonl` and the Orchestrator dashboard (`http://34.200.125.158:8050/` -> Live tab).
4. Apply your final content extraction rules in `configs/rules/<site>.yaml`, run `extract`, and review `extracted.csv` and `extraction_qa_report.json`.
