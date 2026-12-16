/**
 * Canvas colors cannot resolve CSS custom properties, so the semantic foundation
 * tokens are read once per theme change and converted to concrete color strings.
 * Fallbacks mirror the light/dark token values in `index.css`; they exist only
 * for environments (canvas, jsdom) where computed style tokens are unavailable.
 */
/**
 * Fixed categorical order for model-attributed series (markers and future
 * overlays). The order is validated with the data-viz palette method against
 * the project's own `--chart-*` tokens: adjacent CVD separation >= 8 and
 * normal-vision separation >= 15 in both modes. `chart-2` is deliberately not
 * in the first five slots because its light token sits below the chroma floor;
 * `chart-1` is last so a model hue rarely collides with the instrument line.
 * Assign by model identity, never by list position or rank.
 */
export const MODEL_SERIES_TOKENS = ['chart-4', 'chart-6', 'chart-3', 'chart-5', 'chart-1'] as const;

/**
 * Fixed categorical order for governed chart indicators, deliberately distinct
 * from `MODEL_SERIES_TOKENS` and from the `positive`/`negative` polarity cues.
 * Validated with the data-viz palette method against the project's own
 * light card `#ffffff` and dark card `#141820` surfaces: light adjacent CVD
 * Delta E 14.5 and normal-vision Delta E 19.1; dark adjacent CVD Delta E 8.2
 * and normal-vision Delta E 16.5. Every slot clears the 3:1 contrast floor in
 * both modes. Dark is a separately selected set, not an automatic flip.
 * Assignment follows the indicator family, never list position or rank.
 */
export const INDICATOR_SERIES_TOKENS = [
  'indicator-1',
  'indicator-2',
  'indicator-3',
  'indicator-4',
] as const;

/**
 * Fixed categorical order for same-market comparison instruments, deliberately
 * distinct from the model and indicator orders and from the positive/negative
 * status cues. Validated with the data-viz palette method against the project's
 * light card `#ffffff` and dark card `#141820` surfaces: both modes pass the
 * lightness band, chroma floor, adjacent CVD separation (all-pairs >= 8),
 * normal-vision floor (all-pairs >= 15) and 3:1 contrast. Dark is a separately
 * selected set, not an automatic flip. Compared instruments also render dashed
 * while model overlays stay solid, so the two families never rely on hue alone.
 * Assignment is by the stable slot captured when an entity is added; removing a
 * neighbour never repaints the survivors.
 */
export const ENTITY_SERIES_TOKENS = [
  'entity-1',
  'entity-2',
  'entity-3',
  'entity-4',
] as const;

const MODEL_SERIES_FALLBACKS: Readonly<Record<'light' | 'dark', readonly string[]>> = {
  light: [
    'hsl(22, 88%, 46%)',
    'hsl(199, 75%, 38%)',
    'hsl(38, 95%, 37%)',
    'hsl(329, 55%, 48%)',
    'hsl(210, 90%, 40%)',
  ],
  dark: [
    'hsl(15, 89%, 41%)',
    'hsl(194, 74%, 43%)',
    'hsl(66, 75%, 35%)',
    'hsl(329, 86%, 60%)',
    'hsl(236, 74%, 67%)',
  ],
};

const INDICATOR_SERIES_FALLBACKS: Readonly<Record<'light' | 'dark', readonly string[]>> = {
  light: [
    'hsl(171, 60%, 40%)',
    'hsl(238, 80%, 51%)',
    'hsl(295, 55%, 36%)',
    'hsl(290, 61%, 61%)',
  ],
  dark: [
    'hsl(307, 86%, 53%)',
    'hsl(146, 59%, 43%)',
    'hsl(39, 69%, 38%)',
    'hsl(341, 52%, 56%)',
  ],
};

const ENTITY_SERIES_FALLBACKS: Readonly<Record<'light' | 'dark', readonly string[]>> = {
  light: [
    'hsl(275, 95%, 52%)',
    'hsl(205, 95%, 52%)',
    'hsl(325, 95%, 64%)',
    'hsl(75, 95%, 32%)',
  ],
  dark: [
    'hsl(275, 95%, 50%)',
    'hsl(205, 95%, 38%)',
    'hsl(325, 80%, 42%)',
    'hsl(75, 70%, 26%)',
  ],
};

