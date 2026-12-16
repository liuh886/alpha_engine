# Alpha Engine — Personal Go-Live Decision Record (2026-12-16)

- **Decision Date:** 2026-12-16
- **Owner Decision:** **APPROVED — Personal Go-Live (Single-Operator Research & Daily Signal Operations)**
- **Boundary:** `research_only=true`, `trade_ready=false` (unchanged)
- **Supersedes for Go-Live Scope:** Multi-role commercialization gates in [release_packet_2026-11-26.md](release_packet_2026-11-26.md) (A4 multi-tier Pro/denied/expired/revoked matrix, A1 manual 20-session signoff ritual).

## 1. Personal Go-Live Baseline (What Is Live)

| Dimension | Active Scope | Operational Authority |
| --- | --- | --- |
| **Active Daily Strategies** | `QQQ Rotation v4.3` (US daily), `US x1.3` (US 10-session rebalance), `BYD v1.3` (CN daily) | `configs/strategies/registry.json` + GitHub Actions (`Publish Strategy Operations Runtime`, `Strategy Signal Delivery Outbox`, `QQQ Rotation v4.3 Signal Alert`, `BYD v1.3 Daily Signal`) |
| **Frozen Strategy** | `CN_27 V1.3` (contract-frozen at 729 sessions, history preserved) | `configs/models/cn_27_v1_3.yaml` |
| **Console** | Read-only static GitHub Pages + localhost-only research bridge | `qlib-dashboard/` |
| **Research & Compute** | Local Agent coordinator + official Colab CLI for heavy batches | `src/research/colab_executor.py`, `src/research/colab_experiment_batch.py` |

## 2. Explicitly Frozen Scope

To maximize iteration speed on real alpha factors and models, the following workstreams are **frozen**:

1. **Multi-role commercialization auth testing** (Pro/expired/revoked/denied account matrices).
2. **Non-core frontend feature expansion** (Racetrack UI polish, RDI UI expansion, Data Governance Inspector enhancements).
3. **Blocked legacy/secondary data profiles** (`us_selected_alpha158_v1` canonical VWAP #325, `us_small_pool_price_plus_fundamentals_v1`) until ready-profile alpha pipelines produce live shadow candidates.

## 3. Daily Operating Health Rules (Personal Go-Live)

1. Scheduled workflows complete green on `main` (verified 2026-12-15: `Publish Strategy Operations Runtime`, `Strategy Signal Delivery Outbox`, `BYD v1.3 Daily Signal`, `QQQ Rotation v4.3 Signal Alert` all `success`).
2. Data or workflow failures surface in GitHub Actions / Operating Status and are triaged within existing runbooks without adding parallel schedulers or state databases.
3. No private research artifacts, credentials, or unreviewed Colab receipts are published to hosted Pages.

## 4. Active Alpha Mining Program (Dual-Track Parallel)

Approved 2026-12-16 to run in parallel on already-ready governed datasets:

- **Track A — US87 Cross-Sectional Alpha (`us_selected_equities_v2`, 2021–2026)**
  - Data: `us_selected_price_plus_fundamentals_v1` + `us_selected_ohlcv_factors_v1` (87 symbols, 117,589 governed daily rows through `2026-11-19`, PIT fundamentals through `2026-11-10`).
  - Goal: Screen OOS RankIC/ICIR/turnover-surviving OHLCV + fundamental factors and composite rankers to challenge and upgrade `US x1.3`.
- **Track B — CN130 Cross-Sectional Alpha (`cn_selected_equities_v3`, 2021–2026)**
  - Data: `cn_selected_alpha158_v1` (158 factors, 130 symbols, `2021-01-01` to `2026-11-10`) + `cn_selected_price_plus_fundamentals_v1` (176,923 governed daily rows through `2026-11-27`, PIT fundamentals through `2026-11-01`).
  - Goal: De-duplicate and orthogonalize Alpha158 + PIT fundamental factors under strict Walk-Forward OOS gates to build a live CN cross-sectional shadow candidate.

### Promotion Funnel

1. **L1 Batch Screen (Local / Colab):** Walk-Forward OOS RankIC, ICIR, quintile monotonicity, net-of-cost top-K excess return and turnover.
2. **L2 Independent Stress Test (Local):** Sub-period stability, higher slippage, winsorization sensitivity, and failure-memory archival.
3. **L3 Shadow Run (2–4 weeks):** Prospective daily/rebalance paper tracking alongside existing formal strategies.
4. **L4 Formal Promotion:** Owner sign-off after verified prospective outperformance.
