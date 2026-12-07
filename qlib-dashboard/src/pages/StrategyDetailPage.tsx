import { ArrowUpRight, CalendarClock, Crown, Database, LockKeyhole, ShieldCheck } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Link, useOutletContext, useParams } from 'react-router-dom';
import { ResearchTrackingAssessment } from '@/components/ResearchTrackingAssessment';
import { FormalBacktestReview } from '@/components/FormalBacktestReview';
import { OperationsReadStatus } from '@/components/OperationsReadStatus';
import { StrategyChartHero } from '@/components/StrategyChartHero';
import { EntityEvidenceSections, EntityWorkspace } from '@/components/workspace/EntityWorkspace';
import { RelatedInstrumentsPanel } from '@/components/workspace/RelatedInstrumentsPanel';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { useAccessControl } from '@/hooks/useAccessControl';
import type { AccessTier } from '@/lib/model-access';
import { loadDecisionForRun, type DecisionLoadState } from '@/lib/model-run-decision';
import { loadRunSection } from '@/lib/governed-run';
import { staleDays } from '@/lib/metrics';
import { latestPerformanceObservation, type PerformancePeriod } from '@/lib/performancePeriods';
import type { ReportRow } from '@/lib/types';
import { STRATEGY_STATUS_LABEL, summarizeStrategySignal } from '@/lib/strategy-operations';
import type { StrategyFactorEvidence } from '@/lib/strategy-operations';
import { formatRefValue } from '@/lib/evidence-availability';
import type { RunWorkspaceContext } from '@/lib/run-workspace';
import { cn } from '@/lib/utils';

const ACCESS_TIER_LABEL: Record<AccessTier, string> = {
  public: 'Public',
  authenticated: 'Member',
  pro: 'Pro',
  owner: 'Owner',
};

function pct(value: number): string {
  return `${(value * 100).toFixed(1)}%`;
}

function factorValue(factor: StrategyFactorEvidence): string {
  if (typeof factor.value === 'boolean') return factor.value ? 'Yes' : 'No';
  if (typeof factor.value === 'string') return factor.value;
  if (factor.factorId.includes('momentum') || factor.factorId.includes('drawdown') || factor.factorId.includes('qqq_vs_')) {
    return `${(factor.value * 100).toFixed(2)}%`;
  }
  return factor.value.toFixed(2);
}

interface ModelContribution {
  instrument: string;
  decisionRole: string;
  contribution: number;
}

function modelContributions(factor: StrategyFactorEvidence): ModelContribution[] {
  if (!factor.reference || typeof factor.reference !== 'object' || Array.isArray(factor.reference)) return [];
  const raw = (factor.reference as Record<string, unknown>).model_contributions;
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((value) => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return [];
    const row = value as Record<string, unknown>;
    if (typeof row.instrument !== 'string' || typeof row.decision_role !== 'string' || typeof row.contribution !== 'number' || !Number.isFinite(row.contribution)) return [];
    return [{ instrument: row.instrument, decisionRole: row.decision_role, contribution: row.contribution }];
  });
}

function factorReference(factor: StrategyFactorEvidence): string | null {
  const value = factor.reference;
  if (value === null || value === undefined) return null;
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  if (typeof value === 'number') return formatRefValue(value);
  if (typeof value === 'string') return value;
  if (typeof value === 'object') {
    return Object.entries(value as Record<string, unknown>)
      .filter(([key, item]) => key !== 'model_contributions' && item !== null && item !== undefined && ['string', 'number', 'boolean'].includes(typeof item))
      .map(([key, item]) => `${key} ${formatRefValue(item)}`)
      .join(' · ') || null;
  }
  return String(value);
}

