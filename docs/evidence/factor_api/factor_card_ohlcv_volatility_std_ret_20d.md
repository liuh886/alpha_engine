# Factor card — `ohlcv.volatility.std_ret_20d` (v1.0)

Status: **descriptive private sample · `unvalidated_formula` · not alpha
evidence**. Boundary: `research_only=true`, `trade_ready=false`.

## Identity and raw evidence links

| Field | Value / raw link |
| --- | --- |
| Factor ID / version | `ohlcv.volatility.std_ret_20d` / `1.0` |
| Canonical definition owner | `configs/factor_libraries/ohlcv.yaml` (loaded via `src/factors/library.py`) |
| Library SHA-256 | `e7c2e91b33db477d7b435bd2add642a303f9846d0850c6663f3c975147f1c135` |
| Definition implementation hash | `62ce273ab190b76bed0fee82d3ebedb6f0639b609984dbe2192911a92cf999d9` |
| Research receipt | `configs/factor_api/evidence/ohlcv_volatility_std_ret_20d_v1_0_receipt.json` (status `unvalidated_formula`; predictive validation not established) |
| Approval record | `configs/factor_api/approvals/ohlcv_volatility_std_ret_20d_v1_0_approval.json` (audience `owner_private`, private descriptive only) |
| Publication allowlist | `configs/factor_api/publication_allowlist.json` (references ID/version/hash/pool/receipt/audience/deadline/approval; no formula copied) |
| Pool identity | `us_selected_equities_v2` (`configs/research_universes/us_selected_equities_v2.yaml`), 87 symbols, SHA-256 `a80030e3410f38ab29add7da4a93093221f5cbaaa2c5e76c0ed5e854837e435a`; reference QQQ is separate |
| Data contract | `configs/data_contracts/model_data_bundle_v1.yaml` profile `us_selected_ohlcv_factors_v1` (OHLCV only; VWAP-dependent families excluded) |

## What it measures

20-session rolling sample standard deviation (ddof=1) of daily simple adjusted
close returns: expression `Std($close/Ref($close,1)-1,20)` with canonical
definition `minimum_lookback: 21`. It requires **21 consecutive official
exchange sessions** with finite positive adjusted closes (20 daily returns);
missing sessions are **not** forward-filled. Unit is `decimal_return_std`.
Cross-sectional `rank_desc` is descending average rank with ties sharing
average rank and symbols sorted ascending; rows cover all 87 pool members with
declared reasons. Higher volatility ranks first descriptively and carries no
directional quality claim. Coverage reports `total`, `eligible`, `valid` and
excluded counts; publication refuses unexplained missing values or coverage
below the pre-declared `min_coverage_ratio` (0.95).

Evidence status (`unvalidated_formula`), publication authorization
(`owner_private` allowlist + approval), and data freshness are separate fields.

## Local verified samples (real vs synthetic boundary)

| Sample | As-of | Coverage | Key result | Evidence location |
| --- | --- | --- | --- | --- |
| Synthetic 21-session fixture (labelled synthetic; exact US87 pool identity) | 2026-12-21 | total 87 / eligible 87 / valid 87 | MSFT `0.097934297244` rank 1; NVDA and GOOGL tie `0.010083664999` rank 2.5; AAPL rank 4; constant symbols `0.0` tie average rank 46.5 | `tests/fixtures/factor_api/synthetic_volatility_volume_us_pool.json`; `tests/test_factor_api_core.py`; snapshot id `ohlcv.volatility.std_ret_20d__1.0__us_selected_equities_v2__2026-12-21__ed0b96cf8e35` (local private store) |
| Governed local US87 slice (real governed market evidence; observation-cutoff PIT only; `pit_certified=false`) | 2026-11-19 | total 87 / eligible 86 / valid 86 / excluded `not_applicable` 1 | AAPL `0.017302441535` rank 80; MSFT `0.023608967206` rank 70; published as historical backfill, latest pointer kept 2026-12-21 (`kept_newer`) | snapshot id `ohlcv.volatility.std_ret_20d__1.0__us_selected_equities_v2__2026-11-19__dbb71361fcad` |

## Failure samples (raw evidence in tests)

| Failure | Expected fail-closed result | Test |
| --- | --- | --- |
| Missing close/session in the 21-session window | row `missing_data`, no forward fill; coverage falls | `test_new_factors_use_same_missing_history_and_no_forward_fill_rules` |
| Shorter than 21-session history / suspended / not listed / not applicable | distinct row reasons; excluded from eligible or coverage as specified | same test |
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
