# Run LLM Cost Report — `darkdata-20261208-173009`

- **Models Used:** `gpt-6.2-sol + gpt-6-luna`
- **Base Model Pricing:** `gpt-6-luna` (Input: $0.10/1M · Cached: $0.01/1M · Cache Write: $0.12/1M · Output: $0.50/1M · >272,000 input tier: 2x in / 1.5x out)
- **Run Status:** `completed`
- **Sampled Products:** `25`
- **Generated At:** `2026-12-08T12:22:53.844123+00:00`
- **Total Run LLM Cost:** **$0.106932 USD**

## 6-Step Cost Breakdown

| Step | Stage Name | LLM Calls | Uncached Input | Cached Input | Cache Write | Output (incl. Reasoning) | Input Cost | Cached Cost | Cache Write Cost | Output Cost | Step Total (USD) | Share |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | Smart Sampling | 0 | 0 | 0 | 0 | 0 (0 rsn) | $0.000000 | $0.000000 | $0.000000 | $0.000000 | **$0.000000** | 0.0% |
| 2 | Deep Page Read | 1 | 3 | 0 | 11,219 | 2,359 (398 rsn) | $0.000006 | $0.000000 | $0.028047 | $0.023590 | **$0.051644** | 48.3% |
| 3 | Dark Data Detection | 1 | 3 | 0 | 1,836 | 717 (0 rsn) | $0.000006 | $0.000000 | $0.004590 | $0.007170 | **$0.011766** | 11.0% |
| 4 | Enrichment | 7 | 21 | 0 | 18,068 | 22,369 (7,414 rsn) | $0.000002 | $0.000000 | $0.002259 | $0.011184 | **$0.013445** | 12.6% |
| 5 | Search Stress Test | 14 | 9,928 | 0 | 1,445 | 8,438 (1,897 rsn) | $0.000999 | $0.000000 | $0.003612 | $0.014004 | **$0.018615** | 17.4% |
| 6 | Impact Report | 2 | 688 | 0 | 2,625 | 2,487 (1,187 rsn) | $0.000074 | $0.000000 | $0.006562 | $0.004825 | **$0.011462** | 10.7% |
| **Total** | **Full Run** | **25** | **10,643** | **0** | **35,193** | **36,370 (10,896 rsn)** | **$0.001087** | **$0.000000** | **$0.045071** | **$0.060774** | **$0.106932** | **100.0%** |

- **Avg Cost / LLM Call:** $0.004277 USD
- **Avg Cost / Sampled Product:** $0.004277 USD
- **Total LLM API Latency:** 307,715 ms

## Operation-Level Breakdown

| Step | Operation | Model | Calls | Prompt Tokens | Completion Tokens | Total Cost (USD) | Latency |
|---:|---|---|---:|---:|---:|---:|---:|
| 2 | `rule_synthesis` | `gpt-6.2-sol` | 1 | 11,222 | 2,359 | $0.051644 | 56,918 ms |
| 3 | `schema_discovery` | `gpt-6.2-sol` | 1 | 1,839 | 717 | $0.011766 | 20,274 ms |
| 4 | `product_audit_enrich_batch_1` | `gpt-6-luna` | 1 | 2,699 | 4,479 | $0.002577 | 26,582 ms |
| 4 | `product_audit_enrich_batch_2` | `gpt-6-luna` | 1 | 2,680 | 3,302 | $0.001986 | 19,025 ms |
| 4 | `product_audit_enrich_batch_3` | `gpt-6-luna` | 1 | 2,635 | 3,067 | $0.001863 | 17,542 ms |
| 4 | `product_audit_enrich_batch_4` | `gpt-6-luna` | 1 | 2,704 | 3,497 | $0.002086 | 19,480 ms |
| 4 | `product_audit_enrich_batch_5` | `gpt-6-luna` | 1 | 2,804 | 3,086 | $0.001893 | 18,084 ms |
| 4 | `product_audit_enrich_batch_6` | `gpt-6-luna` | 1 | 2,795 | 3,926 | $0.002312 | 21,332 ms |
| 4 | `product_audit_enrich_batch_7` | `gpt-6-luna` | 1 | 1,772 | 1,012 | $0.000727 | 7,115 ms |
| 5 | `search_query_generation` | `gpt-6.2-sol` | 1 | 1,448 | 1,030 | $0.013919 | 20,025 ms |
| 5 | `search_result_grading_Q1` | `gpt-6-luna` | 1 | 723 | 423 | $0.000284 | 3,273 ms |
| 5 | `search_result_grading_Q2` | `gpt-6-luna` | 1 | 753 | 613 | $0.000382 | 4,488 ms |
| 5 | `search_result_grading_Q3` | `gpt-6-luna` | 1 | 705 | 423 | $0.000282 | 3,508 ms |
| 5 | `search_result_grading_Q4` | `gpt-6-luna` | 1 | 753 | 533 | $0.000342 | 3,988 ms |
| 5 | `search_result_grading_Q5` | `gpt-6-luna` | 1 | 760 | 498 | $0.000325 | 4,017 ms |
| 5 | `search_result_grading_Q6` | `gpt-6-luna` | 1 | 738 | 462 | $0.000305 | 3,714 ms |
| 5 | `search_result_grading_Q7` | `gpt-6-luna` | 1 | 792 | 612 | $0.000385 | 4,280 ms |
| 5 | `search_result_grading_Q8` | `gpt-6-luna` | 1 | 767 | 624 | $0.000389 | 4,428 ms |
| 5 | `search_result_grading_Q9` | `gpt-6-luna` | 1 | 784 | 856 | $0.000506 | 6,046 ms |
| 5 | `search_result_grading_Q10` | `gpt-6-luna` | 1 | 795 | 583 | $0.000371 | 4,392 ms |
| 5 | `search_result_grading_Q11` | `gpt-6-luna` | 1 | 778 | 562 | $0.000359 | 4,382 ms |
| 5 | `search_result_grading_Q12` | `gpt-6-luna` | 1 | 785 | 481 | $0.000319 | 3,431 ms |
| 5 | `search_result_grading_Q13` | `gpt-6-luna` | 1 | 792 | 738 | $0.000448 | 5,617 ms |
| 6 | `executive_findings` | `gpt-6.2-sol` | 1 | 2,628 | 377 | $0.010339 | 12,289 ms |
| 6 | `competitor_llm_estimate` | `gpt-6-luna` | 1 | 685 | 2,110 | $0.001123 | 13,485 ms |