export interface ChartTheme {
  text: string;
  grid: string;
  border: string;
  crosshair: string;
  /** Instrument/primary series line. */
  primary: string;
  /** Market baseline comparison line. */
  baseline: string;
  candleUp: string;
  candleDown: string;
  volumeUp: string;
  volumeDown: string;
  /** Buy/increase marker. */
  positive: string;
  /** Sell/decrease marker. */
  negative: string;
  /**
   * Concrete model-series colors in `MODEL_SERIES_TOKENS` order. Canvas cannot
   * resolve CSS custom properties, so these are read and converted per theme.
   */
  modelSeries: readonly string[];
  /**
   * Concrete indicator colors in `INDICATOR_SERIES_TOKENS` order. Kept distinct
   * from model identity and from positive/negative polarity.
   */
  indicatorSeries: readonly string[];
  /**
   * Concrete comparison-instrument colors in `ENTITY_SERIES_TOKENS` order.
   * Selected and validated per mode, never auto-flipped.
   */
  entitySeries: readonly string[];
}

function token(name: string): string {
  try {
    const raw = getComputedStyle(document.documentElement).getPropertyValue(`--${name}`).trim();
    return raw;
  } catch {
    return '';
  }
}

/** Convert a space-separated HSL token (`220 16% 90%`) into a canvas color. */
function hsl(raw: string, fallback: string): string {
  if (!raw) return fallback;
  const normalized = raw.includes(',') ? raw : raw.split(/\s+/).join(', ');
  return `hsl(${normalized})`;
}

function hsla(raw: string, alpha: number, fallback: string): string {
  if (!raw) return fallback;
  const parts = raw.replace(/,/g, ' ').split(/\s+/).filter(Boolean);
  if (parts.length < 3) return fallback;
  return `hsla(${parts[0]}, ${parts[1]}, ${parts[2]}, ${alpha})`;
}

const TOKEN_FALLBACKS: Readonly<Record<'light' | 'dark', Readonly<Record<string, string>>>> = {
  light: {
    primary: '221 83% 48%',
    positive: '152 62% 28%',
    negative: '0 68% 43%',
    warning: '30 90% 30%',
    info: '255 62% 48%',
    'muted-foreground': '220 10% 38%',
    border: '220 16% 87%',
    card: '0 0% 100%',
    'chart-1': '210 90% 40%',
    'chart-2': '173 85% 27%',
    'chart-3': '38 95% 37%',
    'chart-4': '22 88% 46%',
    'chart-5': '329 55% 48%',
    'chart-6': '199 75% 38%',
    'chart-grid': '220 16% 90%',
    'chart-axis': '220 9% 42%',
    'indicator-1': '171 60% 40%',
    'indicator-2': '238 80% 51%',
    'indicator-3': '295 55% 36%',
    'indicator-4': '290 61% 61%',
    'entity-1': '275 95% 52%',
    'entity-2': '205 95% 52%',
    'entity-3': '325 95% 64%',
    'entity-4': '75 95% 32%',
  },
  dark: {
    primary: '215 88% 67%',
    positive: '152 52% 58%',
    negative: '0 78% 68%',
    warning: '38 92% 62%',
    info: '255 78% 76%',
    'muted-foreground': '218 13% 68%',
    border: '222 17% 19%',
    card: '224 22% 10%',
    'chart-1': '236 74% 67%',
    'chart-2': '172 55% 50%',
    'chart-3': '66 75% 35%',
    'chart-4': '15 89% 41%',
    'chart-5': '329 86% 60%',
    'chart-6': '194 74% 43%',
    'chart-grid': '220 14% 17%',
    'chart-axis': '217 12% 66%',
    'indicator-1': '307 86% 53%',
    'indicator-2': '146 59% 43%',
    'indicator-3': '39 69% 38%',
    'indicator-4': '341 52% 56%',
    'entity-1': '275 95% 50%',
    'entity-2': '205 95% 38%',
    'entity-3': '325 80% 42%',
    'entity-4': '75 70% 26%',
  },
};

