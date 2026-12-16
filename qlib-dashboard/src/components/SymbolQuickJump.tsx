import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { ArrowRight, Search, X } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { loadSecurityCatalog, type SecurityCatalog, type SecuritySymbol } from '@/lib/security-evidence';
import { cn } from '@/lib/utils';

type MarketScope = 'all' | 'us' | 'cn';

export interface QuickJumpItem {
  market: 'us' | 'cn';
  symbol: string;
  name: string;
  instrumentId: string;
  roles: string[];
  sourceInstruments: string[];
  formalEventCount: number;
  roleKind: 'candidate' | 'benchmark' | 'reference';
  roleLabel: string;
  formalTraded: boolean;
}

export interface SymbolQuickJumpProps {
  loadCatalog?: (market: 'us' | 'cn') => Promise<SecurityCatalog>;
}

const DEFAULT_PREVIEW_PER_MARKET = 8;
const MAX_MATCHES_PER_MARKET = 25;

function classifyRole(roles: string[]): { roleKind: QuickJumpItem['roleKind']; roleLabel: string } {
  if (roles.includes('selected_pool_candidate')) {
    return { roleKind: 'candidate', roleLabel: 'Selected pool' };
  }
  if (roles.includes('benchmark')) {
    return { roleKind: 'benchmark', roleLabel: 'Benchmark' };
  }
  return { roleKind: 'reference', roleLabel: 'Reference' };
}

function toQuickJumpItem(market: 'us' | 'cn', row: SecuritySymbol): QuickJumpItem {
  const { roleKind, roleLabel } = classifyRole(row.roles);
  return {
    market,
    symbol: row.symbol,
    name: row.name,
    instrumentId: row.instrument_id,
    roles: row.roles,
    sourceInstruments: row.source_instruments,
    formalEventCount: row.formal_event_count ?? 0,
    roleKind,
    roleLabel,
    formalTraded: row.roles.includes('formal_traded') || (row.formal_event_count ?? 0) > 0,
  };
}

function matchScore(item: QuickJumpItem, query: string): number {
  const sym = item.symbol.toLowerCase();
  const name = item.name.toLowerCase();
  const id = item.instrumentId.toLowerCase();
  const aliases = item.sourceInstruments.map((alias) => alias.toLowerCase());

  if (sym === query || aliases.includes(query)) return 0;
  if (sym.startsWith(query)) return 1;
  if (name === query) return 2;
  if (name.startsWith(query) || aliases.some((alias) => alias.startsWith(query))) return 3;
  if (sym.includes(query)) return 4;
  if (name.includes(query) || aliases.some((alias) => alias.includes(query)) || id.includes(query)) return 5;
  return -1;
}

function filterMarketItems(items: QuickJumpItem[], rawQuery: string): QuickJumpItem[] {
  const query = rawQuery.trim().toLowerCase();
  if (!query) {
    // Show benchmarks first, then first N candidates alphabetically for instant orientation.
    const sorted = [...items].sort((left, right) => {
      const rank = (kind: QuickJumpItem['roleKind']) => (kind === 'benchmark' ? 0 : kind === 'candidate' ? 1 : 2);
      const diff = rank(left.roleKind) - rank(right.roleKind);
      return diff !== 0 ? diff : left.symbol.localeCompare(right.symbol);
    });
    return sorted.slice(0, DEFAULT_PREVIEW_PER_MARKET);
  }

  const scored: Array<{ item: QuickJumpItem; score: number }> = [];
  for (const item of items) {
    const score = matchScore(item, query);
    if (score >= 0) scored.push({ item, score });
  }
  scored.sort((left, right) => {
    if (left.score !== right.score) return left.score - right.score;
    if (left.item.roleKind !== right.item.roleKind) {
      return left.item.roleKind === 'candidate' ? -1 : right.item.roleKind === 'candidate' ? 1 : 0;
    }
    return left.item.symbol.localeCompare(right.item.symbol);
  });
  return scored.slice(0, MAX_MATCHES_PER_MARKET).map((entry) => entry.item);
}

