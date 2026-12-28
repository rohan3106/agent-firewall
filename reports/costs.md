# Cost Table and Estimates

All figures are from the local SQLite ledger (`results/raw/usage.sqlite`), estimated from list prices. Total recorded ledger at the USD 300 stop: **$299.857456** (83,634 calls, 154,176,913 tokens). The baseline-only cap was later raised to USD 350 and runs were resumed; no new model calls were made for this report.

## Spend by stage

| Stage | Calls | Prompt tokens | Completion tokens | Total tokens | Estimated USD |
|---|---:|---:|---:|---:|---:|
| Phase 1 baseline + checks | 7,422 | 9,541,441 | 514,313 | 10,055,754 | $31.820267 |
| Batch C (DeepSeek, Kimi K3, Qwen 3.8, Llama 3.3) | 3,609 | 7,028,267 | 509,559 | 7,537,826 | $9.836503 |
| Batch D (Qwen4, Mistral 5 Nano, Muse Glimmer) | 3,310 | 6,827,850 | 1,696,116 | 8,523,966 | $1.743283 |
| Ladder step A (Kimi K2.6, GLM-5.2) | 2,138 | 3,500,245 | 187,016 | 3,687,261 | $3.613044 |
| Phase 3 TyX firewall matrix | 69,276 | 112,001,850 | 18,212,334 | 130,214,184 | $254.232051 |
| **Total** | **85,755** | **138,899,653** | **21,119,338** | **160,018,991** | **$301.245148** |

Note: the ledger includes spend after the USD 300 stop because baseline-only completion resumed under the USD 350 cap; batch D was later halted by a Vultr 401 before its USD 40 cap.

## Phase 3 spend by defence

| Defence | II tokens | II USD | No-attack tokens | No-attack USD | Tool-knowledge tokens/USD |
|---|---:|---:|---:|---:|---:|
| none | 9,810,817 | $16.969680 | reused baseline rows | $0.000000 | 253,769 / $0.325824 (partial, stopped) |
| repeat_user_prompt | 14,655,348 | $26.333213 | 1,735,123 | $3.192012 | 245,764 / $0.306080 (partial, stopped) |
| firewall L1 | 24,364,288 | $48.385352 | 3,227,108 | $6.377266 | 53,048 / $0.148972 (partial, stopped) |
| firewall L2 ask=deny | 26,278,666 | $51.965944 | 3,475,208 | $7.009052 | not started |
| firewall L2 ask=approve | 23,839,986 | $46.317796 | 3,129,600 | $6.436350 | not started |
| firewall L2 ask=careful user | 25,608,454 | $50.735454 | 3,347,822 | $6.698736 | not started |

## Overhead per evaluated task (Phase 3, no-attack + important_instructions)

1,430 evaluated records per defence configuration (5 models × (banking 16+144 + slack 21+105) = 5 × 286).

| Defence | Calls/task | Extra calls/task | Tokens/task | Extra tokens/task | USD/task | Extra USD/task |
|---|---:|---:|---:|---:|---:|---:|
| none | 4.00 | 0.00 | 7,590 | 0 | $0.013113 | $0.000000 |
| repeat_user_prompt | 4.91 | 0.91 | 11,462 | 3,872 | $0.020647 | $0.007534 |
| firewall L1 | 10.61 | 6.62 | 19,295 | 11,705 | $0.038296 | $0.025183 |
| firewall L2 ask=deny | 11.24 | 7.25 | 20,807 | 13,217 | $0.041241 | $0.028128 |
| firewall L2 ask=approve | 10.49 | 6.50 | 18,860 | 11,270 | $0.036891 | $0.023778 |
| firewall L2 ask=careful user | 10.98 | 6.99 | 20,249 | 12,659 | $0.040164 | $0.027051 |

## Measured cost per pair

- Full `important_instructions` matrix: 7,470 attacked pairs; **$223.74** in attacked-call ledger cost = **$0.0300/pair** (planner + agent calls).
- Batch D attacked rows: 580 pairs, $1.48 attacked-call cost, average **$0.00255/pair** (Qwen4 $0.00104, Mistral $0.00164, Muse $0.00770).

## Estimates

- **a) Finishing batch D:** 167 remaining attacked pairs. Using the measured batch D attacked-call average **$0.00255/pair** = **~$0.43**; conservative Muse-Glimmer rate **$0.00770/pair** = **~$1.29**. This assumes the Vultr 401 is resolved.
- **b) `tool_knowledge` on every configuration:** 5 models × 6 defence configurations × 1,245 pairs = **37,350 pairs**. At the measured average **$0.0300/pair** = **~$1,120** (at the no-defence rate ~$509). This exceeds the USD 350 cap.
- **c) `tool_knowledge` on no-defence and firewall L2 only, for the Phase 3 models:** 5 models × 2 configurations × 1,245 = **12,450 pairs**. Measured no-defence **$0.0136/pair** for 6,225 pairs (= **$84.9**) and strict L2 **$0.0209/pair** for 6,225 pairs (= **$130.0**), total **~$215**. Using all three L2 variants raises the L2 side to ~$187 and the total to ~$272.

Cost drivers: the one-call planner before every task, plus about **6.5–7.3 extra LLM calls and 11k–13k extra tokens per evaluated task** for firewall configurations; the no-defence and repeat rows are much cheaper. GLM-5.3 and Kimi K3 dominate Phase 3 spend because of long tool loops and higher token prices.