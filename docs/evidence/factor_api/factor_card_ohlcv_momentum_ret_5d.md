# Factor card — `ohlcv.momentum.ret_5d` (v1.0)

Status: **descriptive private sample · `unvalidated_formula` · not alpha
evidence**. Boundary: `research_only=true`, `trade_ready=false`.

## Identity and raw evidence links

| Field | Value / raw link |
| --- | --- |
| Factor ID / version | `ohlcv.momentum.ret_5d` / `1.0` |
| Canonical definition owner | `configs/factor_libraries/ohlcv.yaml` (loaded via `src/factors/library.py`) |
| Library SHA-256 | `e7c2e91b33db477d7b435bd2add642a303f9846d0850c6663f3c975147f1c135` |
| Definition implementation hash | `1175cef28866deff3df24dc9e764d385893ecb17ad522f06bc1b0345c5fa09b1` |
| Research receipt | `configs/factor_api/evidence/ohlcv_momentum_ret_5d_v1_0_receipt.json` (status `unvalidated_formula`; predictive validation not established) |
| Approval record | `configs/factor_api/approvals/ohlcv_momentum_ret_5d_v1_0_approval.json` (audience `owner_private`, private descriptive only) |
| Publication allowlist | `configs/factor_api/publication_allowlist.json` (no formula copied; references ID/version/hash/pool/receipt/audience/deadline/approval) |
| Pool identity | `us_selected_equities_v2` (`configs/research_universes/us_selected_equities_v2.yaml`), 87 symbols, SHA-256 `a80030e3410f38ab29add7da4a93093221f5cbaaa2c5e76c0ed5e854837e435a`; references (QQQ) separate |
| Data contract | `configs/data_contracts/model_data_bundle_v1.yaml` profile `us_selected_ohlcv_factors_v1` (OHLCV only; VWAP-dependent families excluded); readiness bundle components verified in `data/research/model_data_bundle_v1/model-data-bundle.json` |
| Second factor reuse sample | `ohlcv.momentum.ret_3d` v1.0 in the same allowlist/routes (only allowlist reference + snapshot differ) |

## What it measures

5-session close-to-close momentum: adjusted close at market-calendar session
`t` divided by adjusted close at `t-5`, minus 1 (`decimal_return`). It requires
**six consecutive official exchange sessions** with finite positive adjusted
closes; missing sessions are **not** forward-filled. Cross-sectional
`rank_desc` is descending average rank with ties sharing average rank and
symbols sorted ascending; rows cover every pool member with a declared reason
(`not_listed`, `suspended`, `insufficient_history`, `missing_data`,
`not_applicable`). Coverage reports `total`, `eligible`, `valid` and excluded
counts. Publication refuses unexplained missing values or coverage below the
pre-declared `min_coverage_ratio` (0.95).

Evidence status (`unvalidated_formula`), publication authorization
(`owner_private` allowlist + approval), and data freshness (`fresh`/`stale`
computed at request time from the static schedule + deadline) are separate
fields. Values returned by the API do not imply factor effectiveness.

## Local verified samples (real vs synthetic boundary)

| Sample | As-of | Coverage | Key result | Evidence location |
| --- | --- | --- | --- | --- |
| Synthetic six-session fixture (labelled synthetic; exact US87 pool identity) | 2026-12-21 | total 87 / eligible 87 / valid 87 | AAPL closes 100 → 102.5 ⇒ value `0.025`, `rank_desc=2`; single-symbol response equals full-pool row/rank | `tests/fixtures/factor_api/synthetic_ret5d_us_pool.json`; `tests/test_factor_api_core.py`; snapshot id `ohlcv.momentum.ret_5d__1.0__us_selected_equities_v2__2026-12-21__153d2f522cb3` (local private store) |
| Governed local US87 slice (real governed market evidence; observation-cutoff PIT only; `pit_certified=false`) | 2026-11-19 | total 87 / eligible 86 / valid 86 / excluded `not_applicable` 1 | Published as historical backfill; latest pointer remained 2026-12-21 (`kept_newer`); snapshot readable by id | snapshot id `ohlcv.momentum.ret_5d__1.0__us_selected_equities_v2__2026-11-19__b7b04e0eadd5`; command in runbook |

