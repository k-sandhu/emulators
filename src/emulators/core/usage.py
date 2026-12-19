"""Opt-in, hub-local quotas for HTTP APIs, including requests dispatched by native MCP."""

from __future__ import annotations

import hashlib
import json
import math
import threading
from collections import deque
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator
from starlette.requests import Request

from emulators.core.auth import bearer_token
from emulators.core.middleware import FaultRule

if TYPE_CHECKING:
    from emulators.core.provider import ProviderContext


class Selector(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paths: list[str] = Field(default_factory=lambda: ["/*"], min_length=1)
    methods: list[str] = Field(default_factory=list)
    except_get: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)

    def matches(self, path: str, method: str) -> bool:
        return (
            (not self.methods or method in self.methods)
            and any(fnmatchcase(path, p) for p in self.paths)
            and not any(fnmatchcase(path, p) for p in self.exclude)
            and not (method == "GET" and any(fnmatchcase(path, p) for p in self.except_get))
        )


class Restriction(Selector):
    status: Literal[402, 403, 404] = 403
    body: dict[str, Any] | None = None


class Budget(Selector):
    limit: PositiveInt
    seconds: PositiveInt
    by: Literal["account", "user", "client", "client_user", "credential"] = "account"
    # One-based index after the provider mount. For example, Airtable /v0/{base}/... uses 2.
    segment: PositiveInt | None = None
    cooldown: PositiveInt | None = None
    calendar_month: bool = False
    headers: dict[str, str] = Field(default_factory=dict)
    status: Literal[200, 400, 403, 429, 503] = 429
    body: dict[str, Any] | None = None


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    budgets: list[Budget] = Field(default_factory=list)
    deny: list[Restriction] = Field(default_factory=list)


class UsagePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plans: dict[str, Plan]
    default: str
    clients: dict[str, str] = Field(default_factory=dict)
    users: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_references(self) -> UsagePolicy:
        names = {self.default, *self.clients.values(), *self.users.values()}
        if not names <= self.plans.keys():
            raise ValueError("Unknown usage plan. Check the default and client/user assignments.")
        return self


@dataclass
class Window:
    times: deque[float] = field(default_factory=deque)
    blocked_until: float = 0
    expires: float = 0


