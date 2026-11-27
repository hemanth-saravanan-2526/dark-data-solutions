# Dark Data Solutions — Phase 1 Scraping & Extraction Pipeline

Automated e-commerce scraping pipeline built for **Phase 1**:
1. **Stage 1 (`discover`)**: Resolves best-seller/popularity sorting (3-tier auto-sort), captures Page-1 shopper filter facets (`listing_filters.json`), and extracts **~25 stratified PDP URLs** (10 Best Sellers + 15 Long Tail per `Sample_Product_Logic.docx`) into `pdp_urls.txt`.
2. **Stage 2 (`fetch`)**: Calls the internal Orchestration Agent API (`POST /v1/fetch`) with `--concurrency 2`, verifies `X-Agent-Result == "success"`, decodes `base64` payloads when present, saves `raw_html/*.html`, and exports retryable failures to `failed_urls.txt`.
3. **Stage 3 (`extract`)**: Runs offline on saved HTML to parse structured fields, specification key-value pairs (`kv_pairs`), and unstructured dark-data blocks via declarative YAML rules (`configs/rules/default_pdp_rules.yaml`).

## Setup (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e ".[dev]"
```

## Usage

```powershell
# Run full Phase 1 pipeline (offline mock mode)
.\.venv\Scripts\python -m darkdata_scraper run "https://shop.example.com/collections/jackets" --mode mock --fixtures-dir tests\fixtures --run-id demo-01

# Run full Phase 1 pipeline against live Orchestrator API (VPN required)
.\.venv\Scripts\python -m darkdata_scraper run "https://www.example.com/collections/jackets" --mode live --run-id run-20261127-01 --concurrency 2

# Or execute stage-by-stage (re-run extract offline after updating rules)
.\.venv\Scripts\python -m darkdata_scraper discover "https://www.example.com/collections/jackets" --run-id run-01
.\.venv\Scripts\python -m darkdata_scraper fetch --urls ".\runs\run-01\pdp_urls.txt" --run-id run-01 --resume
.\.venv\Scripts\python -m darkdata_scraper extract --run-dir ".\runs\run-01" --rules ".\configs\rules\default_pdp_rules.yaml"

# Launch the HTML Frontend + Local Backend Console
.\.venv\Scripts\python -m darkdata_scraper serve --port 8080 --open
```

## Tests

```powershell
.\.venv\Scripts\pytest -v
```
