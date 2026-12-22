# Factor card — `ohlcv.liquidity.volume_vs_ma_20d` (v1.0)

Status: **descriptive private sample · `unvalidated_formula` · not alpha
evidence**. Boundary: `research_only=true`, `trade_ready=false`.

## Identity and raw evidence links

| Field | Value / raw link |
| --- | --- |
| Factor ID / version | `ohlcv.liquidity.volume_vs_ma_20d` / `1.0` |
| Canonical definition owner | `configs/factor_libraries/ohlcv.yaml` (loaded via `src/factors/library.py`) |
| Library SHA-256 | `e7c2e91b33db477d7b435bd2add642a303f9846d0850c6663f3c975147f1c135` |
| Definition implementation hash | `db0144914d27d3afe39c90fb8cceb6d4604c4cde56d5b35b7a1c3edbda7fe8e8` |
| Research receipt | `configs/factor_api/evidence/ohlcv_liquidity_volume_vs_ma_20d_v1_0_receipt.json` (status `unvalidated_formula`; predictive validation not established) |
| Approval record | `configs/factor_api/approvals/ohlcv_liquidity_volume_vs_ma_20d_v1_0_approval.json` (audience `owner_private`, private descriptive only) |
| Publication allowlist | `configs/factor_api/publication_allowlist.json` (references ID/version/hash/pool/receipt/audience/deadline/approval; no formula copied) |
| Pool identity | `us_selected_equities_v2` (`configs/research_universes/us_selected_equities_v2.yaml`), 87 symbols, SHA-256 `a80030e3410f38ab29add7da4a93093221f5cbaaa2c5e76c0ed5e854837e435a`; reference QQQ is separate |
| Data contract | `configs/data_contracts/model_data_bundle_v1.yaml` profile `us_selected_ohlcv_factors_v1` (OHLCV only; VWAP-dependent families excluded) |

## What it measures

20-session relative-volume shock: latest volume divided by the arithmetic mean
of volume over the latest 20 official exchange sessions, minus 1 (expression
`$volume/Mean($volume,20)-1`; canonical `minimum_lookback: 20`). It requires
**20 consecutive sessions** with finite positive volumes; zero, negative or
missing volume is treated as `missing_data` and is never forward-filled. Unit
is `decimal_ratio_delta` (`0.0` = latest volume equals its 20-session mean).
Cross-sectional `rank_desc` is descending average rank with ties sharing
average rank and symbols sorted ascending; rows cover all 87 pool members with
declared reasons. Higher relative volume ranks first descriptively and carries
no alpha claim. Publication refuses unexplained missing values or coverage
below `min_coverage_ratio` (0.95).

Evidence status (`unvalidated_formula`), publication authorization
(`owner_private` allowlist + approval), and data freshness are separate fields.

## Local verified samples (real vs synthetic boundary)

| Sample | As-of | Coverage | Key result | Evidence location |
| --- | --- | --- | --- | --- |
| Synthetic 20-session volume fixture (labelled synthetic; exact US87 pool identity) | 2026-12-21 | total 87 / eligible 87 / valid 87 | MSFT `0.904761904762` rank 1; AAPL `0.463414634146` rank 2; NVDA/GOOGL tie `0.188118811881` rank 3.5; AMZN `-0.487179487179` rank 87; constant symbols `0.0` tie average rank 45.5 | `tests/fixtures/factor_api/synthetic_volatility_volume_us_pool.json`; `tests/test_factor_api_core.py`; snapshot id `ohlcv.liquidity.volume_vs_ma_20d__1.0__us_selected_equities_v2__2026-12-21__907154770630` (local private store) |
| Governed local US87 slice (real governed market evidence; observation-cutoff PIT only; `pit_certified=false`) | 2026-11-19 | total 87 / eligible 86 / valid 86 / excluded `not_applicable` 1 | AAPL `-0.142435920214` rank 53; MSFT `0.035970197141` rank 26; published as historical backfill, latest pointer kept 2026-12-21 (`kept_newer`) | snapshot id `ohlcv.liquidity.volume_vs_ma_20d__1.0__us_selected_equities_v2__2026-11-19__5610b8e9b722` |

## Failure samples (raw evidence in tests)

| Failure | Expected fail-closed result | Test |
| --- | --- | --- |
| Zero or missing volume in the 20-session window | row `missing_data`, no forward fill; coverage falls | `test_new_factors_use_same_missing_history_and_no_forward_fill_rules` |
| Shorter than 20-session history / suspended / not listed / not applicable | distinct row reasons; excluded from eligible or coverage as specified | same test |
| Coverage below 0.95 | publication blocked; failure receipt written; prior pointer unchanged | `test_coverage_below_threshold_blocks_publication_and_keeps_pointer` |
| Same-day changed payload without correction reason | publication blocked (`correction_reason_required…`) | `test_publish_idempotency_newer_day_and_concurrent_stale_task_no_rollback` |
| Pointer digest corrupt / missing | `503 integrity_error`, no rows, no fallback | `test_http_integrity_failure_never_degrades_and_recovers` |
| Stale snapshot | `503 stale` with dates, no values unless `allow_stale=true` | `test_http_freshness_deadline_cross_weekend_stale_and_allow_stale` |
| Revoked token/audience | `403` before any store read | `test_http_rate_limit_and_immediate_revocation_before_store_read` |

## Predictive validation status

`src/research/factor_validation.py` supplies the validation report surface and
always reports `auto_promotion_allowed=False`. No predictive or economic
validation is claimed for this sample; the canonical definition status remains
`unvalidated_formula`, and `deploy/factor_api/auth_policy.example.json` only
lists it for the private descriptive `owner_private` channel.
