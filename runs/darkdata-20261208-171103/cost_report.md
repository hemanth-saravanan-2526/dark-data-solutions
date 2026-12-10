# Run LLM Cost Report — `darkdata-20261208-171103`

- **Models Used:** `gpt-6.2-sol + gpt-6-luna`
- **Base Model Pricing:** `gpt-6-luna` (Input: $0.10/1M · Cached: $0.01/1M · Cache Write: $0.12/1M · Output: $0.50/1M · >272,000 input tier: 2x in / 1.5x out)
- **Run Status:** `completed`
- **Sampled Products:** `25`
- **Generated At:** `2026-12-08T11:56:34.232204+00:00`
- **Total Run LLM Cost:** **$0.070278 USD**

## 6-Step Cost Breakdown

| Step | Stage Name | LLM Calls | Uncached Input | Cached Input | Cache Write | Output (incl. Reasoning) | Input Cost | Cached Cost | Cache Write Cost | Output Cost | Step Total (USD) | Share |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | Smart Sampling | 0 | 0 | 0 | 0 | 0 (0 rsn) | $0.000000 | $0.000000 | $0.000000 | $0.000000 | **$0.000000** | 0.0% |
| 2 | Deep Page Read | 1 | 3 | 7,963 | 0 | 1,935 (345 rsn) | $0.000006 | $0.000796 | $0.000000 | $0.019350 | **$0.020152** | 28.7% |
| 3 | Dark Data Detection | 1 | 3 | 1,692 | 0 | 741 (0 rsn) | $0.000006 | $0.000169 | $0.000000 | $0.007410 | **$0.007585** | 10.8% |
| 4 | Enrichment | 7 | 21 | 0 | 16,954 | 20,788 (6,799 rsn) | $0.000002 | $0.000000 | $0.002119 | $0.010394 | **$0.012515** | 17.8% |
| 5 | Search Stress Test | 14 | 9,170 | 0 | 1,265 | 9,279 (2,525 rsn) | $0.000923 | $0.000000 | $0.003162 | $0.014377 | **$0.018462** | 26.3% |
| 6 | Impact Report | 2 | 727 | 0 | 2,612 | 1,854 (521 rsn) | $0.000078 | $0.000000 | $0.006530 | $0.004955 | **$0.011563** | 16.4% |
| **Total** | **Full Run** | **25** | **9,924** | **9,655** | **20,831** | **34,597 (10,190 rsn)** | **$0.001015** | **$0.000965** | **$0.011812** | **$0.056486** | **$0.070278** | **100.0%** |

- **Avg Cost / LLM Call:** $0.002811 USD
- **Avg Cost / Sampled Product:** $0.002811 USD
- **Total LLM API Latency:** 287,645 ms

## Operation-Level Breakdown

| Step | Operation | Model | Calls | Prompt Tokens | Completion Tokens | Total Cost (USD) | Latency |
|---:|---|---|---:|---:|---:|---:|---:|
| 2 | `rule_synthesis` | `gpt-6.2-sol` | 1 | 7,966 | 1,935 | $0.020152 | 47,791 ms |
| 3 | `schema_discovery` | `gpt-6.2-sol` | 1 | 1,695 | 741 | $0.007585 | 21,397 ms |
| 4 | `product_audit_enrich_batch_1` | `gpt-6-luna` | 1 | 2,513 | 3,439 | $0.002034 | 19,722 ms |
| 4 | `product_audit_enrich_batch_2` | `gpt-6-luna` | 1 | 2,542 | 3,860 | $0.002248 | 23,163 ms |
| 4 | `product_audit_enrich_batch_3` | `gpt-6-luna` | 1 | 2,584 | 3,261 | $0.001953 | 19,134 ms |
| 4 | `product_audit_enrich_batch_4` | `gpt-6-luna` | 1 | 2,548 | 2,940 | $0.001788 | 16,993 ms |
| 4 | `product_audit_enrich_batch_5` | `gpt-6-luna` | 1 | 2,434 | 2,880 | $0.001744 | 15,890 ms |
| 4 | `product_audit_enrich_batch_6` | `gpt-6-luna` | 1 | 2,460 | 2,813 | $0.001714 | 15,029 ms |
| 4 | `product_audit_enrich_batch_7` | `gpt-6-luna` | 1 | 1,894 | 1,595 | $0.001034 | 10,286 ms |
| 5 | `search_query_generation` | `gpt-6.2-sol` | 1 | 1,268 | 1,025 | $0.013418 | 17,217 ms |
| 5 | `search_result_grading_Q1` | `gpt-6-luna` | 1 | 729 | 484 | $0.000315 | 4,261 ms |
| 5 | `search_result_grading_Q2` | `gpt-6-luna` | 1 | 664 | 619 | $0.000376 | 5,011 ms |
| 5 | `search_result_grading_Q3` | `gpt-6-luna` | 1 | 787 | 646 | $0.000402 | 4,420 ms |
| 5 | `search_result_grading_Q4` | `gpt-6-luna` | 1 | 632 | 602 | $0.000364 | 4,930 ms |
| 5 | `search_result_grading_Q5` | `gpt-6-luna` | 1 | 715 | 578 | $0.000360 | 4,362 ms |
| 5 | `search_result_grading_Q6` | `gpt-6-luna` | 1 | 688 | 554 | $0.000346 | 3,931 ms |
| 5 | `search_result_grading_Q7` | `gpt-6-luna` | 1 | 687 | 811 | $0.000474 | 5,652 ms |
| 5 | `search_result_grading_Q8` | `gpt-6-luna` | 1 | 730 | 712 | $0.000429 | 5,146 ms |
| 5 | `search_result_grading_Q9` | `gpt-6-luna` | 1 | 696 | 651 | $0.000395 | 5,227 ms |
| 5 | `search_result_grading_Q10` | `gpt-6-luna` | 1 | 746 | 690 | $0.000420 | 4,912 ms |
| 5 | `search_result_grading_Q11` | `gpt-6-luna` | 1 | 690 | 594 | $0.000366 | 4,461 ms |
| 5 | `search_result_grading_Q12` | `gpt-6-luna` | 1 | 666 | 632 | $0.000383 | 4,388 ms |
| 5 | `search_result_grading_Q13` | `gpt-6-luna` | 1 | 737 | 681 | $0.000414 | 4,455 ms |
| 6 | `executive_findings` | `gpt-6.2-sol` | 1 | 2,615 | 424 | $0.010776 | 11,226 ms |
| 6 | `competitor_llm_estimate` | `gpt-6-luna` | 1 | 724 | 1,430 | $0.000787 | 8,641 ms |
