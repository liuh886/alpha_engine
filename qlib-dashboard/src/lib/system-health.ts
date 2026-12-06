export type SystemHealthState = 'current' | 'delayed' | 'blocked' | 'inconsistent' | 'not_applicable';
export type ModelDataHealthState = SystemHealthState | 'scoped_blocked';

export interface ModelDataComponentHealth {
  component_id: string;
  market: string;
  kind: string;
  status: string;
  evidence_cutoff: string | null;
  ready_symbols: number;
  total_symbols: number;
  missing_symbols: string[];
  blocker_reasons: string[];
}

export interface ModelDataProfileHealth {
  profile_id: string;
  market: string;
  pool_id: string;
  status: string;
  blockers: string[];
}

export interface SystemHealthMarket {
  market: string;
  state: SystemHealthState;
  market_expected_cutoff: string | null;
  market_expected_cutoff_source: string;
  provider_cutoff: string | null;
  provider_cutoff_source: string;
  provider_lag_sessions: number | null;
  provider_lag_exact: boolean;
  provider_formal_consistency: SystemHealthState;
}

export interface SystemHealthStrategy {
  strategy_id: string;
  model_version_id: string;
  market: string;
  state: SystemHealthState;
  market_expected_cutoff: string | null;
  provider_cutoff: string | null;
  formal_cutoff: string | null;
  model_data_cutoff: string | null;
  model_data_binding: 'not_declared';
  factor_cutoff: string | null;
  observation_state?: string;
  last_signal_evaluation: string | null;
  last_signal_change: string | null;
  delivery_state: SystemHealthState;
  delivery_status: string | null;
  stages: Record<'provider' | 'formal' | 'model_data' | 'factor' | 'signal' | 'delivery', SystemHealthState>;
  formal_bundle_id: string;
  formal_run_id: string;
}

export interface SystemHealthSnapshot {
  schema_version: '1.0.0';
  generated_at: string;
  state: SystemHealthState;
  markets: SystemHealthMarket[];
  strategies: SystemHealthStrategy[];
  deployment: {
    state: SystemHealthState;
    expected_commit_sha: string | null;
    workflow_run_id: string | null;
    live_acceptance: string;
    receipt: 'deployment.json';
  };
  model_data: {
    state: ModelDataHealthState;
    scope: 'research_training_profiles';
    evidence_cutoff: string | null;
    bundle_id: string | null;
    summary: {
      component_count: number;
      ready_component_count: number;
      partial_component_count: number;
      blocked_component_count: number;
      ready_training_profile_count: number;
      blocked_training_profile_count: number;
      scoped_blocked_training_profile_count?: number;
    };
    ready_training_profiles?: string[];
    blocked_training_profiles?: string[];
    scoped_blocked_training_profiles?: string[];
    components?: ModelDataComponentHealth[];
    profiles?: ModelDataProfileHealth[];
  };
  research_only: true;
  trade_ready: false;
}

export interface LiveSystemHealth {
  health: SystemHealthSnapshot | null;
  status: SystemHealthState | 'unknown';
  deploymentStatus: SystemHealthState | 'unknown';
  message: string;
}

const STATES = new Set<SystemHealthState>(['current', 'delayed', 'blocked', 'inconsistent', 'not_applicable']);
const MODEL_DATA_STATES = new Set<ModelDataHealthState>([
  'current',
  'delayed',
  'blocked',
  'scoped_blocked',
  'inconsistent',
  'not_applicable',
]);

const STATE_LABELS: Record<ModelDataHealthState, string> = {
  current: 'Current',
  delayed: 'Delayed',
  blocked: 'Blocked',
  scoped_blocked: 'Scoped blocked',
  inconsistent: 'Inconsistent',
  not_applicable: 'Not applicable',
};

/**
 * One severity vocabulary for source health. Retained payloads keep their
 * lower-case state ids; operators see the same words as strategy observations
 * instead of a second "degraded" label.
 */
