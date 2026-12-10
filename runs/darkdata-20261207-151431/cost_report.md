# Run LLM Cost Report — `darkdata-20261207-151431`

- **Models Used:** `gpt-6.2-sol + gpt-6-luna`
- **Base Model Pricing:** `gpt-6-luna` (Input: $0.10/1M · Cached: $0.01/1M · Cache Write: $0.12/1M · Output: $0.50/1M · >272,000 input tier: 2x in / 1.5x out)
- **Run Status:** `completed`
- **Sampled Products:** `25`
- **Generated At:** `2026-12-07T10:18:44.537071+00:00`
- **Total Run LLM Cost:** **$0.328302 USD**

## 6-Step Cost Breakdown

| Step | Stage Name | LLM Calls | Uncached Input | Cached Input | Cache Write | Output (incl. Reasoning) | Input Cost | Cached Cost | Cache Write Cost | Output Cost | Step Total (USD) | Share |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | Smart Sampling | 0 | 0 | 0 | 0 | 0 (0 rsn) | $0.000000 | $0.000000 | $0.000000 | $0.000000 | **$0.000000** | 0.0% |
| 2 | Deep Page Read | 1 | 3 | 0 | 11,220 | 2,030 (462 rsn) | $0.000006 | $0.000000 | $0.028050 | $0.020300 | **$0.048356** | 14.7% |
| 3 | Dark Data Detection | 1 | 3 | 0 | 1,835 | 659 (0 rsn) | $0.000006 | $0.000000 | $0.004588 | $0.006590 | **$0.011184** | 3.4% |
| 4 | Enrichment | 7 | 21 | 0 | 17,591 | 23,381 (7,193 rsn) | $0.000002 | $0.000000 | $0.002199 | $0.011690 | **$0.013891** | 4.2% |
| 5 | Search Stress Test | 14 | 9,904 | 0 | 1,363 | 9,200 (2,644 rsn) | $0.000996 | $0.000000 | $0.003407 | $0.013986 | **$0.018390** | 5.6% |
| 6 | Impact Report | 7 | 55,125 | 0 | 10,275 | 3,762 (1,974 rsn) | $0.105599 | $0.000000 | $0.018795 | $0.022087 | **$0.236482** | 72.0% |
| **Total** | **Full Run** | **30** | **65,056** | **0** | **42,284** | **39,032 (12,273 rsn)** | **$0.106609** | **$0.000000** | **$0.057039** | **$0.074654** | **$0.328302** | **100.0%** |

- **Avg Cost / LLM Call:** $0.010943 USD
- **Avg Cost / Sampled Product:** $0.013132 USD
- **Total LLM API Latency:** 340,813 ms

## Pricing & Telemetry Notices

- **9 live web search call(s)** billed at $10.00/1k calls ($0.090000 USD total tool fee, included in Step/Total USD above).

## Operation-Level Breakdown

| Step | Operation | Model | Calls | Prompt Tokens | Completion Tokens | Total Cost (USD) | Latency |
|---:|---|---|---:|---:|---:|---:|---:|
| 2 | `rule_synthesis` | `gpt-6.2-sol` | 1 | 11,223 | 2,030 | $0.048356 | 33,534 ms |
| 3 | `schema_discovery` | `gpt-6.2-sol` | 1 | 1,838 | 659 | $0.011184 | 17,667 ms |
| 4 | `product_audit_enrich_batch_1` | `gpt-6-luna` | 1 | 2,619 | 3,411 | $0.002033 | 18,361 ms |
| 4 | `product_audit_enrich_batch_2` | `gpt-6-luna` | 1 | 2,611 | 3,406 | $0.002029 | 18,924 ms |
| 4 | `product_audit_enrich_batch_3` | `gpt-6-luna` | 1 | 2,591 | 3,380 | $0.002014 | 18,955 ms |
| 4 | `product_audit_enrich_batch_4` | `gpt-6-luna` | 1 | 2,594 | 4,214 | $0.002431 | 24,188 ms |
| 4 | `product_audit_enrich_batch_5` | `gpt-6-luna` | 1 | 2,704 | 4,586 | $0.002631 | 23,381 ms |
| 4 | `product_audit_enrich_batch_6` | `gpt-6-luna` | 1 | 2,694 | 3,344 | $0.002009 | 17,852 ms |
| 4 | `product_audit_enrich_batch_7` | `gpt-6-luna` | 1 | 1,799 | 1,040 | $0.000745 | 6,323 ms |
| 5 | `search_query_generation` | `gpt-6.2-sol` | 1 | 1,366 | 988 | $0.013293 | 12,178 ms |
| 5 | `search_result_grading_Q1` | `gpt-6-luna` | 1 | 732 | 488 | $0.000317 | 3,384 ms |
| 5 | `search_result_grading_Q2` | `gpt-6-luna` | 1 | 765 | 507 | $0.000330 | 3,277 ms |
| 5 | `search_result_grading_Q3` | `gpt-6-luna` | 1 | 712 | 530 | $0.000336 | 3,724 ms |
| 5 | `search_result_grading_Q4` | `gpt-6-luna` | 1 | 774 | 448 | $0.000301 | 2,951 ms |
| 5 | `search_result_grading_Q5` | `gpt-6-luna` | 1 | 772 | 430 | $0.000292 | 2,708 ms |
| 5 | `search_result_grading_Q6` | `gpt-6-luna` | 1 | 761 | 939 | $0.000546 | 6,179 ms |
| 5 | `search_result_grading_Q7` | `gpt-6-luna` | 1 | 786 | 950 | $0.000554 | 6,128 ms |
| 5 | `search_result_grading_Q8` | `gpt-6-luna` | 1 | 755 | 614 | $0.000382 | 4,039 ms |
| 5 | `search_result_grading_Q9` | `gpt-6-luna` | 1 | 756 | 705 | $0.000428 | 4,498 ms |
| 5 | `search_result_grading_Q10` | `gpt-6-luna` | 1 | 778 | 740 | $0.000448 | 4,869 ms |
| 5 | `search_result_grading_Q11` | `gpt-6-luna` | 1 | 787 | 491 | $0.000324 | 3,258 ms |
| 5 | `search_result_grading_Q12` | `gpt-6-luna` | 1 | 750 | 673 | $0.000411 | 4,347 ms |
| 5 | `search_result_grading_Q13` | `gpt-6-luna` | 1 | 773 | 697 | $0.000426 | 4,378 ms |
| 6 | `executive_findings` | `gpt-6.2-sol` | 1 | 2,777 | 380 | $0.010741 | 7,571 ms |
| 6 | `competitor_discovery` | `gpt-6.2-sol` | 1 | 57,273 | 1,747 | $0.224316 | 73,263 ms |
| 6 | `competitor_filter_check` | `gpt-6-luna` | 5 | 5,350 | 1,635 | $0.001425 | 14,876 ms |
