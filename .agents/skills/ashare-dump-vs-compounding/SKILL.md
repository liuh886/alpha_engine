---
name: ashare-dump-vs-compounding
description: Audit A-share stocks to distinguish "selling the company" (capital-operation dump / 卖公司型庄股) from "long-term compounding" (沉淀长期复利). Use whenever the user asks to evaluate whether an A-share company is truly compounding or selling equity at high valuations, screen for 庄股 or 高控盘派发风险, inspect institutional absence, shareholder-count surges, high stock splits (高送转), large private placements (定增), or assess exit liquidity after a narrative breaks.
---

# A-Share Dump vs. Compounding Auditor

Distinguish whether an A-share company is building durable long-term compounding (沉淀长期复利) or running a high-valuation equity monetization cycle (卖公司型资本运作), and output an incisive risk verdict with actionable liquidity discipline.

## When to Use

- Evaluating an A-share stock that surged on hot themes or cross-industry transformation
- Screening high-insider-ownership stocks for "庄股" or distribution-phase risk
- Auditing whether high stock splits (高送转), private placements (定增), or insider share-lock commitments signal genuine growth or equity monetization
- Deciding whether to hold, cut losses, or avoid buying the dip after a narrative breaks or negative news hits

## Core Diagnostic Workflow

Gather the latest public filings (periodic reports, top 10 shareholders, institutional holdings, shareholder counts, share pledge status, capital-raising announcements, and major block trades) before running the audit. Execute the four steps below in order.

### Step 1: Check Against the 4-Step "Sell the Company" Playbook

Map the company's recent 12 to 24 months of actions against the classic A-share capital-operation loop to see which stage it occupies:

1. **Lock chips and lighten float (锁筹轻盘)**: High insider/acting-in-concert ownership paired with long-term non-reduction pledges compresses real free float, while institutional absence leaves little buy-side pushback during rapid rallies.
2. **Narrative pivot and profit pulse (跨界造梦与利润脉冲)**: Enter a scarce hot theme and spike short-term reported profit via trading/distribution, net-method accounting, or non-recurring gains, nudging the market to price finite-life pulse earnings at perpetual growth P/E multiples.
3. **High stock split to expand liquidity (高送转除权扩盘)**: After a sharp rally, issue bonus shares or capital-reserve transfers (e.g., 10-for-4 or 10-for-8) to lower nominal share price, attract retail flow, and expand exit volume.
4. **High-level monetization and equity financing (高位变现与抽血)**: Acting-in-concert parties, employee platforms, or allied accounts cash out via block trades or rallies, while the listed company launches oversized private placements (定增) near peak market cap to shift heavy-asset capital burdens onto secondary-market buyers.

### Step 2: Score the 5 Forensic Fingerprints

Evaluate the target across all five dimensions and flag each as **Clean**, **Warning**, or **Red Flag**:

1. **Institutional and chip divergence (机构与筹码背离)**: Share price doubles or triples while mainstream public mutual funds, social security funds, and insurers remain absent or quietly exit, accompanied by a sharp jump in retail shareholder count (股东户数成倍暴增).
2. **Earnings vs. balance-sheet mismatch (利润与资产负债表打架)**: Net profit surges mainly from trading/distribution or one-off gains, while prepayments (预付款项), receivables, and interest-bearing debt spike without durable operating cash flow or moat.
3. **Dense capital-tool timing (资本工具密集卡点)**: High stock splits and oversized private placements (raising amounts approaching or exceeding typical annual revenue) cluster immediately after price spikes, showing capital operations outrunning real business fundamentals.
4. **Asymmetric insider pledges and reductions (减持与质押暗度陈仓)**: Controlling shareholders issue non-reduction promises to calm sentiment while acting-in-concert parties sell via block trades, or insiders release share pledges at high prices (removing any forced-liquidation floor that would compel them to defend the stock).
5. **Tape and bid-support shift (盘面承接突变)**: After rallying independently of the market, the stock prints heavy-volume stagnation at highs; thereafter, every intraday bounce toward the VWAP (分时均价线) meets immediate large sell orders as allied low-cost funds switch from lock-up to de-risking.