export function systemStateLabel(state: string): string {
  return STATE_LABELS[state as ModelDataHealthState] ?? state;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function state(value: unknown, label: string): SystemHealthState {
  if (typeof value !== 'string' || !STATES.has(value as SystemHealthState)) {
    throw new Error(`Invalid system-health state: ${label}.`);
  }
  return value as SystemHealthState;
}

function modelDataState(value: unknown, label: string): ModelDataHealthState {
  if (typeof value !== 'string' || !MODEL_DATA_STATES.has(value as ModelDataHealthState)) {
    throw new Error(`Invalid system-health state: ${label}.`);
  }
  return value as ModelDataHealthState;
}

function stringList(value: unknown): string[] | undefined {
  if (value === undefined) return undefined;
  if (!Array.isArray(value)) throw new Error('System health string list is invalid.');
  return value.filter((item): item is string => typeof item === 'string' && item.length > 0);
}

function parseModelDataComponents(value: unknown): ModelDataComponentHealth[] | undefined {
  if (value === undefined) return undefined;
  if (!Array.isArray(value)) throw new Error('System health model-data components are invalid.');
  return value.map((item, index) => {
    if (!isObject(item)) throw new Error(`System health model-data component ${index} is invalid.`);
    return {
      component_id: String(item.component_id ?? ''),
      market: String(item.market ?? ''),
      kind: String(item.kind ?? ''),
      status: String(item.status ?? ''),
      evidence_cutoff: nullableString(item.evidence_cutoff),
      ready_symbols: typeof item.ready_symbols === 'number' ? item.ready_symbols : 0,
      total_symbols: typeof item.total_symbols === 'number' ? item.total_symbols : 0,
      missing_symbols: stringList(item.missing_symbols) ?? [],
      blocker_reasons: stringList(item.blocker_reasons) ?? [],
    };
  });
}

function parseModelDataProfiles(value: unknown): ModelDataProfileHealth[] | undefined {
  if (value === undefined) return undefined;
  if (!Array.isArray(value)) throw new Error('System health model-data profiles are invalid.');
  return value.map((item, index) => {
    if (!isObject(item)) throw new Error(`System health model-data profile ${index} is invalid.`);
    return {
      profile_id: String(item.profile_id ?? ''),
      market: String(item.market ?? ''),
      pool_id: String(item.pool_id ?? ''),
      status: String(item.status ?? ''),
      blockers: stringList(item.blockers) ?? [],
    };
  });
}

function nullableString(value: unknown): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null;
}

export function parseSystemHealth(value: unknown): SystemHealthSnapshot {
  if (!isObject(value)
    || value.schema_version !== '1.0.0'
    || value.research_only !== true
    || value.trade_ready !== false
    || !Array.isArray(value.markets)
    || !Array.isArray(value.strategies)
    || !isObject(value.deployment)
    || !isObject(value.model_data)) {
    throw new Error('System health contract is invalid.');
  }
  const markets = value.markets.map((item, index) => {
    if (!isObject(item)) throw new Error(`System health market ${index} is invalid.`);
    return {
      market: String(item.market ?? ''),
      state: state(item.state, `market ${index}`),
      market_expected_cutoff: nullableString(item.market_expected_cutoff),
      market_expected_cutoff_source: String(item.market_expected_cutoff_source ?? ''),
      provider_cutoff: nullableString(item.provider_cutoff),
      provider_cutoff_source: String(item.provider_cutoff_source ?? ''),
      provider_lag_sessions: typeof item.provider_lag_sessions === 'number' ? item.provider_lag_sessions : null,
      provider_lag_exact: item.provider_lag_exact === true,
      provider_formal_consistency: state(item.provider_formal_consistency, `market consistency ${index}`),
    };
  });
  const strategies = value.strategies.map((item, index) => {
    if (!isObject(item) || !isObject(item.stages)) throw new Error(`System health strategy ${index} is invalid.`);
    if (item.model_data_binding !== undefined && item.model_data_binding !== 'not_declared') {
      throw new Error(`System health model-data binding ${index} is invalid.`);
    }
    const stages = item.stages;
    return {
      strategy_id: String(item.strategy_id ?? ''),
      model_version_id: String(item.model_version_id ?? ''),
      market: String(item.market ?? ''),
      state: state(item.state, `strategy ${index}`),
      market_expected_cutoff: nullableString(item.market_expected_cutoff),
      provider_cutoff: nullableString(item.provider_cutoff),
      formal_cutoff: nullableString(item.formal_cutoff),
      model_data_cutoff: nullableString(item.model_data_cutoff),
      model_data_binding: 'not_declared' as const,
      factor_cutoff: nullableString(item.factor_cutoff),
      observation_state: nullableString(item.observation_state) ?? undefined,
      last_signal_evaluation: nullableString(item.last_signal_evaluation),
      last_signal_change: nullableString(item.last_signal_change),
      delivery_state: state(item.delivery_state, `delivery ${index}`),
      delivery_status: nullableString(item.delivery_status),
      stages: {
        provider: state(stages.provider, `provider ${index}`),
        formal: state(stages.formal, `formal ${index}`),
        model_data: state(stages.model_data, `model_data ${index}`),
        factor: state(stages.factor, `factor ${index}`),
        signal: state(stages.signal, `signal ${index}`),
        delivery: state(stages.delivery, `delivery ${index}`),
      },
      formal_bundle_id: String(item.formal_bundle_id ?? ''),
      formal_run_id: String(item.formal_run_id ?? ''),
    };
  });
  if (markets.length === 0 || strategies.length === 0) throw new Error('System health records are empty.');
  if (value.model_data.scope !== undefined && value.model_data.scope !== 'research_training_profiles') {
    throw new Error('System health model-data scope is invalid.');
  }
  return {
    schema_version: '1.0.0',
    generated_at: String(value.generated_at ?? ''),
    state: state(value.state, 'root'),
    markets,
    strategies,
    deployment: {
      state: state(value.deployment.state, 'deployment'),
      expected_commit_sha: nullableString(value.deployment.expected_commit_sha),
      workflow_run_id: nullableString(value.deployment.workflow_run_id),
      live_acceptance: String(value.deployment.live_acceptance ?? ''),
      receipt: 'deployment.json',
    },
    model_data: {
      state: modelDataState(value.model_data.state, 'model_data'),
      scope: 'research_training_profiles',
      evidence_cutoff: nullableString(value.model_data.evidence_cutoff),
      bundle_id: nullableString(value.model_data.bundle_id),
      summary: {
        component_count: Number(isObject(value.model_data.summary) ? value.model_data.summary.component_count ?? 0 : 0),
        ready_component_count: Number(isObject(value.model_data.summary) ? value.model_data.summary.ready_component_count ?? 0 : 0),
        partial_component_count: Number(isObject(value.model_data.summary) ? value.model_data.summary.partial_component_count ?? 0 : 0),
        blocked_component_count: Number(isObject(value.model_data.summary) ? value.model_data.summary.blocked_component_count ?? 0 : 0),
        ready_training_profile_count: Number(isObject(value.model_data.summary) ? value.model_data.summary.ready_training_profile_count ?? 0 : 0),
        blocked_training_profile_count: Number(isObject(value.model_data.summary) ? value.model_data.summary.blocked_training_profile_count ?? 0 : 0),
        ...(isObject(value.model_data.summary) && typeof value.model_data.summary.scoped_blocked_training_profile_count === 'number'
          ? { scoped_blocked_training_profile_count: value.model_data.summary.scoped_blocked_training_profile_count }
          : {}),
      },
      ...(value.model_data.ready_training_profiles !== undefined
        ? { ready_training_profiles: stringList(value.model_data.ready_training_profiles) }
        : {}),
      ...(value.model_data.blocked_training_profiles !== undefined
        ? { blocked_training_profiles: stringList(value.model_data.blocked_training_profiles) }
        : {}),
      ...(value.model_data.scoped_blocked_training_profiles !== undefined
        ? { scoped_blocked_training_profiles: stringList(value.model_data.scoped_blocked_training_profiles) }
        : {}),
      ...(value.model_data.components !== undefined
        ? { components: parseModelDataComponents(value.model_data.components) }
        : {}),
      ...(value.model_data.profiles !== undefined
        ? { profiles: parseModelDataProfiles(value.model_data.profiles) }
        : {}),
    },
    research_only: true,
    trade_ready: false,
  };
}

