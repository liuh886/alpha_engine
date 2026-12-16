"""Thread-safe HTTP request timeout and wall-clock circuit breaker helpers."""

from __future__ import annotations

import socket
import threading
import urllib.error
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from time import perf_counter
from typing import Any, Generic, TypeVar

import requests

T = TypeVar("T")

DEFAULT_REQUEST_TIMEOUT_SECONDS = 20.0
DEFAULT_CONNECT_TIMEOUT_SECONDS = 10.0
DEFAULT_PER_SYMBOL_TIMEOUT_SECONDS = 45.0


class ProviderTimeoutError(TimeoutError):
    """Raised when a provider call or lane exceeds its bounded deadline."""

    def __init__(
        self,
        message: str,
        *,
        lane: str | None = None,
        timeout_seconds: float | None = None,
        elapsed_ms: int | None = None,
    ) -> None:
        super().__init__(message)
        self.lane = lane
        self.timeout_seconds = timeout_seconds
        self.elapsed_ms = elapsed_ms


@dataclass(frozen=True)
class LaneExecutionOutcome(Generic[T]):
    """Outcome of running one provider lane under a shared wall-clock deadline."""

    value: T | None
    error: Exception | None
    timed_out: bool
    duration_ms: int


@dataclass(frozen=True)
class _TimeoutBudget:
    request_timeout: float
    connect_timeout: float
    deadline_monotonic: float | None = None


_THREAD_STATE = threading.local()
_HOOK_LOCK = threading.Lock()
_INSTALLED_HOOK: Callable[..., Any] | None = None


def _timeout_stack() -> list[_TimeoutBudget]:
    stack = getattr(_THREAD_STATE, "timeout_stack", None)
    if stack is None:
        stack = []
        _THREAD_STATE.timeout_stack = stack
    return stack


def _effective_timeout_pair(stack: list[_TimeoutBudget]) -> tuple[float, float] | None:
    if not stack:
        return None
    read_timeout = min(entry.request_timeout for entry in stack)
    connect_timeout = min(entry.connect_timeout for entry in stack)
    deadlines = [
        entry.deadline_monotonic
        for entry in stack
        if entry.deadline_monotonic is not None
    ]
    if deadlines:
        remaining = min(deadlines) - perf_counter()
        if remaining <= 0:
            raise ProviderTimeoutError(
                "provider wall-clock deadline exhausted before HTTP request",
                timeout_seconds=read_timeout,
            )
        read_timeout = min(read_timeout, remaining)
        connect_timeout = min(connect_timeout, remaining)
    read_timeout = max(0.05, read_timeout)
    connect_timeout = max(0.05, min(connect_timeout, read_timeout))
    return (connect_timeout, read_timeout)


def _clamp_timeout(
    existing: Any,
    bound: tuple[float, float],
) -> tuple[float, float]:
    if existing is None:
        return bound
    if isinstance(existing, (int, float)):
        value = float(existing)
        return (min(value, bound[0]), min(value, bound[1]))
    if isinstance(existing, tuple) and len(existing) == 2:
        conn, read = existing
        conn_val = bound[0] if conn is None else min(float(conn), bound[0])
        read_val = bound[1] if read is None else min(float(read), bound[1])
        return (max(0.05, conn_val), max(0.05, read_val))
    return bound


def _install_session_timeout_hook() -> None:
    global _INSTALLED_HOOK
    if (
        _INSTALLED_HOOK is not None
        and requests.sessions.Session.request is _INSTALLED_HOOK
    ):
        return
    with _HOOK_LOCK:
        if (
            _INSTALLED_HOOK is not None
            and requests.sessions.Session.request is _INSTALLED_HOOK
        ):
            return
        original = requests.sessions.Session.request

        def _bounded_request(
            self: requests.sessions.Session,
            method: str,
            url: str,
            *args: Any,
            **kwargs: Any,
        ) -> Any:
            stack = getattr(_THREAD_STATE, "timeout_stack", None)
            if stack:
                bound = _effective_timeout_pair(stack)
                if bound is not None:
                    kwargs["timeout"] = _clamp_timeout(kwargs.get("timeout"), bound)
            return original(self, method, url, *args, **kwargs)

        _INSTALLED_HOOK = _bounded_request
        requests.sessions.Session.request = _bounded_request  # type: ignore[method-assign]


@contextmanager
def bounded_requests_timeout(
    timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
    *,
    connect_timeout_seconds: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
    deadline_monotonic: float | None = None,
) -> Iterator[None]:
    """Ensure every `requests` call on the current thread has a bounded timeout."""

    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    if connect_timeout_seconds <= 0:
        raise ValueError("connect_timeout_seconds must be positive")
    _install_session_timeout_hook()
    stack = _timeout_stack()
    stack.append(
        _TimeoutBudget(
            request_timeout=float(timeout_seconds),
            connect_timeout=min(float(connect_timeout_seconds), float(timeout_seconds)),
            deadline_monotonic=deadline_monotonic,
        )
    )
    try:
        yield
    finally:
        stack.pop()


