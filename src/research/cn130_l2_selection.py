"""Shared hysteresis selection for the CN130 L2 arena and its shadow snapshot.

The backtest and the latest-shadow snapshot must use exactly one selection
rule.  This module owns that rule: rank eligible names by score descending
(ties broken by stable symbol order), keep prior holdings while their rank is
within ``hysteresis_rank``, then fill the remaining Top-K slots from the ranked
eligible cross-section.

A first build with no prior holdings is explicitly marked as initialisation;
it is never presented as a hysteresis continuation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class HysteresisSelection:
    """Result of one deterministic Top-K selection with a hold buffer."""

    selected: tuple[str, ...]
    kept: tuple[str, ...]
    new_entries: tuple[str, ...]
    ranks: Mapping[str, int]
    initialization: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "selected": list(self.selected),
            "kept": list(self.kept),
            "new_entries": list(self.new_entries),
            "ranks": dict(self.ranks),
            "initialization": self.initialization,
        }


def deterministic_rank(scores: pd.Series) -> pd.Series:
    """Rank finite scores descending with symbol ascending as the tie-breaker."""

    clean = pd.to_numeric(scores, errors="coerce")
    clean = clean.dropna()
    if clean.empty:
        return pd.Series(dtype="int64")
    frame = pd.DataFrame({"symbol": clean.index.astype(str), "score": clean.to_numpy(dtype=float)})
    frame = frame.sort_values(["score", "symbol"], ascending=[False, True], kind="mergesort")
    return pd.Series(np.arange(1, len(frame) + 1, dtype="int64"), index=frame["symbol"].to_numpy())


def select_with_hysteresis(
    scores: pd.Series,
    *,
    prior_holdings: Iterable[str],
    top_k: int = 10,
    hysteresis_rank: int = 10,
) -> HysteresisSelection:
    """Select exactly ``top_k`` names with the declared hysteresis buffer."""

    if top_k <= 0:
        raise ValueError("top_k must be positive")
    if hysteresis_rank < top_k:
        raise ValueError("hysteresis_rank must be >= top_k")

    prior = [str(symbol) for symbol in prior_holdings if str(symbol)]
    prior_unique = list(dict.fromkeys(prior))
    ranks = deterministic_rank(scores)
    rank_by_symbol = {str(symbol): int(rank) for symbol, rank in ranks.items()}
    ordered = rank_by_symbol.keys()

    kept = [
        symbol
        for symbol in prior_unique
        if symbol in rank_by_symbol and rank_by_symbol[symbol] <= hysteresis_rank
    ]
    # Keep prior order stable but cap to top_k; order by rank for reproducibility.
    kept = sorted(kept, key=lambda symbol: (rank_by_symbol[symbol], symbol))[:top_k]
    selected_set = set(kept)
    selected = list(kept)
    for symbol in ordered:
        if len(selected) >= top_k:
            break
        if symbol not in selected_set:
            selected.append(symbol)
            selected_set.add(symbol)
    if len(selected) < top_k:
        # The caller may still publish only when the contract's eligible count
        # is satisfied; expose the shortfall rather than inventing names.
        pass
    new_entries = [symbol for symbol in selected if symbol not in kept]
    return HysteresisSelection(
        selected=tuple(selected),
        kept=tuple(kept),
        new_entries=tuple(new_entries),
        ranks={symbol: rank_by_symbol[symbol] for symbol in selected},
        initialization=not prior_unique,
    )


def filtered_eligible_symbols(
    *,
    score: pd.Series,
    dollar_vol_20d: pd.Series,
    idiovol_20d: pd.Series | None = None,
    liq_floor_pct: float = 0.0,
    exclude_top_idiovol_pct: float = 0.0,
    top_k: int = 10,
) -> pd.Index:
    """Apply the arena's causal eligibility filters on one cross-section."""

    score = pd.to_numeric(score, errors="coerce").dropna()
    dv = pd.to_numeric(dollar_vol_20d, errors="coerce").dropna()
    eligible = score.index.intersection(dv.index)
    if liq_floor_pct > 0.0 and len(eligible):
        threshold = float(dv.loc[eligible].quantile(liq_floor_pct))
        eligible = eligible[dv.loc[eligible] >= threshold]
    if exclude_top_idiovol_pct > 0.0 and idiovol_20d is not None:
        iv = pd.to_numeric(idiovol_20d, errors="coerce").dropna().reindex(eligible).dropna()
        if len(iv) >= max(top_k * 2, 1):
            threshold = float(iv.quantile(1.0 - exclude_top_idiovol_pct))
            eligible = iv[iv <= threshold].index
    return eligible


def build_latest_snapshot(
    *,
    scores: pd.Series,
    dollar_vol_20d: pd.Series,
    idiovol_20d: pd.Series | None,
    prior_holdings: Sequence[str],
    prior_rebalance_date: str | None,
    as_of_date: str,
    top_k: int,
    hysteresis_rank: int,
    liq_floor_pct: float,
    exclude_top_idiovol_pct: float,
    use_breadth_overlay: bool,
    exposure_dial: float = 1.0,
    backup_count: int = 5,
    selection_version: str = "hysteresis_v1",
) -> dict[str, Any]:
    """Build the latest shadow snapshot using the same rule as the backtest."""

    eligible = filtered_eligible_symbols(
        score=scores,
        dollar_vol_20d=dollar_vol_20d,
        idiovol_20d=idiovol_20d,
        liq_floor_pct=liq_floor_pct,
        exclude_top_idiovol_pct=exclude_top_idiovol_pct,
        top_k=top_k,
    )
    ranked_scores = pd.to_numeric(scores.reindex(eligible), errors="coerce").dropna()
    if len(ranked_scores) < top_k:
        raise ValueError(
            f"latest cross-section has {len(ranked_scores)} eligible names < top_k={top_k}"
        )
    selection = select_with_hysteresis(
        ranked_scores,
        prior_holdings=prior_holdings,
        top_k=top_k,
        hysteresis_rank=hysteresis_rank,
    )
    rank_map = deterministic_rank(ranked_scores)
    ordered_symbols = list(rank_map.index)
    backups = [symbol for symbol in ordered_symbols if symbol not in set(selection.selected)][
        :backup_count
    ]
    return {
        "as_of": as_of_date,
        "holdings": list(selection.selected),
        "backup_queue": backups,
        "kept_holdings": list(selection.kept),
        "new_entries": list(selection.new_entries),
        "ranks": {symbol: int(rank_map.loc[symbol]) for symbol in selection.selected},
        "initialization": bool(selection.initialization),
        "prior_holdings": list(prior_holdings),
        "prior_rebalance_date": prior_rebalance_date,
        "hold_rank": int(hysteresis_rank),
        "top_k": int(top_k),
        "liq_floor_pct": float(liq_floor_pct),
        "exclude_top_idiovol_pct": float(exclude_top_idiovol_pct),
        "use_breadth_overlay": bool(use_breadth_overlay),
        "exposure_dial": float(exposure_dial),
        "selection_version": selection_version,
    }