function assetUrl(path: string): string {
  const base = import.meta.env.BASE_URL.endsWith('/') ? import.meta.env.BASE_URL : `${import.meta.env.BASE_URL}/`;
  return `${base}${path}`;
}

async function deploymentState(health: SystemHealthSnapshot): Promise<SystemHealthState | 'unknown'> {
  if (!health.deployment.expected_commit_sha) return 'not_applicable';
  try {
    const response = await fetch(assetUrl('deployment.json'), { cache: 'no-cache' });
    if (!response.ok) return 'unknown';
    const receipt = await response.json() as unknown;
    if (!isObject(receipt) || typeof receipt.commit_sha !== 'string') return 'inconsistent';
    return receipt.commit_sha === health.deployment.expected_commit_sha ? 'current' : 'inconsistent';
  } catch {
    return 'unknown';
  }
}

export async function fetchSystemHealth(): Promise<LiveSystemHealth> {
  try {
    const response = await fetch(assetUrl('data/strategy-operations/system-health.json'), { cache: 'no-cache' });
    if (!response.ok) {
      return { health: null, status: 'unknown', deploymentStatus: 'unknown', message: `System health is unavailable (${response.status}).` };
    }
    const health = parseSystemHealth(await response.json() as unknown);
    const deploymentStatus = await deploymentState(health);
    const status = health.state;
    const delayed = health.markets.filter((row) => row.state === 'delayed').map((row) => row.market.toUpperCase());
    const message = status === 'current'
      ? 'All applicable runtime stages are current; research training-data readiness is reported separately.'
      : status === 'delayed'
        ? `Pipeline is internally consistent but delayed${delayed.length ? ` in ${delayed.join(' / ')}` : ''}.`
        : status === 'blocked'
          ? 'At least one governed pipeline stage is blocked.'
          : status === 'inconsistent'
            ? 'Governed pipeline watermarks disagree; publication should fail closed.'
            : 'No runtime health evaluation applies to this build.';
    return { health, status, deploymentStatus, message };
  } catch (error) {
    return { health: null, status: 'unknown', deploymentStatus: 'unknown', message: error instanceof Error ? error.message : 'System health request failed.' };
  }
}