export function SymbolQuickJump({ loadCatalog = loadSecurityCatalog }: SymbolQuickJumpProps) {
  const navigate = useNavigate();
  const location = useLocation();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [scope, setScope] = useState<MarketScope>('all');
  const [activeIndex, setActiveIndex] = useState(0);
  const [loading, setLoading] = useState(false);
  const [catalogs, setCatalogs] = useState<{ us: QuickJumpItem[]; cn: QuickJumpItem[] }>({ us: [], cn: [] });
  const [loadedMarkets, setLoadedMarkets] = useState<{ us: boolean; cn: boolean }>({ us: false, cn: false });
  const [issues, setIssues] = useState<string[]>([]);

  const triggerRef = useRef<HTMLButtonElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const optionRefs = useRef<Map<string, HTMLButtonElement>>(new Map());

  const closeDialog = useCallback(() => {
    setOpen(false);
    setQuery('');
    setActiveIndex(0);
    window.requestAnimationFrame(() => triggerRef.current?.focus());
  }, []);

  // Dismiss and reset stale search state on any route change (e.g. Back/Forward or link navigation).
  useEffect(() => {
    setOpen(false);
    setQuery('');
    setActiveIndex(0);
  }, [location.pathname, location.search]);

  // Global Ctrl+K / Cmd+K shortcut; routes toggle-close through closeDialog().
  useEffect(() => {
    const handleGlobalKey = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        if (open) {
          closeDialog();
        } else {
          setOpen(true);
        }
      }
    };
    window.addEventListener('keydown', handleGlobalKey);
    return () => window.removeEventListener('keydown', handleGlobalKey);
  }, [open, closeDialog]);

  // Close on Escape anywhere in the window while open (matches MobileNavigation).
  useEffect(() => {
    if (!open) return undefined;
    const handleWindowEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        closeDialog();
      }
    };
    window.addEventListener('keydown', handleWindowEscape);
    return () => window.removeEventListener('keydown', handleWindowEscape);
  }, [open, closeDialog]);

  // Lazily load US & CN catalogs ONLY once the user opens quick-jump.
  useEffect(() => {
    if (!open) return undefined;
    const focusTimer = window.requestAnimationFrame(() => inputRef.current?.focus());

    if (loadedMarkets.us && loadedMarkets.cn) {
      return () => window.cancelAnimationFrame(focusTimer);
    }

    let active = true;
    setLoading(true);
    setIssues([]);

    void Promise.all([
      loadCatalog('us')
        .then((catalog) => ({ market: 'us' as const, items: catalog.symbols.map((row) => toQuickJumpItem('us', row)) }))
        .catch((error: unknown) => ({
          market: 'us' as const,
          error: error instanceof Error ? error.message : 'US catalog unavailable.',
        })),
      loadCatalog('cn')
        .then((catalog) => ({ market: 'cn' as const, items: catalog.symbols.map((row) => toQuickJumpItem('cn', row)) }))
        .catch((error: unknown) => ({
          market: 'cn' as const,
          error: error instanceof Error ? error.message : 'CN catalog unavailable.',
        })),
    ]).then((results) => {
      if (!active) return;
      const nextCatalogs = { us: [] as QuickJumpItem[], cn: [] as QuickJumpItem[] };
      const nextLoaded = { us: false, cn: false };
      const nextIssues: string[] = [];
      for (const result of results) {
        if ('items' in result) {
          nextCatalogs[result.market] = result.items;
          nextLoaded[result.market] = true;
        } else {
          nextIssues.push(result.error);
        }
      }
      setCatalogs(nextCatalogs);
      setLoadedMarkets(nextLoaded);
      setIssues(nextIssues);
      setLoading(false);
    });

    return () => {
      active = false;
      window.cancelAnimationFrame(focusTimer);
    };
  }, [open, loadedMarkets.us, loadedMarkets.cn, loadCatalog]);

  // Separate per-market groups; US and CN rows are never interleaved.
  const usMatches = useMemo(
    () => (scope === 'cn' ? [] : filterMarketItems(catalogs.us, query)),
    [catalogs.us, query, scope],
  );
  const cnMatches = useMemo(
    () => (scope === 'us' ? [] : filterMarketItems(catalogs.cn, query)),
    [catalogs.cn, query, scope],
  );

  const orderedItems = useMemo(
    () => [...usMatches, ...cnMatches],
    [usMatches, cnMatches],
  );

  useEffect(() => {
    setActiveIndex(0);
  }, [query, scope, open]);

  const clampedIndex = orderedItems.length > 0 ? Math.min(activeIndex, orderedItems.length - 1) : -1;
  const activeItem = clampedIndex >= 0 ? orderedItems[clampedIndex] : null;

  useEffect(() => {
    if (!open || !activeItem) return;
    const key = `${activeItem.market}:${activeItem.symbol}`;
    const el = optionRefs.current.get(key);
    if (el && typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({ block: 'nearest' });
    }
  }, [open, activeItem]);

  const navigateToItem = useCallback((item: QuickJumpItem) => {
    setOpen(false);
    setQuery('');
    setActiveIndex(0);
    navigate(`/securities/${item.market}/${encodeURIComponent(item.symbol)}`);
  }, [navigate]);

  const handleKeyDown = (event: React.KeyboardEvent) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      closeDialog();
      return;
    }
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      if (orderedItems.length > 0) {
        setActiveIndex((prev) => (prev + 1) % orderedItems.length);
      }
      return;
    }
    if (event.key === 'ArrowUp') {
      event.preventDefault();
      if (orderedItems.length > 0) {
        setActiveIndex((prev) => (prev - 1 + orderedItems.length) % orderedItems.length);
      }
      return;
    }
    if (event.key === 'Enter' && event.target === inputRef.current && activeItem) {
      event.preventDefault();
      navigateToItem(activeItem);
    }
  };

  const renderGroup = (
    market: 'us' | 'cn',
    title: string,
    items: QuickJumpItem[],
    indexOffset: number,
  ) => {
    if (!items.length) return null;
    return (
      <div key={market} className="space-y-1" data-testid={`quick-jump-group-${market}`}>
        <div className="flex items-center justify-between px-2 pt-2 pb-1">
          <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-muted-foreground">
            {title}
          </span>
          <span className="text-[10px] text-muted-foreground tabular-nums">
            {query.trim() ? `${items.length} matches` : `${catalogs[market].length} instruments`}
          </span>
        </div>
        {items.map((item, localIdx) => {
          const flatIndex = indexOffset + localIdx;
          const isActive = flatIndex === clampedIndex;
          const optionId = `quick-jump-option-${item.market}-${item.symbol}`;
          const refKey = `${item.market}:${item.symbol}`;
          return (
            <button
              key={refKey}
              id={optionId}
              ref={(node) => {
                if (node) optionRefs.current.set(refKey, node);
                else optionRefs.current.delete(refKey);
              }}
              type="button"
              role="option"
              aria-selected={isActive}
              data-testid={`quick-jump-option-${item.market}-${item.symbol}`}
              onMouseEnter={() => setActiveIndex(flatIndex)}
              onClick={() => navigateToItem(item)}
              className={cn(
                'flex min-h-11 w-full items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs transition-colors',
                isActive ? 'bg-primary/10 text-foreground' : 'hover:bg-muted/50',
              )}
            >
              <span className="flex min-w-0 items-center gap-2">
                <Badge variant="outline" className="shrink-0 font-mono text-[10px] uppercase">
                  {item.market.toUpperCase()}
                </Badge>
                <span className="shrink-0 font-mono text-sm font-semibold">{item.symbol}</span>
                {item.name && item.name !== item.symbol && (
                  <span className="truncate text-muted-foreground" title={item.name}>
                    {item.name}
                  </span>
                )}
              </span>
              <span className="flex shrink-0 items-center gap-1.5">
                {item.formalTraded && (
                  <span className="hidden rounded border border-primary/25 bg-primary/5 px-1.5 py-0.5 text-[10px] font-medium text-primary sm:inline-flex">
                    Formal traded
                  </span>
                )}
                <Badge
                  variant={item.roleKind === 'benchmark' ? 'info' : item.roleKind === 'candidate' ? 'secondary' : 'muted'}
                  className="text-[10px]"
                >
                  {item.roleLabel}
                </Badge>
                <ArrowRight className="h-3.5 w-3.5 text-muted-foreground" aria-hidden="true" />
              </span>
            </button>
          );
        })}
      </div>
    );
  };

  return (
    <>
      <Button
        ref={triggerRef}
        type="button"
        variant="outline"
        size="sm"
        onClick={() => setOpen(true)}
        data-testid="symbol-quick-jump-trigger"
        aria-label="Search symbols"
        aria-haspopup="dialog"
        aria-expanded={open}
        className="h-9 min-w-9 gap-2 px-2.5 text-xs text-muted-foreground hover:text-foreground"
      >
        <Search className="h-4 w-4 shrink-0" aria-hidden="true" />
        <span className="hidden sm:inline">Jump to symbol</span>
        <kbd className="hidden rounded border bg-muted/60 px-1.5 py-0.5 font-mono text-[10px] font-medium text-muted-foreground md:inline-block">
          Ctrl K
        </kbd>
      </Button>

      {open && (
        <div
          className="fixed inset-0 z-[70] flex items-start justify-center p-3 pt-[10vh] sm:p-4 sm:pt-[12vh]"
          role="dialog"
          aria-modal="true"
          aria-label="Jump to symbol"
          data-testid="symbol-quick-jump-dialog"
          onKeyDown={handleKeyDown}
        >
          <button
            type="button"
            tabIndex={-1}
            className="fixed inset-0 bg-black/55 backdrop-blur-[1px]"
            onClick={closeDialog}
            aria-label="Close symbol search"
          />
          <div className="ae-surface relative z-10 flex max-h-[76vh] w-full max-w-xl flex-col overflow-hidden bg-popover shadow-popover">
            <div className="flex items-center gap-2 border-b border-border/80 px-3 py-2.5">
              <Search className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
              <input
                ref={inputRef}
                type="text"
                role="combobox"
                aria-expanded="true"
                aria-controls="symbol-quick-jump-listbox"
                aria-activedescendant={activeItem ? `quick-jump-option-${activeItem.market}-${activeItem.symbol}` : undefined}
                aria-label="Search US and CN tickers or names"
                data-testid="symbol-quick-jump-input"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="Search US87 or CN130 tickers, names, or benchmarks…"
                className="min-h-9 min-w-0 flex-1 bg-transparent text-sm text-foreground placeholder:text-muted-foreground focus:outline-none focus-visible:ring-0"
              />
              <Button
                type="button"
                variant="ghost"
                size="icon"
                className="h-9 w-9 shrink-0"
                onClick={closeDialog}
                aria-label="Close symbol search"
              >
                <X className="h-4 w-4" aria-hidden="true" />
              </Button>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border/70 bg-muted/25 px-3 py-2">
              <div role="group" aria-label="Filter symbol search by market" className="flex items-center gap-1">
                {(['all', 'us', 'cn'] as const).map((candidate) => (
                  <button
                    key={candidate}
                    type="button"
                    aria-pressed={scope === candidate}
                    data-testid={`quick-jump-scope-${candidate}`}
                    onClick={() => setScope(candidate)}
                    className={cn(
                      'min-h-8 rounded-md border px-2.5 text-[11px] font-semibold transition-colors',
                      scope === candidate
                        ? 'border-primary/40 bg-primary/10 text-foreground'
                        : 'border-border bg-card text-muted-foreground hover:text-foreground',
                    )}
                  >
                    {candidate === 'all' ? 'All (separated)' : candidate === 'us' ? 'US only' : 'CN only'}
                  </button>
                ))}
              </div>
              <span className="text-[11px] text-muted-foreground">
                Markets stay separated · research only
              </span>
            </div>

            <div
              id="symbol-quick-jump-listbox"
              role="listbox"
              aria-label="Matching instruments"
              className="min-h-0 flex-1 overflow-y-auto px-2 pb-3"
            >
              {loading ? (
                <p role="status" className="px-3 py-8 text-center text-xs text-muted-foreground">
                  Loading governed market catalogs…
                </p>
              ) : (
                <>
                  {issues.length > 0 && (
                    <p role="alert" className="mx-2 mt-2 rounded-md border border-warning/30 bg-warning/10 px-2.5 py-2 text-xs text-warning">
                      {issues.join(' ')}
                    </p>
                  )}
                  {orderedItems.length === 0 ? (
                    <p className="px-3 py-8 text-center text-xs text-muted-foreground" data-testid="quick-jump-empty">
                      No governed instruments match &ldquo;{query.trim()}&rdquo;.
                    </p>
                  ) : (
                    <div className="divide-y divide-border/70">
                      {renderGroup('us', 'US market', usMatches, 0)}
                      {renderGroup('cn', 'China (A-shares)', cnMatches, usMatches.length)}
                    </div>
                  )}
                </>
              )}
            </div>

            <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-border/70 bg-muted/20 px-3 py-2 text-[11px] text-muted-foreground">
              <span>↑↓ navigate · Enter open · Esc close</span>
              <Link
                to="/research?section=universe"
                onClick={() => {
                  setOpen(false);
                  setQuery('');
                  setActiveIndex(0);
                }}
                className="font-medium text-primary underline underline-offset-2"
              >
                Browse full US87 / CN130 universe
              </Link>
            </footer>
          </div>
        </div>
      )}
    </>
  );
}
