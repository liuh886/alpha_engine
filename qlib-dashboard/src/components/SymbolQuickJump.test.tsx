import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { SymbolQuickJump } from './SymbolQuickJump';
import type { SecurityCatalog } from '@/lib/security-evidence';

const SHA64 = 'b'.repeat(64);

function makeUsCatalog(): SecurityCatalog {
  return {
    market: 'us',
    cutoff: '2026-11-19',
    provider_manifest_sha256: SHA64,
    formal_bindings: [],
    benchmark: 'QQQ',
    symbols: [
      {
        symbol: 'AAPL',
        name: 'AAPL',
        instrument_id: 'us:AAPL',
        path: 'symbols/AAPL.json',
        sha256: SHA64,
        source_sha256: SHA64,
        source_instruments: [],
        roles: ['selected_pool_candidate'],
        formal_event_count: 0,
      },
      {
        symbol: 'NVDA',
        name: 'NVDA',
        instrument_id: 'us:NVDA',
        path: 'symbols/NVDA.json',
        sha256: SHA64,
        source_sha256: SHA64,
        source_instruments: ['NVDA'],
        roles: ['selected_pool_candidate', 'formal_traded'],
        formal_event_count: 2,
      },
      {
        symbol: 'QQQ',
        name: 'QQQ',
        instrument_id: 'us:QQQ',
        path: 'symbols/QQQ.json',
        sha256: SHA64,
        source_sha256: SHA64,
        source_instruments: ['QQQ'],
        roles: ['benchmark', 'formal_traded'],
        formal_event_count: 48,
      },
    ],
  };
}

function makeCnCatalog(): SecurityCatalog {
  return {
    market: 'cn',
    cutoff: '2026-11-27',
    provider_manifest_sha256: SHA64,
    formal_bindings: [],
    benchmark: '000300',
    symbols: [
      {
        symbol: '002594',
        name: 'BYD',
        instrument_id: 'cn:002594',
        path: 'symbols/002594.json',
        sha256: SHA64,
        source_sha256: SHA64,
        source_instruments: ['002594', 'BYD'],
        roles: ['selected_pool_candidate', 'formal_traded'],
        formal_event_count: 115,
      },
      {
        symbol: '000300',
        name: '000300',
        instrument_id: 'cn:000300',
        path: 'symbols/000300.json',
        sha256: SHA64,
        source_sha256: SHA64,
        source_instruments: [],
        roles: ['benchmark'],
        formal_event_count: 0,
      },
    ],
  };
}

