"""Process-local API rate limiting (Phase 6.4).

The workbench exposes expensive endpoints (one ``/api/chat`` call runs the whole
LangGraph pipeline) and a shared model budget.  Phase 6.4 adds a small token
bucket in front of them:

- one bucket per caller key: the bearer token (hashed) when present, otherwise
  the client IP;
- ``rate_limit.requests`` requests per ``rate_limit.window_seconds`` with an
  optional ``burst`` capacity;
- a rejected request gets **429** plus ``Retry-After`` / ``X-RateLimit-*``
  headers, so a client can back off deterministically;
- allowed responses carry the same informational headers.

Design notes:

- **Disabled by default.**  Sending ``429`` changes observable behaviour, so a
  deployment opts in with ``RATE_LIMIT_ENABLED=true``; the requirement for every
  phase is that new capabilities do not silently change the existing contract.
- **Pure ASGI middleware.**  ``BaseHTTPMiddleware`` buffers/rewraps responses
  and is a poor fit for ``/api/chat/stream``; this middleware only inspects the
  scope, optionally short-circuits, and otherwise forwards ``send`` untouched
  (except for additive headers).
- **In-process state.**  A single ``uvicorn`` process is the supported
  deployment.  With several workers each process enforces its own share of the
  limit — documented as a known limitation rather than hidden.
- **Bounded memory.**  Idle buckets are evicted on write, so the map cannot grow
  with unique client addresses.
"""

from __future__ import annotations

import hashlib
import math
import threading
import time
from dataclasses import dataclass
from typing import Any

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.core.config_loader import get_settings

__all__ = [
    "RateLimitDecision",
    "RateLimitMiddleware",
    "RateLimitPolicy",
    "RateLimiter",
    "install_rate_limit",
    "policy_from_settings",
]

#: Buckets untouched for this long are dropped (twice the refill window, so a
#: client that resumes after a pause still starts from a full bucket).
_IDLE_WINDOWS = 2.0


@dataclass(frozen=True)
class RateLimitPolicy:
    """Runtime rate-limit policy."""

    enabled: bool = False
    requests: int = 120
    window_seconds: float = 60.0
    burst: int = 0
    key_by: str = "token"
    include_paths: tuple[str, ...] = ("/api",)
    exclude_paths: tuple[str, ...] = (
        "/health",
        "/docs",
        "/openapi.json",
        "/redoc",
        "/api/auth",
    )
    trust_forwarded_for: bool = False

    @property
    def capacity(self) -> int:
        if self.burst and self.burst > 0:
            return max(self.burst, self.requests)
        return max(self.requests, 1)

    @property
    def refill_per_second(self) -> float:
        window = self.window_seconds if self.window_seconds > 0 else 60.0
        return max(self.requests, 1) / window


def policy_from_settings(settings: Any) -> RateLimitPolicy:
    """Build a :class:`RateLimitPolicy` from typed ``rate_limit`` settings."""
    section = getattr(settings, "rate_limit", None)
    if section is None:
        return RateLimitPolicy()
    return RateLimitPolicy(
        enabled=bool(getattr(section, "enabled", False)),
        requests=max(int(getattr(section, "requests", 120) or 120), 1),
        window_seconds=float(
            getattr(section, "window_seconds", 60.0) or 60.0
        ),
        burst=max(int(getattr(section, "burst", 0) or 0), 0),
        key_by=str(getattr(section, "key_by", "token") or "token").lower(),
        include_paths=tuple(getattr(section, "include_paths", ()) or ("/api",)),
        exclude_paths=tuple(
            getattr(section, "exclude_paths", ()) or RateLimitPolicy.exclude_paths
        ),
        trust_forwarded_for=bool(
            getattr(section, "trust_forwarded_for", False)
        ),
    )


@dataclass(frozen=True)
class RateLimitDecision:
    """Result of consuming one token."""

    allowed: bool
    retry_after: float = 0.0
    limit: int = 0
    remaining: int = 0
    reset_after: float = 0.0


class _Bucket:
    __slots__ = ("tokens", "updated")

    def __init__(self, tokens: float, updated: float) -> None:
        self.tokens = tokens
        self.updated = updated