function contributionSummary(factor: StrategyFactorEvidence): string | null {
  const rows = modelContributions(factor);
  if (!rows.length) return null;
  const strongest = [...rows]
    .sort((left, right) => Math.abs(right.contribution) - Math.abs(left.contribution) || left.instrument.localeCompare(right.instrument))
    .slice(0, 3)
    .map((row) => `${row.instrument} ${row.contribution >= 0 ? '+' : ''}${formatRefValue(row.contribution)}`)
    .join(' · ');
  const role = rows.some((row) => row.decisionRole === 'ranker_reference_vetoed_by_regime') ? 'ranker reference · regime vetoed' : 'selected holdings';
  return `XGBoost pred_contribs · ${role} · ${strongest}`;
}

const WORKSPACE_SECTIONS = [
  { id: 'summary', label: 'Summary' },
  { id: 'decisions', label: 'Decisions' },
  { id: 'risk', label: 'Risk' },
  { id: 'evidence', label: 'Evidence' },
] as const;

type WorkspaceSectionId = (typeof WORKSPACE_SECTIONS)[number]['id'];

/**
 * In-page section navigation. Buttons scroll and move focus inside the current
 * route; a plain `href="#id"` would replace the HashRouter route entirely.
 */
function StrategySectionNav() {
  const [active, setActive] = useState<WorkspaceSectionId>('summary');
  useEffect(() => {
    if (typeof IntersectionObserver === 'undefined') return;
    const observer = new IntersectionObserver((entries) => {
      const visible = entries
        .filter((entry) => entry.isIntersecting)
        .sort((left, right) => left.boundingClientRect.top - right.boundingClientRect.top);
      if (visible[0]) setActive(visible[0].target.id as WorkspaceSectionId);
    }, { rootMargin: '-35% 0px -55% 0px', threshold: [0, 1] });
    for (const section of WORKSPACE_SECTIONS) {
      const element = document.getElementById(section.id);
      if (element) observer.observe(element);
    }
    return () => observer.disconnect();
  }, []);

  const go = (id: WorkspaceSectionId) => {
    const target = document.getElementById(id);
    if (!target) return;
    setActive(id);
    target.scrollIntoView({ behavior: 'smooth', block: 'start' });
    target.focus({ preventScroll: true });
  };

  return (
    <nav aria-label="Strategy workspace sections" className="sticky top-14 z-20 -mx-4 border-b bg-background/95 px-4 py-2 backdrop-blur sm:-mx-6 sm:px-6 md:top-[60px]">
      <div className="flex flex-wrap items-center gap-1 sm:gap-2">
        {WORKSPACE_SECTIONS.map((section) => (
          <button
            key={section.id}
            type="button"
            onClick={() => go(section.id)}
            aria-current={active === section.id ? 'true' : undefined}
            className={cn(
              'research-touch min-h-11 rounded-md px-3 text-xs font-medium transition-colors',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background',
              active === section.id
                ? 'bg-primary/10 text-foreground underline decoration-primary decoration-2 underline-offset-[10px]'
                : 'text-muted-foreground hover:bg-muted hover:text-foreground',
            )}
          >
            {section.label}
          </button>
        ))}
      </div>
    </nav>
  );
}

