"""End-to-end Batch C fault drill: HTTP responses and pointer transitions."""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.factor_api.app import create_app
from src.factor_api.contracts import load_allowlist
from src.factor_api.freshness import MarketSchedule
from src.factor_api.policy import auth_policy_from_dict
from src.factor_api.publication import PublicationBlocked, publish_snapshot, record_failure
from src.factor_api.store import FactorSnapshotStore, FileSystemBackend
from src.factors.ohlcv_results import build_synthetic_factor_result

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST = ROOT / "configs/factor_api/publication_allowlist.json"
SCHEDULE = ROOT / "configs/factor_api/market_schedule.json"
FIXTURE = ROOT / "tests/fixtures/factor_api/synthetic_ret5d_us_pool.json"
FACTOR = "ohlcv.momentum.ret_5d"
POOL = "us_selected_equities_v2"
TOKEN = "fault-drill-token"
SESSIONS = {
    "2026-12-17": ["2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17"],
    "2026-12-18": ["2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"],
    "2026-12-21": ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21"],
}


def _entry() -> dict:
    return next(row for row in load_allowlist(ALLOWLIST)["entries"] if row["factor_id"] == FACTOR)


def _fixture(tmp_path: Path, as_of: str, name: str, modify=None, hints=None) -> Path:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["fixture_id"] = name
    mapping = dict(zip(data["sessions"], SESSIONS[as_of]))
    data["sessions"] = SESSIONS[as_of]
    data["bars"] = {
        symbol: {mapping[day]: value for day, value in bars.items()}
        for symbol, bars in data["bars"].items()
    }
    if hints:
        data["status_hints"] = hints
    if modify:
        modify(data)
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    return path


def _publish(store, tmp_path, as_of, *, name=None, modify=None, hints=None, correction_reason=None, computed_at=None, published_at=None):
    fixture = _fixture(tmp_path, as_of, name or f"{as_of}_r", modify=modify, hints=hints)
    result = build_synthetic_factor_result(
        root=ROOT, factor_id=FACTOR, factor_version="1.0", pool_id=POOL, market="us", fixture_path=fixture
    )
    default_computed = f"{as_of}T22:45:00Z"
    default_published = f"{as_of}T23:00:00Z"
    return publish_snapshot(
        store, root=ROOT, entry=_entry(), result=result, schedule=MarketSchedule.from_file(SCHEDULE),
        computed_at_utc=computed_at or default_computed,
        published_at_utc=published_at or default_published,
        correction_reason=correction_reason,
    )


class _Harness:
    def __init__(self, tmp_path: Path):
        self.store = FactorSnapshotStore(FileSystemBackend(tmp_path / "store"))
        self.now = [datetime(2026, 12, 18, 23, 31, tzinfo=timezone.utc)]
        self.policy = self._policy(revoked=False)
        self.app = create_app(
            allowlist=ALLOWLIST, schedule=SCHEDULE, store=self.store,
            policy_provider=lambda: auth_policy_from_dict(self.policy),
            clock=lambda: self.now[0],
        )

    @staticmethod
    def _policy(*, revoked: bool) -> dict:
        return {
            "schema_version": "factor_api_auth_policy_v1",
            "audiences": {"owner_private": {
                "allowed_factors": [{"factor_id": FACTOR, "factor_version": "1.0"}], "revoked": False}},
            "tokens": [{"token_id": "owner", "token_sha256": hashlib.sha256(TOKEN.encode()).hexdigest(),
                        "audiences": ["owner_private"], "rate_limit_per_minute": 1000, "revoked": revoked}],
        }

    def get(self, query: str):
        scope = {"type": "http", "method": "GET", "path": f"/v1/factors/{FACTOR}/latest",
                 "query_string": query.encode(), "headers": [(b"authorization", f"Bearer {TOKEN}".encode())]}
        messages = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            messages.append(message)

        asyncio.run(self.app(scope, receive, send))
        status = messages[0]["status"]
        body = json.loads(b"".join(m["body"] for m in messages if m["type"] == "http.response.body"))
        return status, body

    def pointer(self) -> dict:
        pointer = self.store.read_pointer(FACTOR, "1.0", POOL)
        assert pointer is not None
        return pointer