### Step 3: Screen for the 4 High-Risk Warning Scenarios

Explicitly check whether the target has entered any of these four red-zone states, where preserving exit liquidity overrides price anchoring:

1. **Unpriceable external falsification (无法定价的外部证伪)**: Regulatory investigations, sanctions/compliance shocks, key supplier or customer disavowals, or de facto failure of a planned private placement. Once perpetual expansion turns to zero, valuation snaps from growth P/E to finite-life runoff DCF or residual asset value.
2. **Distribution tail with low insider pledge (高控盘 + 低质押 + 高股东户数)**: Do not assume high founder ownership guarantees price defense. When original cost is minimal and pledge liquidation risk is absent, insiders rationally isolate legal/financial risk rather than spend cash rescuing trapped retail holders.
3. **Liquidity-trap bounces after narrative collapse (逻辑破产后的温和低开或急拉反抽)**: Post-shock mild opens or sharp intraday spikes usually serve as exit windows for trapped allies or short-term speculators, not trend reversals.
4. **Arithmetic cliff (算术悬崖)**: Even under generous assumptions, the present value of full-lifecycle cash flows from existing inventory, assets, and orders falls far below current market cap. Once retail buyers also step aside, layered selling (low-cost allies, margin forced liquidations, and rotating retail capitulation) creates a persistent overhang (筹码堰塞湖).

### Step 4: Cross-Reference Classic A-Share Archetypes

Compare the target's pattern to four recurring A-share historical archetypes when relevant, focusing on structural similarity rather than forcing a match:

- **Cross-industry theme burst (鸿博股份 archetype)**: Traditional business pivots into a hot narrative with weak mainstream institutional buy-in and opaque governance; earnings reversal or key-operator exit collapses the story into heavy retail overhang.
- **Arithmetic cliff and dead-cat traps (左江科技 archetype)**: Extreme float lock-up drives valuation far beyond real revenue and cash flow; repeated limit-down openings and intraday spikes trap dip-buyers during collapse.
- **Leveraged slow-bull unravelling (仁东控股 archetype)**: Independent low-institution slow bull accumulates heavy margin financing; when the narrative anchor exits, allied lock-up flips into a prisoner's dilemma and forced margin selling triggers consecutive limit-downs.
- **High-insider-ownership illusion (济民制药 archetype)**: High family control with mediocre fundamentals rallies steadily without institutional sponsorship, then flash-crashes repeatedly during late-stage distribution with zero insider rescue.

## Output Format

Deliver a concise, sharp verdict structured in four compact parts:

1. **One-line classification**: Label as `卖公司型高危`, `资本运作警示`, or `长期复利型`, stating the core reason in one sentence.
2. **5-fingerprint scorecard**: A compact Markdown table listing the 5 dimensions, current evidence, and status (`正常` / `警示` / `红旗`).
3. **Scenario and valuation sanity check**: State whether any of the 4 high-risk scenarios are triggered, and check if current market cap faces an arithmetic cliff against runoff cash flow or business moat.
4. **Actionable discipline**: Provide clear next-step risk rules tailored to whether the user holds a position (prioritizing exit liquidity over price obsession) or is watching from the sidelines.

## Gotchas

- Never treat high founder or family ownership alone as proof of a "庄股" or as a guarantee of price defense; always pair ownership data with shareholder-count trend, institutional coverage, and share pledge ratio.
- Never value finite-life, depleting, or channel-cut assets using peak-year P/E multiples; switch to runoff DCF or residual value when growth continuity breaks.
- Distinguish true institutional growth leaders from capital-operation themes: genuine compounders show rising mainstream buy-side conviction, verified operating cash flow, and value-buyer support during pullbacks.
- Keep analysis objective and concise ("一针见血"); avoid filler, lecturing, or vague hedges.