export function StrategyDetailPage() {
  const workspace = useOutletContext<RunWorkspaceContext>();
  const access = useAccessControl();
  const { strategyId } = useParams();
  const run = workspace.runs.find((candidate) => candidate.channel === 'formal' && candidate.modelVersionId === strategyId) ?? null;
  const { snapshots, loading, reload, checkedAt } = workspace.operations;
  const issues = workspace.operations.issues.filter(issue => !issue.modelVersionId || issue.modelVersionId === run?.modelVersionId);
  const snapshot = run ? snapshots.get(run.modelVersionId) : undefined;
  const signalSummary = summarizeStrategySignal(snapshot);
  const requiredTier = snapshot?.strategyId ? access.requiredTier('strategy', snapshot.strategyId) : 'owner';
  const requiredTierLabel = ACCESS_TIER_LABEL[requiredTier];
  const liveLocked = Boolean(snapshot && !access.canAccess(requiredTier));
  const protectedUnavailable = Boolean(
    snapshot
    && requiredTier !== 'public'
    && access.canAccess(requiredTier)
    && !snapshot.sourceIdentity.ledgerFingerprint,
  );

  useEffect(() => {
    if (run && run.key !== workspace.activeRunKey) workspace.selectRun(run);
  }, [run, workspace.activeRunKey, workspace.selectRun]);

  const [syncedPeriod, setSyncedPeriod] = useState<PerformancePeriod | null>(null);
  useEffect(() => {
    setSyncedPeriod(null);
  }, [run?.key]);
  const [decisionState, setDecisionState] = useState<DecisionLoadState | null>(null);
  const primaryCounterevidence = decisionState?.decision?.contradictory_evidence.find(row => row.outcome === 'failed')
    ?? decisionState?.decision?.gates.find(row => row.outcome === 'failed')
    ?? decisionState?.decision?.contradictory_evidence[0];
  const [observation, setObservation] = useState<ReturnType<typeof latestPerformanceObservation>>(null);
  const [observationPending, setObservationPending] = useState(true);
  useEffect(() => {
    let active = true;
    setObservation(null);
    setObservationPending(true);
    if (run) void loadRunSection(run, 'performance').then(payload => {
      const report = (payload as { report?: unknown })?.report;
      if (active && Array.isArray(report)) setObservation(latestPerformanceObservation(report as ReportRow[]));
    }).catch(() => { if (active) setObservation(null); }).finally(() => { if (active) setObservationPending(false); });
    return () => { active = false; };
  }, [run]);
  useEffect(() => {
    let active = true;
    setDecisionState(null);
    if (run) void loadDecisionForRun(run).then(value => { if (active) setDecisionState(value); });
    return () => { active = false; };
  }, [run]);


  if (!run) {
    return (
      <div className="research-empty-state">
        <h1 className="text-lg font-semibold">Formal strategy not found</h1>
        <p className="mt-2 text-sm text-muted-foreground">The verified formal catalog does not declare this strategy.</p>
        <Button asChild variant="outline" className="mt-5"><Link to="/app">Back to overview</Link></Button>
      </div>
    );
  }

  return (
    <EntityWorkspace
      identity={{
        kind: 'model',
        name: run.title,
        entityId: run.modelVersionId,
        market: run.market === 'cn' ? 'cn' : 'us',
        asOf: observation?.date ?? null,
        evidenceCutoff: run.evidenceCutoff,
        staleDays: observation ? staleDays(run.evidenceCutoff, observation.date) : null,
        benchmark: run.benchmark,
        role: 'Formal model evidence',
      }}
      back={{ to: '/app', label: 'Overview' }}
      description={run.modelKind.replace(/_/g, ' ')}
      relatedContent={<RelatedInstrumentsPanel run={run} />}
      chips={requiredTier !== 'public' ? (
        <Badge variant="outline"><Crown className="mr-1 h-3 w-3" />{requiredTierLabel} live</Badge>
      ) : undefined}
      metrics={(
        <div className="rounded-xl border bg-card px-4 py-3 text-sm shadow-sm">
          <p className="text-[10px] font-bold uppercase tracking-[0.15em] text-muted-foreground">Operating status</p>
          <p className="mt-1 font-semibold">{liveLocked ? 'Protected current operations' : snapshot ? snapshot.readState || snapshot.observationState === 'retained_within_cadence' ? signalSummary.badgeLabel : signalSummary.isAttention ? `${signalSummary.badgeLabel} observation` : STRATEGY_STATUS_LABEL[snapshot.status] : loading ? 'Loading current operations' : 'Operating status unavailable'}</p>
          <p className="mt-1 text-xs text-muted-foreground">{liveLocked ? 'Formal historical evidence remains public below.' : snapshot?.stateLabel || 'Canonical operations state is unavailable.'}</p>
        </div>
      )}
    >
      <StrategySectionNav />

      <div id="summary" tabIndex={-1} className="scroll-mt-28 space-y-7 focus:outline-none">
        <StrategyChartHero
          key={run.key}
          run={run}
          runs={workspace.runs}
          selectedPeriod={syncedPeriod ?? undefined}
          onPeriodChange={setSyncedPeriod}
        />
        <OperationsReadStatus loading={loading} issues={issues} reload={reload}
          previousRead={snapshot?.readState === 'retained'} checkedAt={checkedAt} />
        <ResearchTrackingAssessment state={decisionState} evidenceCutoff={run.evidenceCutoff} primaryCounterevidence={primaryCounterevidence?.statement} />
      </div>

      <div id="decisions" tabIndex={-1} className="scroll-mt-28 focus:outline-none">
        <section aria-labelledby="strategy-now-heading" className="space-y-4">
        <div className="flex items-end justify-between gap-4">
          <div>
            <p className="text-xs font-bold uppercase tracking-[0.18em] text-primary">Now</p>
            <h2 id="strategy-now-heading" className="mt-1 text-2xl font-bold">{liveLocked ? `${requiredTierLabel} current operations` : snapshot?.readState === 'retained' ? 'Previous verified decision' : 'Current decision state'}</h2>
          </div>
          {!liveLocked && !protectedUnavailable && snapshot?.sourceHref && (
            <a href={snapshot.sourceHref} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-xs font-semibold text-primary hover:underline">Source record <ArrowUpRight className="h-3.5 w-3.5" /></a>
          )}
        </div>

        {liveLocked ? (
          <div className="rounded-xl border border-primary/20 bg-primary/[0.035] p-6 shadow-sm">
            <div className="flex items-start gap-4">
              <div className="rounded-full bg-primary/10 p-2 text-primary"><LockKeyhole className="h-5 w-5" /></div>
              <div className="max-w-2xl">
                <h3 className="text-lg font-semibold">Current holdings and live signals are protected</h3>
                <p className="mt-2 text-sm leading-relaxed text-muted-foreground">{requiredTierLabel} access is required for the current holdings, target allocations, signal drivers and next-decision state of this strategy. Historical formal performance, risk, holdings and attribution remain public below.</p>
                <Button className="mt-5" onClick={access.openAccount}>{requiredTier === 'authenticated' ? 'Sign in for current operations' : requiredTier === 'pro' ? 'View AlphaEngine Pro access' : 'Owner access required'}</Button>
              </div>
            </div>
          </div>
        ) : protectedUnavailable ? (
          <div className="rounded-xl border bg-card p-6 text-sm text-muted-foreground shadow-sm">
            Protected current operations are unavailable. Alpha Engine will not reconstruct or infer them from public historical evidence.
          </div>
        ) : (
          <>
            <div className="rounded-xl border bg-card p-4 text-sm" aria-label="Observation and evaluation cadence">
              <p className="font-semibold">Observation and evaluation cadence</p>
              <p className="mt-2 text-muted-foreground">Signal applies to session {snapshot?.asOf || 'unknown'} · completed market through {snapshot?.decisionSchedule?.completedThrough || 'unknown'} · data cutoff {snapshot?.latestCompletedSession || 'unknown'}.</p>
              <p className="mt-2">
                {snapshot?.decisionSchedule?.state === 'within_cadence'
                  ? `Next evaluation in ${snapshot.decisionSchedule.sessionsUntilDue} exchange sessions; an unchanged target between evaluations is expected.`
                  : snapshot?.decisionSchedule?.state === 'due'
                    ? 'A scheduled evaluation is due. A retained signal does not establish that it completed.'
                    : 'Evaluation timing cannot be verified from the retained signal and frozen contract.'}
                {snapshot?.decisionSchedule?.executionPending ? ' Execution evidence is still pending; the target is not confirmed holdings.' : ''}
              </p>
              {snapshot?.dataFreshness !== 'current' && <p className="mt-2 text-muted-foreground">Daily data or risk observation remains {snapshot?.dataFreshness || 'unknown'}, even when the next target evaluation is not due.</p>}
            </div>
            <div className="grid gap-4 xl:grid-cols-[minmax(0,1.15fr)_minmax(320px,0.85fr)]">
              <div className="overflow-hidden rounded-xl border bg-card shadow-sm">
                <div className="grid grid-cols-[minmax(58px,1fr)_58px_58px_64px] border-b bg-muted/25 px-3 py-2.5 text-[9px] font-bold uppercase tracking-[0.08em] text-muted-foreground sm:grid-cols-[minmax(100px,1fr)_90px_90px_90px] sm:px-4 sm:text-[10px] sm:tracking-[0.14em]">
                  <span>Asset</span><span className="text-right">Current</span><span className="text-right">Target</span><span className="text-right">Change</span>
                </div>
                {snapshot?.allocations.length ? snapshot.allocations.map((leg) => (
                  <div key={leg.asset} className="grid grid-cols-[minmax(58px,1fr)_58px_58px_64px] border-b px-3 py-3 text-xs last:border-0 sm:grid-cols-[minmax(100px,1fr)_90px_90px_90px] sm:px-4 sm:text-sm">
                    <span className="font-semibold">{leg.asset}</span>
                    <span className="text-right font-mono tabular-nums">{pct(leg.current)}</span>
                    <span className="text-right font-mono tabular-nums">{pct(leg.target)}</span>
                    <span className="text-right font-mono font-semibold tabular-nums">{leg.delta > 0 ? '+' : ''}{pct(leg.delta)}</span>
                  </div>
                )) : (
                  <div className="p-6 text-sm text-muted-foreground">No governed live target is published for this strategy. Alpha Engine will not infer current holdings from a historical backtest.</div>
                )}
              </div>

              <div className="space-y-4">
                <div className="rounded-xl border bg-card p-5 shadow-sm">
                  <p className="text-[10px] font-bold uppercase tracking-[0.15em] text-muted-foreground">State</p>
                  <p className="mt-2 text-xl font-bold">{snapshot?.stateLabel || 'Formal evidence only'}</p>
                  <p className="mt-2 text-sm leading-relaxed text-muted-foreground">{snapshot?.decisionReason || 'A live decision reason is not published for this strategy.'}</p>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div className="rounded-xl border bg-card p-4"><CalendarClock className="h-4 w-4 text-primary" /><p className="mt-3 text-xs text-muted-foreground">Next decision</p><p className="mt-1 text-sm font-semibold">{snapshot?.nextDecision || 'Not declared'}</p></div>
                  <div className="rounded-xl border bg-card p-4"><Database className="h-4 w-4 text-primary" /><p className="mt-3 text-xs text-muted-foreground">Data / factors</p><p className="mt-1 text-sm font-semibold">{snapshot ? `${snapshot.dataFreshness} / ${snapshot.factorFreshness}` : 'unknown'}</p></div>
                </div>
              </div>
            </div>

            {snapshot?.factorEvidence.length ? (
              <div className="rounded-xl border bg-card p-5 shadow-sm">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2"><ShieldCheck className="h-4 w-4 text-primary" /><h3 className="text-sm font-semibold">Current signal drivers</h3></div>
                  <span className="text-xs text-muted-foreground">Cutoff {snapshot.latestCompletedSession} · {snapshot.factorEvidence.length} canonical factors</span>
                </div>
                <div className="mt-4 overflow-x-auto">
                  <div className="min-w-[720px]">
                    <div className="grid grid-cols-[minmax(180px,1.2fr)_100px_120px_90px_minmax(220px,1.25fr)] gap-3 border-b pb-2 text-[10px] font-bold uppercase tracking-[0.12em] text-muted-foreground">
                      <span>Factor</span><span>Value</span><span>State</span><span>Effect</span><span>Reference / model evidence</span>
                    </div>
                    {snapshot.factorEvidence.map((factor) => {
                      const reference = factorReference(factor);
                      const modelEvidence = contributionSummary(factor);
                      return (
                        <div key={factor.factorId} className="grid grid-cols-[minmax(180px,1.2fr)_100px_120px_90px_minmax(220px,1.25fr)] gap-3 border-b py-3 text-xs last:border-0">
                          <div><p className="font-semibold">{factor.displayName}</p><p className="mt-0.5 font-mono text-[10px] text-muted-foreground">{factor.factorId}</p></div>
                          <span className="font-mono font-semibold tabular-nums">{factorValue(factor)}</span>
                          <span>{factor.state}</span>
                          <span className="font-semibold">{factor.effect}</span>
                          <div className="text-muted-foreground">
                            <span>{reference ? `${reference} · ` : ''}{factor.reasonCode}</span>
                            {modelEvidence && <p className="mt-1 font-mono text-[10px] leading-relaxed text-primary">{modelEvidence}</p>}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
                <p className="mt-4 text-xs text-muted-foreground">Rules-based strategies show cutoff-bound inputs and direct support/veto states. Neutral indicates no threshold rule trigger; it does not indicate absence of risk. XGBoost rankers show the canonical factor snapshot retained with the current decision. Model evidence explains the fitted score, not causality.</p>
              </div>
            ) : snapshot ? (
              <div className="rounded-xl border bg-card p-5 text-sm text-muted-foreground shadow-sm">
                Canonical factor evidence is {snapshot.factorFreshness}. A fresh operating signal is not presented as factor-explained until the signal ledger publishes a cutoff-bound factor snapshot.
              </div>
            ) : null}
          </>
        )}
        </section>
      </div>

      <div id="risk" tabIndex={-1} className="scroll-mt-28 focus:outline-none">
        <section aria-label="Latest retained change and risk" className="rounded-xl border bg-card p-5 text-sm">
          <h2 className="font-semibold">Latest retained change and risk</h2>
          {observation ? <>
            <p className="mt-2 text-muted-foreground">{observation.previousDate || 'No prior observation'} → {observation.date} · {observation.provisional ? 'Provisional mark to market' : 'Retained settlement'} · research evidence.</p>
            <div className="mt-3 grid gap-3 sm:grid-cols-3">
              <p>Observed return <strong className="block font-mono">{observation.observedReturn === null ? '—' : pct(observation.observedReturn)}</strong></p>
              <p>Drawdown from observed peak <strong className="block font-mono">{pct(observation.drawdown)}</strong></p>
              <p>Drawdown change <strong className="block font-mono">{observation.drawdownChange === null ? '—' : `${observation.drawdownChange > 0 ? '+' : ''}${(observation.drawdownChange * 100).toFixed(2)} pp`}</strong></p>
            </div>
            <p className="mt-3 text-xs text-muted-foreground">Dates bound this observation. Sparse settlements do not establish daily risk coverage; provisional marks do not establish execution or strategy validation.</p>
          </> : <p className="mt-2 text-muted-foreground">{observationPending ? 'Loading verified observations…' : 'Change and risk observations could not be verified.'}</p>}
        </section>
      </div>

      <div id="evidence" tabIndex={-1} className="scroll-mt-28 focus:outline-none">
        <EntityEvidenceSections label="Performance, risk, holdings and attribution">
          <div>
            <p className="text-xs font-bold uppercase tracking-[0.18em] text-primary">Evidence</p>
            <h2 className="mt-1 text-2xl font-bold">Performance, risk, holdings and attribution</h2>
            <p className="mt-2 max-w-3xl text-sm text-muted-foreground">Hash-verified Model Run Bundle v2 remains the analytical record beneath the current operating state.</p>
          </div>
          <FormalBacktestReview
            key={run.key}
            run={run}
            selectedPeriod={syncedPeriod ?? undefined}
            onPeriodChange={setSyncedPeriod}
          />
        </EntityEvidenceSections>
      </div>
    </EntityWorkspace>
  );
}