def test_fault_drill_pointer_and_http_transitions(tmp_path: Path):
    h = _Harness(tmp_path)
    query = f"version=1.0&pool={POOL}"
    transitions = []

    # Day 1 normal (12-17) then Day 2 normal (12-18).
    first = _publish(h.store, tmp_path, "2026-12-17")
    assert first["pointer_status"] == "advanced" and first["pointer"]["generation"] == 1
    second = _publish(h.store, tmp_path, "2026-12-18")
    assert second["pointer_status"] == "advanced" and second["pointer"]["generation"] == 2
    transitions.append(("2026-12-18 normal", second["pointer"]["as_of"], second["pointer"]["revision"], second["pointer"]["generation"]))
    status, body = h.get(query + "&symbol=AAPL")
    assert status == 200 and body["as_of"] == "2026-12-18" and body["freshness"] == "fresh"

    # Cross-weekend: Saturday and Sunday still expect Friday 12-18.
    for moment in (
        datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc),
        datetime(2026, 12, 20, 23, 59, tzinfo=timezone.utc),
    ):
        h.now[0] = moment
        status, body = h.get(query)
        assert status == 200 and body["expected_session"] == "2026-12-18" and body["freshness"] == "fresh"

    # Delayed update: Monday after deadline -> 503 stale without values; pointer unchanged.
    h.now[0] = datetime(2026, 12, 21, 23, 31, tzinfo=timezone.utc)
    pointer_before = h.pointer()
    status, body = h.get(query)
    assert status == 503 and body["error"]["code"] == "stale"
    assert body["error"]["expected_session"] == "2026-12-21" and "rows" not in body
    assert h.pointer() == pointer_before
    status, body = h.get(query + "&allow_stale=true&symbol=AAPL")
    assert status == 200 and body["freshness"] == "stale" and body["as_of"] == "2026-12-18"
    transitions.append(("monday delayed stale", body["as_of"], body["freshness"], body["expected_session"]))

    # Missing day: low coverage blocks 12-21, writes failure receipt, pointer stays 12-18.
    pool_symbols = json.loads(FIXTURE.read_text(encoding="utf-8"))["pool_symbols"]
    hints = {symbol: {"status": "missing_data"} for symbol in pool_symbols[:12]}
    with pytest.raises(PublicationBlocked) as excinfo:
        _publish(h.store, tmp_path, "2026-12-21", name="missing_day", hints=hints, computed_at="2026-12-21T23:40:00Z", published_at="2026-12-21T23:41:00Z")
    assert any(reason.startswith("coverage_below_threshold") for reason in excinfo.value.reasons)
    failure_key = record_failure(
        h.store, entry=_entry(), reason=";".join(excinfo.value.reasons),
        details={"scenario": "missing_day"}, failed_at_utc="2026-12-21T23:41:00Z",
    )
    assert h.store.backend.exists(failure_key)
    assert h.pointer()["as_of"] == "2026-12-18"
    transitions.append(("missing day failure", "2026-12-18", "unchanged", failure_key.split("/")[-1]))

    # Delayed publish succeeds later (computed after data available); pointer advances.
    delayed = _publish(h.store, tmp_path, "2026-12-21", name="2026-12-21_r", computed_at="2026-12-21T23:45:00Z", published_at="2026-12-21T23:50:00Z")
    assert delayed["pointer_status"] == "advanced" and delayed["pointer"]["generation"] == 3
    h.now[0] = datetime(2026, 12, 21, 23, 51, tzinfo=timezone.utc)
    status, body = h.get(query + "&symbol=AAPL")
    assert status == 200 and body["freshness"] == "fresh" and body["as_of"] == "2026-12-21"
    transitions.append(("delayed publish", delayed["pointer"]["as_of"], delayed["pointer"]["revision"], delayed["pointer"]["generation"]))

    # Same-day correction requires reason; with reason creates revision 2.
    with pytest.raises(PublicationBlocked, match="correction_reason_required"):
        _publish(h.store, tmp_path, "2026-12-21", name="correction_bad", modify=lambda d: d["bars"]["AAPL"].__setitem__("2026-12-21", 103.0), computed_at="2026-12-21T23:52:00Z", published_at="2026-12-21T23:53:00Z")
    corrected = _publish(h.store, tmp_path, "2026-12-21", name="correction_good", modify=lambda d: d["bars"]["AAPL"].__setitem__("2026-12-21", 103.0), correction_reason="vendor close correction", computed_at="2026-12-21T23:52:00Z", published_at="2026-12-21T23:53:00Z")
    assert corrected["revision"] == 2 and corrected["pointer"]["generation"] == 4
    transitions.append(("same-day correction", corrected["pointer"]["as_of"], corrected["pointer"]["revision"], corrected["pointer"]["generation"]))

    # Concurrent old task finishing late with a different historical payload: stored but no rollback.
    old_correction = _publish(h.store, tmp_path, "2026-12-18", name="old_task_late", modify=lambda d: d["bars"]["AAPL"].__setitem__("2026-12-18", 102.6), correction_reason="late historical correction", computed_at="2026-12-22T00:10:00Z", published_at="2026-12-22T00:11:00Z")
    assert old_correction["status"] == "published" and old_correction["pointer_status"] == "kept_newer"
    assert h.pointer()["snapshot_id"] == corrected["snapshot_id"] and h.pointer()["generation"] == 4
    transitions.append(("concurrent old task", h.pointer()["as_of"], h.pointer()["revision"], h.pointer()["generation"]))

    # Revocation: 403 before store read; restoring policy returns 200.
    h.policy = h._policy(revoked=True)
    status, body = h.get(query)
    assert status == 403 and body["error"]["code"] == "token_revoked"
    transitions.append(("revoked token", 403, "token_revoked", "no store read"))
    h.policy = h._policy(revoked=False)
    status, _ = h.get(query)
    assert status == 200

    # Digest corruption -> 503 integrity_error (even allow_stale), recover from exact bytes.
    payload_key = h.store._key("objects", "sha256", f"{h.pointer()['payload_sha256']}.json")
    original = h.store.backend.read_bytes(payload_key)
    h.store.backend.replace(payload_key, original + b"tamper")
    for timeout_suffix in ("", "&allow_stale=true"):
        status, body = h.get(query + timeout_suffix)
        assert status == 503 and body["error"]["code"] == "integrity_error"
    transitions.append(("digest corruption", h.pointer()["as_of"], 503, "integrity_error"))
    h.store.backend.replace(payload_key, original)
    status, body = h.get(query)
    assert status == 200 and body["snapshot_id"] == corrected["snapshot_id"]
    assert h.pointer()["generation"] == 4
    transitions.append(("recovered", body["as_of"], body["revision"], "200 fresh"))

    # History preserves all revisions, filtered by publication known_at.
    history_receipts = h.store.history_receipts(
        factor_id=FACTOR, factor_version="1.0", pool_id=POOL,
        start="2026-12-18", end="2026-12-21", known_at="2026-12-22T00:30:00Z",
    )
    assert [(row["as_of"], row["revision"]) for row in history_receipts] == [
        ("2026-12-18", 1), ("2026-12-18", 2), ("2026-12-21", 1), ("2026-12-21", 2)
    ]
    assert len(transitions) == 9