def check_deadline(
    deadline_monotonic: float | None,
    *,
    lane: str | None = None,
    timeout_seconds: float | None = None,
    started_at: float | None = None,
) -> None:
    """Fail fast if a wall-clock deadline has already expired."""

    if deadline_monotonic is None:
        return
    now = perf_counter()
    if now >= deadline_monotonic:
        elapsed_ms = (
            max(0, int(round((now - started_at) * 1000)))
            if started_at is not None
            else None
        )
        lane_label = f"lane '{lane}'" if lane else "provider call"
        budget_text = (
            f"{timeout_seconds:.2f}s" if timeout_seconds is not None else "configured"
        )
        elapsed_text = f" (elapsed {elapsed_ms} ms)" if elapsed_ms is not None else ""
        raise ProviderTimeoutError(
            f"{lane_label} exceeded {budget_text} wall-clock deadline{elapsed_text}",
            lane=lane,
            timeout_seconds=timeout_seconds,
            elapsed_ms=elapsed_ms,
        )


def is_timeout_exception(exc: BaseException) -> bool:
    """Return True when an exception (or its cause chain) represents a timeout."""

    visited: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        obj_id = id(current)
        if obj_id in visited:
            continue
        visited.add(obj_id)
        if isinstance(
            current,
            (
                ProviderTimeoutError,
                TimeoutError,
                socket.timeout,
                requests.exceptions.Timeout,
            ),
        ):
            return True
        if isinstance(current, urllib.error.URLError) and isinstance(
            current.reason, BaseException
        ):
            stack.append(current.reason)
        if current.__cause__ is not None:
            stack.append(current.__cause__)
        if current.__context__ is not None:
            stack.append(current.__context__)
    return False


def run_with_deadline(
    func: Callable[[], T],
    *,
    timeout_seconds: float = DEFAULT_PER_SYMBOL_TIMEOUT_SECONDS,
    request_timeout_seconds: float | None = None,
    label: str = "provider",
    clock: Callable[[], float] = perf_counter,
) -> T:
    """Execute one callable in a daemon thread with bounded HTTP & wall-clock timeouts."""

    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    req_timeout = (
        float(request_timeout_seconds)
        if request_timeout_seconds is not None
        else float(timeout_seconds)
    )
    outcomes = run_lanes_with_deadline(
        {label: func},
        deadline_seconds=float(timeout_seconds),
        request_timeout_seconds=min(req_timeout, float(timeout_seconds)),
        clock=clock,
    )
    outcome = outcomes[label]
    if outcome.error is not None:
        raise outcome.error
    return outcome.value  # type: ignore[return-value]


def run_lanes_with_deadline(
    lanes: Mapping[str, Callable[[], T]],
    *,
    deadline_seconds: float = DEFAULT_PER_SYMBOL_TIMEOUT_SECONDS,
    request_timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
    clock: Callable[[], float] = perf_counter,
) -> dict[str, LaneExecutionOutcome[T]]:
    """Run provider lanes concurrently under one shared per-symbol wall-clock deadline.

    Daemon threads guarantee that a hung upstream socket or blocking call on one
    symbol cannot stall subsequent symbols or hang process teardown.
    """

    if deadline_seconds <= 0:
        raise ValueError("deadline_seconds must be positive")
    if request_timeout_seconds <= 0:
        raise ValueError("request_timeout_seconds must be positive")
    if not lanes:
        return {}

    wall_start = perf_counter()
    wall_deadline = wall_start + float(deadline_seconds)
    clock_start = clock()

    events: dict[str, threading.Event] = {name: threading.Event() for name in lanes}
    results: dict[str, LaneExecutionOutcome[T]] = {}
    threads: dict[str, threading.Thread] = {}
    results_lock = threading.Lock()

    def _worker(lane_name: str, fn: Callable[[], T]) -> None:
        lane_started = clock()
        try:
            with bounded_requests_timeout(
                min(float(request_timeout_seconds), float(deadline_seconds)),
                deadline_monotonic=wall_deadline,
            ):
                value = fn()
            duration_ms = max(0, int(round((clock() - lane_started) * 1000)))
            outcome: LaneExecutionOutcome[T] = LaneExecutionOutcome(
                value=value,
                error=None,
                timed_out=False,
                duration_ms=duration_ms,
            )
        except Exception as exc:
            duration_ms = max(0, int(round((clock() - lane_started) * 1000)))
            outcome = LaneExecutionOutcome(
                value=None,
                error=exc,
                timed_out=is_timeout_exception(exc),
                duration_ms=duration_ms,
            )
        with results_lock:
            results[lane_name] = outcome
        events[lane_name].set()

    for lane_name, fn in lanes.items():
        thread = threading.Thread(
            target=_worker,
            args=(lane_name, fn),
            name=f"provider-lane-{lane_name}",
            daemon=True,
        )
        threads[lane_name] = thread
        thread.start()

    for lane_name, done in events.items():
        remaining = wall_deadline - perf_counter()
        if remaining > 0:
            done.wait(timeout=remaining)

    final_outcomes: dict[str, LaneExecutionOutcome[T]] = {}
    for lane_name in lanes:
        done = events[lane_name]
        if done.is_set():
            threads[lane_name].join(timeout=0.05)
            with results_lock:
                final_outcomes[lane_name] = results[lane_name]
        else:
            elapsed_ms = max(0, int(round((clock() - clock_start) * 1000)))
            final_outcomes[lane_name] = LaneExecutionOutcome(
                value=None,
                error=ProviderTimeoutError(
                    (
                        f"lane '{lane_name}' exceeded {float(deadline_seconds):.2f}s "
                        f"wall-clock deadline (elapsed {elapsed_ms} ms)"
                    ),
                    lane=lane_name,
                    timeout_seconds=float(deadline_seconds),
                    elapsed_ms=elapsed_ms,
                ),
                timed_out=True,
                duration_ms=elapsed_ms,
            )
    return final_outcomes
