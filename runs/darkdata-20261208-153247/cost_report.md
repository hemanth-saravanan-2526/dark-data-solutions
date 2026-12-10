# Run LLM Cost Report — `darkdata-20261208-153247`

- **Models Used:** `gpt-6.2-sol + gpt-6-luna`
- **Base Model Pricing:** `gpt-6.2-sol` (Input: $2.00/1M · Cached: $0.10/1M · Cache Write: $2.50/1M · Output: $10.00/1M · >272,000 input tier: 2x in / 1.5x out)
- **Run Status:** `completed`
- **Sampled Products:** `25`
- **Generated At:** `2026-12-08T10:28:09.537788+00:00`
- **Total Run LLM Cost:** **$0.109311 USD**

## 6-Step Cost Breakdown

| Step | Stage Name | LLM Calls | Uncached Input | Cached Input | Cache Write | Output (incl. Reasoning) | Input Cost | Cached Cost | Cache Write Cost | Output Cost | Step Total (USD) | Share |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | Smart Sampling | 0 | 0 | 0 | 0 | 0 (0 rsn) | $0.000000 | $0.000000 | $0.000000 | $0.000000 | **$0.000000** | 0.0% |
| 2 | Deep Page Read | 1 | 3 | 0 | 11,220 | 2,707 (649 rsn) | $0.000006 | $0.000000 | $0.028050 | $0.027070 | **$0.055126** | 50.4% |
| 3 | Dark Data Detection | 1 | 3 | 0 | 1,823 | 643 (0 rsn) | $0.000006 | $0.000000 | $0.004557 | $0.006430 | **$0.010993** | 10.1% |
| 4 | Enrichment | 7 | 21 | 0 | 17,705 | 22,231 (6,224 rsn) | $0.000002 | $0.000000 | $0.002213 | $0.011116 | **$0.013331** | 12.2% |
| 5 | Search Stress Test | 14 | 10,047 | 0 | 1,400 | 9,445 (2,604 rsn) | $0.001010 | $0.000000 | $0.003500 | $0.015229 | **$0.019740** | 18.1% |
| 6 | Impact Report | 1 | 3 | 0 | 2,694 | 338 (0 rsn) | $0.000006 | $0.000000 | $0.006735 | $0.003380 | **$0.010121** | 9.3% |
| **Total** | **Full Run** | **24** | **10,077** | **0** | **34,842** | **35,364 (9,477 rsn)** | **$0.001030** | **$0.000000** | **$0.045056** | **$0.063225** | **$0.109311** | **100.0%** |

- **Avg Cost / LLM Call:** $0.004555 USD
- **Avg Cost / Sampled Product:** $0.004372 USD
- **Total LLM API Latency:** 283,160 ms

## Operation-Level Breakdown

| Step | Operation | Model | Calls | Prompt Tokens | Completion Tokens | Total Cost (USD) | Latency |
|---:|---|---|---:|---:|---:|---:|---:|
| 2 | `rule_synthesis` | `gpt-6.2-sol` | 1 | 11,223 | 2,707 | $0.055126 | 53,304 ms |
| 3 | `schema_discovery` | `gpt-6.2-sol` | 1 | 1,826 | 643 | $0.010993 | 13,592 ms |
| 4 | `product_audit_enrich_batch_1` | `gpt-6-luna` | 1 | 2,685 | 3,196 | $0.001934 | 18,211 ms |
| 4 | `product_audit_enrich_batch_2` | `gpt-6-luna` | 1 | 2,650 | 3,351 | $0.002007 | 19,092 ms |
| 4 | `product_audit_enrich_batch_3` | `gpt-6-luna` | 1 | 2,626 | 3,573 | $0.002115 | 20,594 ms |
| 4 | `product_audit_enrich_batch_4` | `gpt-6-luna` | 1 | 2,633 | 3,578 | $0.002118 | 23,069 ms |
| 4 | `product_audit_enrich_batch_5` | `gpt-6-luna` | 1 | 2,681 | 2,996 | $0.001833 | 16,154 ms |
| 4 | `product_audit_enrich_batch_6` | `gpt-6-luna` | 1 | 2,702 | 4,466 | $0.002571 | 23,005 ms |
| 4 | `product_audit_enrich_batch_7` | `gpt-6-luna` | 1 | 1,749 | 1,071 | $0.000754 | 7,488 ms |
| 5 | `search_query_generation` | `gpt-6.2-sol` | 1 | 1,403 | 1,106 | $0.014566 | 16,404 ms |
| 5 | `search_result_grading_Q1` | `gpt-6-luna` | 1 | 739 | 565 | $0.000356 | 4,725 ms |
| 5 | `search_result_grading_Q2` | `gpt-6-luna` | 1 | 727 | 601 | $0.000373 | 4,202 ms |
| 5 | `search_result_grading_Q3` | `gpt-6-luna` | 1 | 753 | 477 | $0.000314 | 3,909 ms |
| 5 | `search_result_grading_Q4` | `gpt-6-luna` | 1 | 787 | 467 | $0.000312 | 3,524 ms |
| 5 | `search_result_grading_Q5` | `gpt-6-luna` | 1 | 783 | 502 | $0.000329 | 3,907 ms |
| 5 | `search_result_grading_Q6` | `gpt-6-luna` | 1 | 763 | 783 | $0.000468 | 5,697 ms |
| 5 | `search_result_grading_Q7` | `gpt-6-luna` | 1 | 843 | 632 | $0.000400 | 4,962 ms |
| 5 | `search_result_grading_Q8` | `gpt-6-luna` | 1 | 736 | 689 | $0.000418 | 5,129 ms |
| 5 | `search_result_grading_Q9` | `gpt-6-luna` | 1 | 766 | 1,001 | $0.000577 | 7,929 ms |
| 5 | `search_result_grading_Q10` | `gpt-6-luna` | 1 | 777 | 611 | $0.000383 | 4,673 ms |
| 5 | `search_result_grading_Q11` | `gpt-6-luna` | 1 | 829 | 645 | $0.000405 | 5,008 ms |
| 5 | `search_result_grading_Q12` | `gpt-6-luna` | 1 | 795 | 724 | $0.000441 | 5,358 ms |
| 5 | `search_result_grading_Q13` | `gpt-6-luna` | 1 | 746 | 642 | $0.000396 | 4,989 ms |
| 6 | `executive_findings` | `gpt-6.2-sol` | 1 | 2,697 | 338 | $0.010121 | 8,235 ms |