class RateLimiter:
    """Thread-safe token bucket map keyed by caller."""

    def __init__(self, policy: RateLimitPolicy) -> None:
        self._policy = policy
        self._buckets: dict[str, _Bucket] = {}
        self._lock = threading.Lock()

    @property
    def policy(self) -> RateLimitPolicy:
        return self._policy

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()

    def check(
        self, key: str, *, now: float | None = None,
    ) -> RateLimitDecision:
        policy = self._policy
        moment = time.monotonic() if now is None else now
        capacity = float(policy.capacity)
        with self._lock:
            self._evict(moment)
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = _Bucket(capacity, moment)
                self._buckets[key] = bucket
            elapsed = max(moment - bucket.updated, 0.0)
            bucket.tokens = min(
                capacity, bucket.tokens + elapsed * policy.refill_per_second,
            )
            bucket.updated = moment
            if bucket.tokens >= 1.0:
                bucket.tokens -= 1.0
                return RateLimitDecision(
                    allowed=True,
                    limit=policy.capacity,
                    remaining=int(bucket.tokens),
                    reset_after=(
                        (capacity - bucket.tokens) / policy.refill_per_second
                    ),
                )
            missing = 1.0 - bucket.tokens
            wait = missing / policy.refill_per_second
            return RateLimitDecision(
                allowed=False,
                retry_after=wait,
                limit=policy.capacity,
                remaining=0,
                reset_after=wait,
            )

    def _evict(self, now: float) -> None:
        if len(self._buckets) < 1024:
            return
        cutoff = now - max(self._policy.window_seconds, 1.0) * _IDLE_WINDOWS
        stale = [key for key, bucket in self._buckets.items() if bucket.updated < cutoff]
        for key in stale:
            self._buckets.pop(key, None)


def _path_allowed(policy: RateLimitPolicy, path: str) -> bool:
    if not policy.enabled:
        return False
    for prefix in policy.exclude_paths:
        if prefix and path.startswith(prefix):
            return False
    if not policy.include_paths:
        return True
    return any(prefix and path.startswith(prefix) for prefix in policy.include_paths)


def _caller_key(policy: RateLimitPolicy, scope: Scope) -> str:
    headers = {
        key.lower(): value
        for key, value in (scope.get("headers") or [])
    }
    if policy.key_by == "ip":
        return f"ip:{_client_ip(policy, scope, headers)}"
    authorization = headers.get(b"authorization", b"")
    if isinstance(authorization, bytes):
        token = authorization.decode("latin-1").strip()
    else:  # pragma: no cover - Starlette always provides bytes
        token = str(authorization)
    if token.lower().startswith("bearer "):
        digest = hashlib.sha256(token[7:].encode("utf-8")).hexdigest()
        return f"tok:{digest[:32]}"
    return f"ip:{_client_ip(policy, scope, headers)}"


def _client_ip(
    policy: RateLimitPolicy, scope: Scope, headers: dict[bytes, bytes],
) -> str:
    if policy.trust_forwarded_for:
        forwarded = headers.get(b"x-forwarded-for", b"")
        if isinstance(forwarded, bytes) and forwarded:
            first = forwarded.decode("latin-1").split(",")[0].strip()
            if first:
                return first
    client = scope.get("client")
    if isinstance(client, (tuple, list)) and client:
        return str(client[0])
    return "unknown"


class RateLimitMiddleware:
    """ASGI middleware enforcing a :class:`RateLimitPolicy`."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        policy: RateLimitPolicy | None = None,
        limiter: RateLimiter | None = None,
    ) -> None:
        self.app = app
        self.policy = policy or RateLimitPolicy()
        self.limiter = limiter or RateLimiter(self.policy)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", ""))
        if method == "OPTIONS" or not _path_allowed(self.policy, path):
            await self.app(scope, receive, send)
            return

        decision = self.limiter.check(_caller_key(self.policy, scope))
        if not decision.allowed:
            retry_after = max(1, math.ceil(decision.retry_after))
            response = JSONResponse(
                status_code=429,
                content={
                    "detail": "rate limit exceeded",
                    "retry_after": retry_after,
                },
                headers={
                    "Retry-After": str(retry_after),
                    "X-RateLimit-Limit": str(decision.limit),
                    "X-RateLimit-Remaining": "0",
                },
            )
            await response(scope, receive, send)
            return

        headers = self._headers(decision)

        async def send_wrapper(message: Message) -> None:
            if message.get("type") == "http.response.start":
                raw_headers = list(message.get("headers") or [])
                raw_headers.extend(headers)
                message = {**message, "headers": raw_headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)

    @staticmethod
    def _headers(decision: RateLimitDecision) -> list[tuple[bytes, bytes]]:
        remaining = str(max(decision.remaining, 0)).encode("ascii")
        return [
            (b"x-ratelimit-limit", str(decision.limit).encode("ascii")),
            (b"x-ratelimit-remaining", remaining),
            (
                b"x-ratelimit-reset",
                str(max(0, math.ceil(decision.reset_after))).encode("ascii"),
            ),
        ]


def install_rate_limit(app: Any) -> RateLimitPolicy:
    """Attach :class:`RateLimitMiddleware` when the policy is enabled.

    Returns the effective policy so ``create_app`` (and tests) can report it.
    Configuration failures fall back to the disabled default: a broken yaml
    must not turn every request into a 429.
    """
    try:
        policy = policy_from_settings(get_settings())
    except Exception:  # noqa: BLE001 - never block startup on rate-limit config
        policy = RateLimitPolicy()
    if policy.enabled:
        app.add_middleware(RateLimitMiddleware, policy=policy)
    return policy