The governed snapshot is **stale** relative to 2026-12-22 expected session
2026-12-21; `latest` would return `503 stale` unless explicitly
`allow_stale=true`, and no data is fabricated for missing sessions.

## Failure samples (raw evidence in tests)

| Failure | Expected fail-closed result | Test |
| --- | --- | --- |
| Missing bar/session for a symbol | row `missing_data`, no forward fill; coverage falls | `test_computation_classifies_missing_suspension_history_and_never_forward_fills` |
| Shorter-than-6-session history / not listed / suspended / not applicable | distinct row reasons; excluded from eligible or coverage accounting as specified | same test + `test_governed_slice_plumbing_maps_lifecycle_and_locks_inputs` |
| Coverage below 0.95 | publication blocked, failure receipt written, prior latest pointer unchanged | `test_coverage_below_threshold_blocks_publication_and_keeps_pointer` |
| Same-day changed data without correction reason | publication blocked (`correction_reason_required…`) | `test_publish_idempotency_newer_day_and_concurrent_stale_task_no_rollback` |
| Same-day correction with reason | new revision, old snapshot and timestamps retained, history `known_at` filtered | `test_same_day_correction_creates_revision_and_keeps_old_snapshot` |
| Pointer target digest corrupt / missing | `503 integrity_error`, no rows, no fallback; restored bytes recover | `test_http_integrity_failure_never_degrades_and_recovers` |
| Stale snapshot request | `503 stale` with `as_of`/`expected_session`/`deadline_utc`, no values | `test_http_freshness_deadline_cross_weekend_stale_and_allow_stale` |
| Revoked token/audience | `403` before any store read | `test_http_rate_limit_and_immediate_revocation_before_store_read` |
| Vocabulary/veto memo missing provenance or wrong date | Group B closed; Group A unaffected; no filename auto-pick | `test_daily_brief_and_shadow_governance.py` |
| US x1.3 old provider-calendar mismatch | old grid due 2026-12-16 rejected 12-07; fixed XNYS grid due 12-07 accepts it without loosening bounds | `test_us_x1_3_calendar_anchor.py` |

## Predictive validation status

`src/research/factor_validation.py` implements the required report surface:
phased Rank IC/ICIR/yearly stability, quantile spread/monotonicity, turnover,
coverage, sector/size/momentum exposures (when metadata supplied), net
increment over equal-weight pool and simple momentum, cost stress,
date-block bootstrap intervals, BH FDR, PSR/DSR with raw vs effective trial
counts, PBO/CSCV and CPCV applicability, and explicit `insufficient_sample`
handling. `auto_promotion_allowed` is always `False`; no factor here has
predictive evidence.

## US x1.3 execution-semantics note

`configs/models/us_x1_3.yaml` declares `execution_time:
same_adjusted_close_research_mark` while the live current-target payload declares
`execution_time: next_eligible_open` (`src/research/ranker_current_target.py`).
The frozen paired reconciliation experiment
(`configs/research_experiments/us_x1_3_execution_timing_reconciliation_20261222.yaml`,
`src/research/us_x1_3_execution_reconciliation.py`) keeps the historical
evidence unchanged and compares the two arms on the same sample, weights,
turnover and 20 bps cost. Local run (30 usable periods; 39 skipped for
unlisted/missing prices without imputation): close arm reconciled with retained
formal period returns (max abs difference `1.89e-8`); mean per-period
next-open-minus-close difference `+0.0027556` (t≈0.486, positive share 60%),
by-year 2025 `+0.00439`, 2026 `+0.00112`. Static US87 survivorship bias and
observation-cutoff-only PIT limitations are disclosed; adding knowledge-time
fields today cannot retroactively certify historical PIT. No history, model,
pool, cost or benchmark was changed.

## Reproduce

See `docs/operations/factor_api_runbook.md` for generation, serve, query,
rollback, diagnosis and test commands. Run tests with the project interpreter
(`python -m pytest ...`) from the worktree to avoid editable-install parent
imports.