class Usage:
    """Reserve all applicable budgets together, before a write can change the store."""

    def __init__(self, ctx: ProviderContext, policy: UsagePolicy) -> None:
        self.ctx = ctx
        self.policy = policy
        self.lock = threading.Lock()
        self.windows: dict[tuple[Any, ...], Window] = {}
        self.sweep_at = 0.0

    @classmethod
    def configured(cls, ctx: ProviderContext) -> Usage | None:
        raw = ctx.setting("USAGE_POLICY")
        preset = ctx.setting("USAGE_PLAN")
        if raw is not None and preset is not None:
            raise ValueError("Choose USAGE_PLAN or USAGE_POLICY, not both.")
        if raw is not None:
            return cls(ctx, UsagePolicy.model_validate_json(raw))
        if preset is None:
            return None
        from emulators.core.quotas import presets

        plans = presets(ctx.name)
        if preset not in plans:
            raise ValueError(f"Unknown USAGE_PLAN for {ctx.name}. Available plans: {sorted(plans)}")
        return cls(
            ctx,
            UsagePolicy(
                plans=plans,
                default=preset,
                clients=json.loads(ctx.setting("USAGE_CLIENTS") or "{}"),
                users=json.loads(ctx.setting("USAGE_USERS") or "{}"),
            ),
        )

    def reset(self) -> None:
        with self.lock:
            self.windows.clear()
            self.sweep_at = 0

    def check(self, scope: dict[str, Any], path: str, method: str) -> FaultRule | None:
        request = Request(scope)
        raw = bearer_token(request)
        if self.ctx.name == "shopify":
            raw = request.headers.get("x-shopify-access-token") or raw
        elif self.ctx.name == "alphavantage":
            raw = request.query_params.get("apikey") or raw
        elif self.ctx.name == "eodhd":
            raw = request.query_params.get("api_token")
        elif self.ctx.name == "trello":
            raw = request.query_params.get("token") or raw
        elif self.ctx.name == "figma":
            raw = request.headers.get("x-figma-token") or raw
        elif self.ctx.name == "gitlab":
            raw = request.headers.get("private-token") or raw
        grant = self.ctx.tokens.resolve(raw)
        if not grant and self.ctx.tokens.get(raw):
            # An expired or revoked credential must reach the provider's auth error.
            return None
        if not grant and self.ctx.name in {"airtable", "asana"}:
            return None
        identity = (
            raw
            or request.headers.get("authorization")
            or request.headers.get("x-api-key")
            or request.headers.get("apca-api-key-id")
        )
        credential = hashlib.sha256(identity.encode()).digest() if identity else None
        user = grant.user_id if grant else None
        client = grant.client_id if grant else None
        # Only identities resolved by the local token service can select a paid plan.
        selected = self.policy.default
        if client:
            selected = self.policy.clients.get(client, selected)
        if user:
            selected = self.policy.users.get(user, selected)
        scope["state"]["usage_plan"] = selected
        plan = self.policy.plans[selected]
        for restriction in plan.deny:
            if restriction.matches(path, method):
                return FaultRule(id="entitlement", status=restriction.status, body=restriction.body)
        principal = user or (("client", client) if client else credential)
        owners = {
            "account": None,
            "user": principal,
            "client": client,
            "client_user": (client, principal),
            "credential": credential,
        }
        parts = path.strip("/").split("/")
        applicable = []
        for index, budget in enumerate(plan.budgets):
            if not budget.matches(path, method):
                continue
            segment = budget.segment
            if segment and segment > len(parts):
                continue
            resource = parts[segment - 1] if segment else None
            applicable.append(((selected, index, owners[budget.by], resource), budget))
        return self.reserve(applicable, scope)

    def reserve(
        self, applicable: list[tuple[tuple[Any, ...], Budget]], scope: dict[str, Any]
    ) -> FaultRule | None:
        if not applicable:
            return None
        with self.lock:
            instant = self.ctx.clock.now()
            now = instant.timestamp()
            if now >= self.sweep_at:
                self.windows = {k: w for k, w in self.windows.items() if w.expires > now}
                self.sweep_at = now + 60
            reservations = []
            rejected: tuple[float, Budget] | None = None
            for key, budget in applicable:
                if budget.calendar_month:
                    key = (*key, instant.year, instant.month)
                window = self.windows.setdefault(key, Window())
                while window.times and window.times[0] <= now - budget.seconds:
                    window.times.popleft()
                until = window.blocked_until
                if until <= now and len(window.times) >= budget.limit:
                    until = window.expires if budget.calendar_month else window.times[0] + budget.seconds
                    if budget.cooldown:
                        until = max(until, now + budget.cooldown)
                        window.blocked_until = until
                        window.expires = until
                if until > now and (not rejected or until > rejected[0]):
                    rejected = until, budget
                reservations.append((window, budget))
            if self.ctx.name in ("clio", "questrade", "zendesk"):
                # Dual windows expose the tighter remaining allowance.
                window, budget = min(reservations, key=lambda item: item[1].limit - len(item[0].times))
                remaining = max(0, budget.limit - len(window.times) - int(not rejected))
                reset = math.ceil((window.times[0] if window.times else now) + budget.seconds)
                response_headers = {"X-RateLimit-Remaining": str(remaining)}
                if self.ctx.name != "questrade":
                    response_headers["X-RateLimit-Limit"] = str(budget.limit)
                if self.ctx.name != "zendesk":
                    response_headers["X-RateLimit-Reset"] = str(reset)
                scope["state"]["usage_headers"] = response_headers
            if rejected:
                retry_at, budget = rejected
                headers = dict(budget.headers)
                if budget.status == 429:
                    headers["Retry-After"] = str(math.ceil(retry_at - now))
                return FaultRule(id="quota", status=budget.status, body=budget.body, headers=headers)
            for window, budget in reservations:
                window.times.append(now)
                if budget.calendar_month:
                    window.expires = instant.replace(
                        year=instant.year + int(instant.month == 12),
                        month=instant.month % 12 + 1,
                        day=1,
                        hour=0,
                        minute=0,
                        second=0,
                        microsecond=0,
                    ).timestamp()
                else:
                    window.expires = now + budget.seconds
        return None
