from __future__ import annotations

from pathlib import Path

import pandas as pd

from src.data.exact_frame_cache import (
    ExactFrameCache,
    load_exact_frame_snapshot,
    load_prior_frame_snapshot,
    merge_append_only_events,
    merge_append_only_frames,
    write_exact_frame_snapshot,
)
from src.data.fundamentals.event_store import normalize_event_record


def test_exact_frame_snapshot_requires_identity_and_hash_match(tmp_path: Path) -> None:
    identity = {
        "market": "cn",
        "symbol": "000425",
        "start": "2021-01-01",
        "cutoff": "2026-07-31",
        "source_provider": "test_provider",
    }
    write_exact_frame_snapshot(
        tmp_path,
        identity=identity,
        retrieved_at="2026-08-04T00:00:00+00:00",
        frames={
            "disclosures": pd.DataFrame({"公告时间": pd.to_datetime(["2026-04-01"]), "值": [1.0]}),
            "empty_statement": pd.DataFrame(columns=["报告日"]),
        },
    )

    snapshot = load_exact_frame_snapshot(
        tmp_path,
        identity=identity,
        frame_names=["disclosures", "empty_statement"],
    )
    assert snapshot is not None
    assert snapshot.retrieved_at == "2026-08-04T00:00:00+00:00"
    assert list(snapshot.frames["disclosures"]["值"]) == [1.0]
    assert list(snapshot.frames["empty_statement"].columns) == ["报告日"]

    changed = {**identity, "cutoff": "2026-08-01"}
    assert (
        load_exact_frame_snapshot(
            tmp_path,
            identity=changed,
            frame_names=["disclosures", "empty_statement"],
        )
        is None
    )

    (tmp_path / "disclosures.json").write_text("{}", encoding="utf-8")
    assert (
        load_exact_frame_snapshot(
            tmp_path,
            identity=identity,
            frame_names=["disclosures", "empty_statement"],
        )
        is None
    )


def test_exact_frame_cache_finds_latest_prior_and_fails_closed_on_corruption(
    tmp_path: Path,
) -> None:
    cache = ExactFrameCache(tmp_path)
    base = {
        "market": "cn",
        "symbol": "000425",
        "exchange": "SZSE",
        "start": "2021-01-01",
        "source_provider": "akshare_cninfo_disclosures",
    }
    write_exact_frame_snapshot(
        tmp_path / "cutoffs" / "2026-07-15",
        identity={**base, "cutoff": "2026-07-15"},
        retrieved_at="2026-07-16T00:00:00+00:00",
        frames={"disclosures": pd.DataFrame({"公告时间": ["2026-04-01"], "值": [1.0]})},
    )
    write_exact_frame_snapshot(
        tmp_path,
        identity={**base, "cutoff": "2026-07-31"},
        retrieved_at="2026-08-01T00:00:00+00:00",
        frames={"disclosures": pd.DataFrame({"公告时间": ["2026-04-01"], "值": [2.0]})},
    )

    prior = cache.find_latest_prior(
        identity={**base, "cutoff": "2026-08-10"},
        frame_names=["disclosures"],
    )
    assert prior is not None
    assert prior.cutoff == "2026-07-31"
    assert list(prior.frames["disclosures"]["值"]) == [2.0]

    # Must not match same or later cutoff, nor mismatched provider/symbol.
    assert (
        cache.load_prior_entry(
            identity={**base, "cutoff": "2026-07-15"},
            frame_names=["disclosures"],
        )
        is None
    )
    assert (
        cache.find_latest_prior(
            identity={**base, "symbol": "600000", "cutoff": "2026-08-10"},
            frame_names=["disclosures"],
        )
        is None
    )

    # Corrupt latest entry: fails closed on 2026-07-31 and falls back to verified 2026-07-15.
    (tmp_path / "disclosures.json").write_text("{\"corrupted\": true}", encoding="utf-8")
    fallback = load_prior_frame_snapshot(
        tmp_path,
        identity={**base, "cutoff": "2026-08-10"},
        frame_names=["disclosures"],
    )
    assert fallback is not None
    assert fallback.cutoff == "2026-07-15"

    # Corrupt remaining prior too -> returns None cleanly.
    (tmp_path / "cutoffs" / "2026-07-15" / "disclosures.json").write_text(
        "{}",
        encoding="utf-8",
    )
    assert (
        cache.find_latest_prior(
            identity={**base, "cutoff": "2026-08-10"},
            frame_names=["disclosures"],
        )
        is None
    )


