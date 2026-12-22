"""Private token/audience policy and rate limiting for Factor API v1."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from src.factor_api.contracts import loads_strict

POLICY_SCHEMA = "factor_api_auth_policy_v1"
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class PolicyError(Exception):
    """Authentication/authorization failure with safe public metadata."""

    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass(frozen=True)
class TokenRecord:
    token_id: str
    token_sha256: str
    audiences: tuple[str, ...]
    rate_limit_per_minute: int
    revoked: bool


@dataclass(frozen=True)
class AudienceRecord:
    name: str
    allowed_factors: frozenset[tuple[str, str]]
    revoked: bool


@dataclass(frozen=True)
class AuthPolicy:
    tokens_by_hash: Mapping[str, TokenRecord]
    audiences: Mapping[str, AudienceRecord]


def _parse_policy(payload: Any) -> AuthPolicy:
    if not isinstance(payload, dict) or payload.get("schema_version") != POLICY_SCHEMA:
        raise PolicyError(503, "auth_policy_invalid", "authentication policy is unavailable")
    raw_audiences = payload.get("audiences")
    raw_tokens = payload.get("tokens")
    if not isinstance(raw_audiences, dict) or not isinstance(raw_tokens, list):
        raise PolicyError(503, "auth_policy_invalid", "authentication policy is unavailable")
    audiences: dict[str, AudienceRecord] = {}
    for name, raw in raw_audiences.items():
        if not isinstance(raw, dict):
            raise PolicyError(503, "auth_policy_invalid", "authentication policy is unavailable")
        allowed_raw = raw.get("allowed_factors")
        if not isinstance(allowed_raw, list):
            raise PolicyError(503, "auth_policy_invalid", "authentication policy is unavailable")
        allowed: set[tuple[str, str]] = set()
        for item in allowed_raw:
            if not isinstance(item, dict) or not str(item.get("factor_id") or "").strip():
                raise PolicyError(503, "auth_policy_invalid", "authentication policy is unavailable")
            allowed.add((str(item["factor_id"]).strip(), str(item.get("factor_version") or "").strip()))
        audiences[str(name)] = AudienceRecord(
            name=str(name),
            allowed_factors=frozenset(allowed),
            revoked=bool(raw.get("revoked", False)),
        )
    tokens: dict[str, TokenRecord] = {}
    seen_ids: set[str] = set()
    for raw in raw_tokens:
        if not isinstance(raw, dict):
            raise PolicyError(503, "auth_policy_invalid", "authentication policy is unavailable")
        token_id = str(raw.get("token_id") or "").strip()
        token_sha = str(raw.get("token_sha256") or "").strip()
        token_audiences = raw.get("audiences")
        limit = raw.get("rate_limit_per_minute", 60)
        if (
            not token_id
            or token_id in seen_ids
            or not SHA256_PATTERN.fullmatch(token_sha)
            or not isinstance(token_audiences, list)
            or not token_audiences
            or isinstance(limit, bool)
            or not isinstance(limit, int)
            or limit < 1
        ):
            raise PolicyError(503, "auth_policy_invalid", "authentication policy is unavailable")
        seen_ids.add(token_id)
        if token_sha in tokens:
            raise PolicyError(503, "auth_policy_invalid", "authentication policy is unavailable")
        tokens[token_sha] = TokenRecord(
            token_id=token_id,
            token_sha256=token_sha,
            audiences=tuple(str(a) for a in token_audiences),
            rate_limit_per_minute=limit,
            revoked=bool(raw.get("revoked", False)),
        )
    return AuthPolicy(tokens_by_hash=tokens, audiences=audiences)


def load_auth_policy(path: Path) -> AuthPolicy:
    try:
        payload = loads_strict(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        raise PolicyError(503, "auth_policy_invalid", "authentication policy is unavailable") from None
    return _parse_policy(payload)


def auth_policy_from_dict(payload: Mapping[str, Any]) -> AuthPolicy:
    return _parse_policy(payload)


def file_policy_provider(path: Path) -> Callable[[], AuthPolicy]:
    """Reload the policy file on every request so revocation is immediate."""

    def provider() -> AuthPolicy:
        return load_auth_policy(path)

    return provider


def authenticate(policy: AuthPolicy, authorization: str | None) -> TokenRecord:
    if not authorization or not isinstance(authorization, str):
        raise PolicyError(401, "authentication_required", "Authorization: Bearer token is required")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise PolicyError(401, "authentication_required", "Authorization: Bearer token is required")
    token = token.strip()
    if " " in token or "\n" in token or "\r" in token:
        raise PolicyError(401, "invalid_token", "invalid bearer token")
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    record = policy.tokens_by_hash.get(digest)
    if record is None:
        raise PolicyError(401, "invalid_token", "invalid bearer token")
    if record.revoked:
        raise PolicyError(403, "token_revoked", "access revoked")
    active_audiences = [
        policy.audiences.get(name)
        for name in record.audiences
    ]
    active = [aud for aud in active_audiences if aud is not None and not aud.revoked]
    if not active:
        raise PolicyError(403, "audience_revoked", "access revoked")
    return record


def factor_allowed(policy: AuthPolicy, token: TokenRecord, factor_id: str, factor_version: str) -> bool:
    if token.revoked:
        return False
    key = (str(factor_id), str(factor_version))
    for name in token.audiences:
        audience = policy.audiences.get(name)
        if audience is None or audience.revoked:
            continue
        if key in audience.allowed_factors:
            return True
    return False


def visible_entries(
    policy: AuthPolicy,
    token: TokenRecord,
    entries: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    return [
        entry
        for entry in entries
        if factor_allowed(policy, token, entry["factor_id"], entry["factor_version"])
    ]


class SlidingWindowRateLimiter:
    """Small in-process per-token limiter (60-second window)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: dict[str, deque[float]] = {}

    def check(self, token_id: str, limit: int, now_epoch: float | None = None) -> tuple[bool, int]:
        now = time.time() if now_epoch is None else float(now_epoch)
        cutoff = now - 60.0
        with self._lock:
            events = self._events.setdefault(token_id, deque())
            while events and events[0] <= cutoff:
                events.popleft()
            if len(events) >= int(limit):
                retry_after = max(1, int(60.0 - (now - events[0])) + 1)
                return False, retry_after
            events.append(now)
            return True, 0
