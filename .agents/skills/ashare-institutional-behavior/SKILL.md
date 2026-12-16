---
name: ashare-institutional-behavior
description: Analyze, screen, and rank A-share stocks through the lens of domestic and foreign institutional behavior (机构行为). Use whenever the user asks to evaluate institutional holding structure, identify upcoming institutional-driven risks or catalysts (风险与受益点), compare or rank multiple stocks by institutional inflow probability (对多只股票排序), decode mutual fund, social security, insurance, ETF, QFII, or Northbound positioning, assess crowding versus sweet-spot ownership, or screen new stocks using institutional behavior features.
---

# A-Share Institutional Behavior Analyzer and Ranker

Evaluate A-share stocks by decoding the liability constraints, performance incentives, and risk rules of domestic and foreign institutions, surfacing forward institutional risks and catalysts, and ranking candidate stocks by institutional inflow probability.

## When to Use

- Analyzing how domestic and foreign institutions are positioned in one or more A-share stocks
- Identifying upcoming risks (拥挤踩踏、年底调仓、解禁压制、合规拉黑) and potential catalysts (机构回流、社保外资左侧潜伏、错杀修复) driven by institutional mechanics
- Screening and ranking a basket of candidate stocks from best to worst based on institutional behavior friendliness
- Determining when institutions are likely to re-enter a beaten-down stock versus when they will stay on the sidelines

## Core Principle: Liabilities and Incentives Drive Behavior

Ignore roadshow narratives and anchor every judgment on institutional constraints: where the capital comes from, redemption pressure, assessment horizon, benchmark deviation limits, and internal compliance red lines. Institutions are rule-bound capital machines, not infallible predictors.

## Core Diagnostic Workflow

Gather the latest public data before scoring: quarterly fund heavy-holding reports, top 10 tradable shareholders, shareholder count trends, unlock/private-placement schedules, share repurchases, earnings trajectories, and forward valuation multiples. Execute the four steps below.

### Step 1: Decode the Institutional Roster (资金属性分类)

Separate institutional holders by actual capital behavior rather than treating "institutions" or "foreign capital" as a monolith:

- **Active Mutual Funds (主动权益公募)**: Subject to retail redemptions, quarterly/annual relative ranking, and benchmark deviation constraints. Strongly pro-cyclical: chase accelerating earnings on the right side, refuse to absorb widening losses on the left side, and trigger high-to-low switching near year-end.
- **Passive ETFs (被动指数资金)**: Minimize tracking error via mechanical weight-based buying and selling. Drive liquidity polarization between index constituents and non-index stocks.
- **Social Security and Insurance (社保与险资)**: 3 to 5 year assessment horizon and absolute-return focus. Core counter-cyclical buyers that accumulate high-dividend floors or left-side fundamental inflections during broad selloffs.
- **Quant Private Funds (量化私募)**: Harvest volatility and reversal alpha across hundreds of dispersed holdings. Provide daily liquidity in normal markets but trigger synchronized tail-risk selling during sharp style shifts.
- **Long-Only Foreign Allocators (配置型外资)**: Sovereign wealth funds, global pensions, and long-only asset managers. Favor GARP leaders (low valuation, resilient ROE, strong free cash flow) and enforce strict ESG/compliance vetoes.
- **Trading/Brokerage QFII (交易型外资)**: Investment bank QFII channels (such as Goldman Sachs, JPMorgan, UBS, Barclays, Morgan Stanley) largely representing hedge funds, TRS clients, and cross-market supply-chain event funds. Fast to spot hardware/earnings inflections early, and equally ruthless on stop-loss exits.

### Step 2: Scan the 5 Institutional Behavior Features (五维机构行为特征)

Evaluate each target against five codified behavioral signals:

1. **Ownership Sweet Spot vs. Crowding (持股区间与拥挤度)**: Under 3% mainstream institutional ownership signals an institutional desert (high retail/dump risk); 10% to 20% of float is the golden discovery sweet spot (passed risk control with ample incremental buyers); above 25% to 30% single-sided active fund concentration enters the crowded stampede zone.
2. **Earnings Second Derivative (业绩二阶导门槛)**: Check whether revenue, gross margin, and profit growth are accelerating or whether losses are clearly narrowing. Active funds rarely buy accelerating deterioration regardless of drawdown size.
3. **Compliance and Governance Veto Check (风控合规一票否决)**: Flag export-control/sanction overhangs, frequent founder divorces or indirect reductions, persistent profit-to-cash-flow divergence, or heavy underwater private-placement unlocks (解禁定增盘) that freeze institutional buy buttons.
4. **Calendar and Rebalancing Window (日历效应与调仓节点)**: Align analysis with A-share institutional seasonality: Jan-Feb (new-year risk appetite and earnings-preview minefield), Apr (annual plus Q1 fundamental reality check), Jul-Aug (interim earnings crowding), and Oct-Dec (ranking defense, benchmark reversion, and valuation switch to next-year earnings).
5. **Signal Authenticity Check (筹码与调研真伪校验)**: Separate genuine low-base multi-round field research from supply-chain cross-checks or high-level exit verification; verify share count changes rather than heavy-holding rank changes (ranking up because peers fell harder is not buying); check whether retail shareholder counts are converging (股东户数收敛) and exclude sub-new IPO allotment distortions.

