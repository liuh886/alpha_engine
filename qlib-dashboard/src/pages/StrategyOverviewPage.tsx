import { ExcessPanel } from '@/components/ExcessPanel';
import { Link, Navigate, useOutletContext, useSearchParams } from 'react-router-dom';
import { ArrowRight, FlaskConical } from 'lucide-react';
import { BenchmarkMarketCards } from '@/components/BenchmarkMarketCards';
import { DailyResearchBrief } from '@/components/DailyResearchBrief';
import { FormalRebalanceLog } from '@/components/FormalRebalanceLog';
import { ModelRankingTable } from '@/components/ModelRankingTable';
import { OperationsReadStatus } from '@/components/OperationsReadStatus';
import { StockRankingsSection } from '@/components/StockRankingsSection';
import { useAccessControl } from '@/hooks/useAccessControl';
import { isContractFrozen } from '@/lib/model-ranking';
import { useModelRanking } from '@/hooks/useModelRanking';
import { useStockRankings } from '@/hooks/useStockRankings';
import { briefHeadline, buildBriefEntries, nextReviewLabel, summarizeBrief } from '@/lib/research-brief';
import type { RunWorkspaceContext } from '@/lib/run-workspace';

function TodayWorkspace() {
  const { operations } = useOutletContext<RunWorkspaceContext>();
  const ranking = useModelRanking(operations.formalRuns, { includeIndices: true, includeExcess: false });
  const stockRankings = useStockRankings();
  const access = useAccessControl();
  const entries = buildBriefEntries(operations.formalRuns, operations.snapshots, operations.loading, access);
  const summary = summarizeBrief(entries, operations.loading, Boolean(access.loading || access.policyLoading));
  const nextReview = nextReviewLabel(summary);

  return <div className="mx-auto max-w-[1500px] space-y-5 pb-16">
    <header className="border-b pb-5">
      <p className="ae-kicker">Today / Research only</p>
      <h1 className="ae-page-title mt-2 font-serif">What are the strategies doing now?</h1>
      <p data-testid="today-decision-summary" role="status" className="mt-3 flex flex-wrap items-baseline gap-x-2 gap-y-1 border-l-2 border-primary/50 pl-2.5 text-sm">
        <span className="font-medium">{briefHeadline(summary, entries.length)}</span>
        {nextReview && <span className="text-muted-foreground">· {nextReview}</span>}
      </p>
    </header>

    <ExcessPanel rows={ranking.rows} loading={ranking.loading}
      missing={operations.formalRuns.filter(run => !isContractFrozen(run)
        && !ranking.rows.some(row => row.id === run.modelVersionId)).map(run => run.title)} />

    <BenchmarkMarketCards
      rows={ranking.rows}
      loading={ranking.loading}
      issues={ranking.issues}
    />

    <section className="space-y-3" aria-label="Model ranking">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h2 className="font-semibold">Model ranking</h2>
          <p className="mt-1 max-w-3xl text-xs leading-relaxed text-muted-foreground">
            Strategies and governed indices, grouped by market. Returns are browser-derived from retained
            observations; every row keeps its own as-of date.
          </p>
        </div>
        <Link to="/strategies" className="inline-flex items-center gap-1 text-sm font-medium text-primary hover:underline">
          Compare at full density <ArrowRight className="h-4 w-4" aria-hidden="true" />
        </Link>
      </div>
      <ModelRankingTable
        rows={ranking.rows}
        density="compact"
        loading={ranking.loading}
        issues={ranking.issues}
        caption="Model ranking by market and horizon"
      />
    </section>

    <StockRankingsSection
      projections={stockRankings.projections}
      loading={stockRankings.loading}
      issues={stockRankings.issues}
    />

    <DailyResearchBrief
      runs={operations.formalRuns}
      snapshots={operations.snapshots}
      loading={operations.loading}
      reload={operations.reload}
    />

    <FormalRebalanceLog
      runs={operations.formalRuns}
      loading={operations.loading}
    />

    <OperationsReadStatus
      loading={operations.loading}
      issues={operations.issues}
      reload={operations.reload}
      previousRead={operations.previousRead}
      checkedAt={operations.checkedAt}
      runs={operations.formalRuns}
    />

    <nav aria-label="Research destinations" className="flex flex-wrap items-center gap-x-5 gap-y-2 rounded-xl border bg-muted/20 px-4 py-3">
      <Link to="/strategies" className="inline-flex min-h-10 items-center gap-2 text-sm font-semibold text-primary">
        Explore all formal strategies <ArrowRight className="h-4 w-4" aria-hidden="true" />
      </Link>
      <Link to="/system" className="inline-flex min-h-10 items-center text-sm text-primary underline">
        Inspect source and delivery health
      </Link>
    </nav>

    <section className="flex flex-wrap items-center justify-between gap-3 rounded-xl border bg-muted/20 p-4"
      aria-label="Independent research">
      <div className="flex items-start gap-3"><FlaskConical className="mt-0.5 h-5 w-5 text-muted-foreground" aria-hidden="true" />
        <div><h2 className="text-sm font-semibold">Independent research</h2>
          <p className="mt-1 text-xs text-muted-foreground">Racetrack and RDI are separate studies, not a fifth formal strategy.</p></div></div>
      <div className="flex flex-wrap gap-3">
        <Link to="/research?section=racetrack" className="inline-flex min-h-10 items-center rounded-md border bg-card px-3 text-xs">Racetrack research</Link>
        <Link to="/research?section=rdi" className="inline-flex min-h-10 items-center text-xs text-primary underline">RDI research</Link>
      </div>
    </section>
  </div>;
}

export function StrategyOverviewPage() {
  const [params] = useSearchParams();
  if (params.get('view') === 'racetrack') {
    const search = new URLSearchParams(params);
    search.delete('view');
    search.set('section', 'racetrack');
    return <Navigate replace to={{ pathname: '/research', search: search.toString() }} />;
  }
  return <TodayWorkspace />;
}