export function isDarkTheme(): boolean {
  return typeof document !== 'undefined' && document.documentElement.classList.contains('dark');
}

/**
 * Resolve a semantic CSS custom property (e.g. `chart-1`, `primary`, `indicator-3`)
 * into a concrete canvas-safe `hsl(...)` or `hsla(...)` color string.
 */
export function resolveCssTokenColor(tokenName: string, isDark: boolean, alpha?: number): string {
  const mode = isDark ? 'dark' : 'light';
  const fallbackRaw = TOKEN_FALLBACKS[mode][tokenName] ?? TOKEN_FALLBACKS[mode]['chart-1'];
  const raw = token(tokenName) || fallbackRaw;
  if (typeof alpha === 'number') {
    const fallbackParts = fallbackRaw.split(/\s+/);
    const fallbackHsla = `hsla(${fallbackParts[0]}, ${fallbackParts[1]}, ${fallbackParts[2]}, ${alpha})`;
    return hsla(raw, alpha, fallbackHsla);
  }
  const fallbackHsl = `hsl(${fallbackRaw.split(/\s+/).join(', ')})`;
  return hsl(raw, fallbackHsl);
}

export function chartTheme(isDark: boolean): ChartTheme {
  const mode = isDark ? 'dark' : 'light';
  const modelFallbacks = MODEL_SERIES_FALLBACKS[mode];
  const indicatorFallbacks = INDICATOR_SERIES_FALLBACKS[mode];
  const entityFallbacks = ENTITY_SERIES_FALLBACKS[mode];
  return {
    text: hsl(token('chart-axis'), isDark ? '#94a3b8' : '#64748b'),
    grid: hsl(token('chart-grid'), isDark ? 'rgba(255, 255, 255, 0.08)' : 'rgba(15, 23, 42, 0.07)'),
    border: hsl(token('border'), isDark ? 'rgba(255, 255, 255, 0.14)' : 'rgba(15, 23, 42, 0.14)'),
    crosshair: hsl(token('chart-axis'), isDark ? '#94a3b8' : '#64748b'),
    primary: hsl(token('chart-1'), isDark ? 'hsl(236, 74%, 67%)' : 'hsl(210, 90%, 40%)'),
    baseline: hsl(token('chart-2'), isDark ? 'hsl(172, 55%, 50%)' : 'hsl(173, 85%, 27%)'),
    candleUp: hsl(token('positive'), isDark ? 'hsl(152, 52%, 58%)' : 'hsl(152, 62%, 28%)'),
    candleDown: hsl(token('negative'), isDark ? 'hsl(0, 78%, 68%)' : 'hsl(0, 68%, 43%)'),
    volumeUp: hsla(token('positive'), 0.4, isDark ? 'rgba(84, 196, 148, 0.4)' : 'rgba(5, 150, 105, 0.4)'),
    volumeDown: hsla(token('negative'), 0.4, isDark ? 'rgba(242, 128, 128, 0.4)' : 'rgba(225, 29, 72, 0.4)'),
    positive: hsl(token('positive'), isDark ? 'hsl(152, 52%, 58%)' : 'hsl(152, 62%, 28%)'),
    negative: hsl(token('negative'), isDark ? 'hsl(0, 78%, 68%)' : 'hsl(0, 68%, 43%)'),
    modelSeries: MODEL_SERIES_TOKENS.map((name, index) => hsl(token(name), modelFallbacks[index] ?? modelFallbacks[0])),
    indicatorSeries: INDICATOR_SERIES_TOKENS.map(
      (name, index) => hsl(token(name), indicatorFallbacks[index] ?? indicatorFallbacks[0]),
    ),
    entitySeries: ENTITY_SERIES_TOKENS.map(
      (name, index) => hsl(token(name), entityFallbacks[index] ?? entityFallbacks[0]),
    ),
  };
}