### Step 3: Map Forward Risks and Catalysts (风险与潜在受益点)

Explicitly split forward drivers into two buckets:

- **Institutional-Driven Risks (潜在风险)**: Crowded active-fund redemption spirals, year-end profit-locking or benchmark reversion selling, brokerage QFII rapid event exit, underwater private-placement/locked-share unlock pressure, ESG/compliance blacklisting, or ETF index deletion.
- **Institutional-Driven Catalysts (潜在受益点)**: Entering the 10% to 20% sweet spot alongside earnings acceleration, counter-cyclical entry by social security/insurance or long-only foreign funds, institutional forced-selling mispricing (制度性错杀) creating low forward PE/PB with net cash, index inclusion inflows, or margin/earnings inflection triggering right-side fund re-entry.

### Step 4: Score and Rank Multiple Stocks (多标的量化评分与排序)

When analyzing two or more stocks, score every candidate on a 100-point scale and sort from highest to lowest:

- **Earnings Second Derivative and Visibility (业绩二阶导与兑现度, 25 pts)**: Accelerating profit or verified margin inflection scores high; widening losses or peak-cycle cliff scores low.
- **Institutional Roster and Crowding Sweet Spot (资金属性与拥挤度, 25 pts)**: Healthy 10% to 20% ownership with high-quality long-term sponsors scores highest; under 3% desert or over 30% hyper-crowded float incurs deductions.
- **Chip Clearance and Overhang Pressure (筹码出清度与解禁压制, 20 pts)**: Converging shareholder counts and clean unlock schedule score high; dense trapped retail or underwater private-placement overhang scores low.
- **GARP Valuation Odds and Balance Sheet Cushion (估值赔率与安全垫, 20 pts)**: Attractive forward PE/PB, strong free cash flow, net cash, or active buybacks score high.
- **Calendar and Catalyst Alignment (日历窗口与催化匹配, 10 pts)**: Immediate alignment with upcoming earnings confirmation, valuation switch, or rebalancing tailwinds.

Assign each ranked stock to one of three action tiers:

- **Tier 1 (80-100 pts) - 机构回流/加仓首选**: Strong institutional alignment, manageable crowding, clear near-term catalyst.
- **Tier 2 (60-79 pts) - 观察等待右侧确认**: Real underlying value or partial institutional sponsorship, but needs chip clearance, valuation digestion, or one more earnings print.
- **Tier 3 (Under 60 pts) - 规避或防范踩踏**: Triggered compliance veto, extreme crowding risk, or accelerating left-side fundamental deterioration.

## Output Format

### For a Single Stock

1. **Institutional Verdict (一句话机构画像)**: Identify which institutional archetype dominates the stock today and whether institutional behavior is a tailwind or headwind.
2. **5-Feature Scorecard Table**: Compact Markdown table listing the 5 behavioral features, concrete evidence, and signal (`利好` / `中性` / `风险`).
3. **Forward Risks vs. Catalysts**: Concise bullets contrasting the main institutional selling triggers against inflow catalysts.
4. **Actionable Entry/Exit Discipline**: Specify exact triggers institutions are waiting for and how an individual investor can exploit their structural edge (no quarterly ranking, no forced redemptions).

### For Multiple Stocks (Screening and Ranking)

1. **Ranked Summary Table**: Sorted highest to lowest with columns: `排名`, `标的`, `机构行为总分(/100)`, `主导资金画像`, `核心受益点`, `最大机构风险`, `操作梯队`.
2. **Cross-Stock Contrast**: Concisely explain why the top-ranked picks outscore the rest and where hidden traps lie.
3. **Calendar Execution Plan**: Map the next 1 to 2 reporting/rebalancing windows to watch for entry or rotation.

## Gotchas

- Never equate investment bank QFII names (Goldman Sachs, JPMorgan, UBS, Barclays) with long-term value conviction; explicitly flag their trading/channel nature.
- Never treat high mutual-fund ownership above 25% to 30% of float as purely bullish; highlight the crowding and redemption stampede risk.
- Never confuse an increase in fund heavy-holding rank with net institutional buying; always check actual share-count changes adjusted for splits.
- Separate newly listed stocks with IPO allotment concentration from organic secondary-market institutional accumulation.
- Keep analysis incisive and actionable; connect every institutional behavior feature directly to forward price odds and timing.