def test_merge_append_only_frames_keeps_prior_immutable_and_rejects_future_and_backdated() -> None:
    prior = pd.DataFrame(
        [
            {"公告标题": "2025年年度报告", "公告时间": "2026-03-28", "值": 100.0},
        ]
    )
    delta = pd.DataFrame(
        [
            # Attempted mutation of sealed prior row -> must be ignored.
            {"公告标题": "2025年年度报告", "公告时间": "2026-03-28", "值": 999.0},
            # Attempted backdated insertion <= prior_cutoff -> must be rejected.
            {"公告标题": "2026年第一季度报告", "公告时间": "2026-04-28", "值": 50.0},
            # Valid new row in (prior_cutoff, requested_cutoff] -> must be appended.
            {"公告标题": "2026年半年度报告", "公告时间": "2026-08-20", "值": 200.0},
            # Duplicate of valid new row -> deduplicated deterministically.
            {"公告标题": "2026年半年度报告", "公告时间": "2026-08-20", "值": 200.0},
            # Future row > requested_cutoff -> strictly rejected by PIT guard.
            {"公告标题": "2026年第三季度报告", "公告时间": "2026-10-28", "值": 300.0},
        ]
    )

    merged = merge_append_only_frames(
        prior,
        delta,
        prior_cutoff="2026-07-31",
        requested_cutoff="2026-08-31",
        date_columns=("公告时间",),
        key_columns=("公告标题", "公告时间"),
        require_delta_after_prior=True,
    )
    assert merged.prior_row_count == 1
    assert merged.appended_row_count == 1
    assert merged.rejected_backdated_count == 1
    assert merged.rejected_future_count == 1
    assert merged.deduplicated_count == 2
    assert list(merged.frame["公告标题"]) == ["2025年年度报告", "2026年半年度报告"]
    assert list(merged.frame["值"]) == [100.0, 200.0]


def test_merge_append_only_events_preserves_prior_and_enforces_pit_guard() -> None:
    def _event(doc_id: str, available_at: str, value: float, period_end: str):
        return normalize_event_record(
            {
                "market": "us",
                "symbol": "AAPL",
                "exchange": "US",
                "entity_id": "CIK0000320193",
                "fiscal_period_end": period_end,
                "fiscal_year": 2026,
                "fiscal_period": "Q1",
                "reported_at": available_at,
                "available_at": available_at,
                "filing_type": "10-Q",
                "source_provider": "sec_companyfacts",
                "source_document_id": doc_id,
                "source_endpoint": "companyfacts",
                "field": "revenue",
                "value": value,
                "unit": "USD",
                "currency": "USD",
                "is_quarterly": True,
                "is_derived": False,
                "derivation_rule": "",
                "revision_sequence": 0,
                "supersedes_event_id": "",
                "retrieved_at": "2026-08-01T00:00:00+00:00",
                "source_hash": "a" * 64,
            }
        )

    prior_event = _event("doc-1", "2026-05-01T00:00:00+00:00", 100.0, "2026-03-31")
    mutated_prior = _event("doc-1", "2026-05-01T00:00:00+00:00", 999.0, "2026-03-31")
    backdated = _event("doc-back", "2026-06-01T00:00:00+00:00", 50.0, "2026-03-31")
    valid_delta = _event("doc-2", "2026-08-15T00:00:00+00:00", 150.0, "2026-06-30")
    future_leak = _event("doc-3", "2026-09-05T00:00:00+00:00", 200.0, "2026-06-30")

    result = merge_append_only_events(
        [prior_event],
        [mutated_prior, backdated, valid_delta, future_leak],
        prior_cutoff="2026-07-31",
        requested_cutoff="2026-08-31",
    )
    assert result.prior_count == 1
    assert result.appended_count == 1
    assert result.rejected_backdated_count == 1
    assert result.rejected_future_count == 1
    assert result.deduplicated_count == 1
    values_by_doc = {event.source_document_id: event.value for event in result.events}
    assert values_by_doc == {"doc-1": 100.0, "doc-2": 150.0}