describe('SymbolQuickJump', () => {
  it('issues zero catalog requests until opened and separates US and CN groups', async () => {
    const loadCatalog = vi.fn(async (market: 'us' | 'cn') =>
      market === 'us' ? makeUsCatalog() : makeCnCatalog(),
    );

    render(
      <MemoryRouter initialEntries={['/app']}>
        <SymbolQuickJump loadCatalog={loadCatalog} />
        <Routes>
          <Route path="/app" element={<div>Home</div>} />
          <Route path="/securities/:market/:symbol" element={<div data-testid="security-target">Security Detail</div>} />
        </Routes>
      </MemoryRouter>,
    );

    // Zero fetches before opening!
    expect(loadCatalog).not.toHaveBeenCalled();

    // Open with Ctrl+K.
    fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
    expect(screen.getByTestId('symbol-quick-jump-dialog')).toBeInTheDocument();

    await waitFor(() => {
      expect(loadCatalog).toHaveBeenCalledTimes(2);
    });

    // Separate US and CN market groups.
    expect(screen.getByTestId('quick-jump-group-us')).toBeInTheDocument();
    expect(screen.getByTestId('quick-jump-group-cn')).toBeInTheDocument();

    // Search for BYD alias resolves cn:002594.
    const input = screen.getByTestId('symbol-quick-jump-input');
    fireEvent.change(input, { target: { value: 'BYD' } });
    expect(screen.getByTestId('quick-jump-option-cn-002594')).toBeInTheDocument();
    expect(screen.queryByTestId('quick-jump-option-us-AAPL')).not.toBeInTheDocument();

    // Navigate with Enter key.
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => {
      expect(screen.getByTestId('security-target')).toBeInTheDocument();
    });
    expect(screen.queryByTestId('symbol-quick-jump-dialog')).not.toBeInTheDocument();
  });

  it('supports keyboard ArrowDown/ArrowUp and Escape closing', async () => {
    const loadCatalog = vi.fn(async (market: 'us' | 'cn') =>
      market === 'us' ? makeUsCatalog() : makeCnCatalog(),
    );

    render(
      <MemoryRouter initialEntries={['/app']}>
        <SymbolQuickJump loadCatalog={loadCatalog} />
      </MemoryRouter>,
    );

    fireEvent.click(screen.getByTestId('symbol-quick-jump-trigger'));
    await waitFor(() => {
      expect(screen.getByTestId('quick-jump-option-us-QQQ')).toBeInTheDocument();
    });

    const input = screen.getByTestId('symbol-quick-jump-input');
    // Filter strictly to US.
    fireEvent.click(screen.getByTestId('quick-jump-scope-us'));
    expect(screen.queryByTestId('quick-jump-group-cn')).not.toBeInTheDocument();

    // First US item (QQQ benchmark) is active initially; ArrowDown moves to AAPL.
    expect(screen.getByTestId('quick-jump-option-us-QQQ')).toHaveAttribute('aria-selected', 'true');
    fireEvent.keyDown(input, { key: 'ArrowDown' });
    expect(screen.getByTestId('quick-jump-option-us-AAPL')).toHaveAttribute('aria-selected', 'true');

    // Escape closes dialog.
    fireEvent.keyDown(input, { key: 'Escape' });
    expect(screen.queryByTestId('symbol-quick-jump-dialog')).not.toBeInTheDocument();
  });

  it('closes and resets query on route change, gates Enter to the search input, and restores focus on Cmd+K / Escape', async () => {
    const loadCatalog = vi.fn(async (market: 'us' | 'cn') =>
      market === 'us' ? makeUsCatalog() : makeCnCatalog(),
    );

    function ExternalNavButton() {
      const navigate = useNavigate();
      return (
        <button type="button" data-testid="external-nav" onClick={() => navigate('/system?tab=ops')}>
          Go system
        </button>
      );
    }

    render(
      <MemoryRouter initialEntries={['/app']}>
        <ExternalNavButton />
        <SymbolQuickJump loadCatalog={loadCatalog} />
        <Routes>
          <Route path="/app" element={<div>Home</div>} />
          <Route path="/system" element={<div data-testid="system-target">System Page</div>} />
          <Route path="/securities/:market/:symbol" element={<div data-testid="security-target">Security Detail</div>} />
        </Routes>
      </MemoryRouter>,
    );

    // Open via Cmd+K (metaKey).
    fireEvent.keyDown(window, { key: 'k', metaKey: true });
    await waitFor(() => {
      expect(screen.getByTestId('quick-jump-option-us-QQQ')).toBeInTheDocument();
    });

    // ArrowUp wraps to the last item (cn:002594).
    const input = screen.getByTestId('symbol-quick-jump-input');
    fireEvent.keyDown(input, { key: 'ArrowUp' });
    expect(screen.getByTestId('quick-jump-option-cn-002594')).toHaveAttribute('aria-selected', 'true');

    // Pressing Enter while focused on a non-input button inside the dialog does NOT hijack navigation.
    const usScopeButton = screen.getByTestId('quick-jump-scope-us');
    usScopeButton.focus();
    fireEvent.keyDown(usScopeButton, { key: 'Enter' });
    expect(screen.getByTestId('symbol-quick-jump-dialog')).toBeInTheDocument();
    expect(screen.queryByTestId('security-target')).not.toBeInTheDocument();

    // Pressing Enter on the footer link does NOT hijack navigation to activeItem.
    const footerLink = screen.getByRole('link', { name: /Browse full US87 \/ CN130 universe/i });
    footerLink.focus();
    fireEvent.keyDown(footerLink, { key: 'Enter' });
    expect(screen.queryByTestId('security-target')).not.toBeInTheDocument();

    // Type a query then close via Cmd+K -> resets query and restores focus to trigger button.
    fireEvent.change(input, { target: { value: 'NVDA' } });
    fireEvent.keyDown(window, { key: 'k', metaKey: true });
    expect(screen.queryByTestId('symbol-quick-jump-dialog')).not.toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByTestId('symbol-quick-jump-trigger')).toHaveFocus();
    });

    // Reopen -> query was cleared; test Escape on window while focus is outside dialog.
    fireEvent.click(screen.getByTestId('symbol-quick-jump-trigger'));
    expect(screen.getByTestId('symbol-quick-jump-input')).toHaveValue('');
    screen.getByTestId('external-nav').focus();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByTestId('symbol-quick-jump-dialog')).not.toBeInTheDocument();

    // Reopen with stale query, then trigger an external route change -> dialog dismisses and resets query.
    fireEvent.click(screen.getByTestId('symbol-quick-jump-trigger'));
    fireEvent.change(screen.getByTestId('symbol-quick-jump-input'), { target: { value: 'AAPL' } });
    fireEvent.click(screen.getByTestId('external-nav'));
    await waitFor(() => {
      expect(screen.getByTestId('system-target')).toBeInTheDocument();
    });
    expect(screen.queryByTestId('symbol-quick-jump-dialog')).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId('symbol-quick-jump-trigger'));
    expect(screen.getByTestId('symbol-quick-jump-input')).toHaveValue('');
  });
});
