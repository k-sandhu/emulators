"""Synchronous offline session using Bloomberg's optional native SDK and TestUtil.

Only the session transport is local. Service, request, event, message, field,
subscription list and correlation objects are owned by the installed SDK.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import Future
from contextlib import ExitStack
from dataclasses import dataclass, field
from itertools import count
from queue import Empty, Queue
from typing import Any
from urllib.parse import parse_qs, unquote

import blpapi as sdk
import blpapi.test as testutil
import httpx
from anyio.from_thread import start_blocking_portal

from emulators.core.hub import EmulatorHub

from .blp_history import history
from .blp_reference import reference
from .blp_schema import MKTDATA_SERVICE, REFDATA_SERVICE, service

_ALIASES = {"LAST_PRICE": "PX_LAST", "BID": "PX_BID", "ASK": "PX_ASK", "VOLUME": "PX_VOLUME"}


@dataclass
class _Subscription:
    security: str
    fields: list[str]
    last: dict[str, Any] = field(default_factory=dict)
    retries: int = 0


async def _authenticate(client: httpx.AsyncClient) -> bool:
    return (await client.get("/v1/session")).is_success


class LocalSession:
    """An opt-in replacement for the synchronous session constructor in test fixtures."""

    def __init__(self, hub: EmulatorHub, token: str, *, poll_interval: float = 0.25) -> None:
        if "bloomberg" not in hub.providers or not token or poll_interval <= 0:
            raise ValueError("Expected the Bloomberg provider, a local token and a positive polling interval")
        self._hub = hub
        self._token = token
        self._poll_interval = poll_interval
        self._stack = ExitStack()
        self._poller: Future[None] | None = None
        self._running = False
        self._services: dict[str, sdk.Service] = {}
        self._events: Queue[sdk.Event] = Queue()
        self._subscriptions: dict[sdk.CorrelationId, _Subscription] = {}
        self._ids = count(1)

    def _emit(
        self,
        kind: int,
        definition: Any,
        payload: dict[str, Any],
        cid: sdk.CorrelationId | None = None,
        source: sdk.Service | None = None,
    ) -> None:
        event = testutil.createEvent(kind)
        props = testutil.MessageProperties()
        if cid is not None:
            props.setCorrelationIds([cid])
        if source is not None:
            props.setService(source)
        if isinstance(definition, sdk.Name):
            definition = testutil.getAdminMessageDefinition(definition)
        formatter = testutil.appendMessage(event, definition, props)
        if payload:
            formatter.formatMessageDict(payload)
        self._events.put(event)

    def start(self) -> bool:
        if self._running:
            return True
        self._events = Queue()
        # One worker event loop per session. Slow API responses must never block
        # the caller's timed nextEvent() or an existing asyncio event loop.
        with ExitStack() as stack:
            self._portal = stack.enter_context(start_blocking_portal())
            self._client = httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self._hub.gateway),
                base_url="https://bloomberg.emulators.local",
                headers={"Authorization": f"Bearer {self._token}"},
            )
            stack.callback(self._portal.call, self._client.aclose)
            self._running = self._portal.call(_authenticate, self._client)
            if self._running:
                self._stack = stack.pop_all()
        name = sdk.Names.SESSION_STARTED if self._running else sdk.Names.SESSION_STARTUP_FAILURE
        self._emit(sdk.Event.SESSION_STATUS, name, {})
        return self._running

    def stop(self) -> bool:
        if self._running:
            self._running = False
            if self._poller is not None:
                self._poller.cancel()
                self._poller = None
            self._stack.close()
            self._subscriptions.clear()
            self._services.clear()
            self._emit(sdk.Event.SESSION_STATUS, sdk.Names.SESSION_TERMINATED, {})
        return True

    def openService(self, serviceName: str) -> bool:
        if not self._running:
            return False
        valid = serviceName in (REFDATA_SERVICE, MKTDATA_SERVICE) and self._portal.call(
            _authenticate, self._client
        )
        if valid:
            self._services[serviceName] = service(serviceName)
        name = sdk.Names.SERVICE_OPENED if valid else sdk.Names.SERVICE_OPEN_FAILURE
        self._emit(sdk.Event.SERVICE_STATUS, name, {"serviceName": serviceName})
        return valid

    def getService(self, serviceName: str) -> sdk.Service:
        if serviceName not in self._services:
            raise RuntimeError(f"Open {serviceName} before using it")
        return self._services[serviceName]

    def _cid(self, cid: sdk.CorrelationId | None) -> sdk.CorrelationId:
        if cid is None or cid.type() == sdk.CorrelationId.UNSET_TYPE:
            while (cid := sdk.CorrelationId(next(self._ids))) in self._subscriptions:
                pass
        if cid in self._subscriptions:
            raise ValueError("The correlation ID is already in use")
        return cid

    def sendRequest(
        self, request: sdk.Request, identity: Any = None, correlationId: sdk.CorrelationId | None = None
    ) -> sdk.CorrelationId:
        if identity is not None:
            raise ValueError("The local delegated token supplies the session identity")
        source = self.getService(REFDATA_SERVICE)
        cid = self._cid(correlationId)
        element = request.asElement()
        name = str(element.name())
        definition = source.getOperation(name).getResponseDefinitionAt(0)
        if name == "ReferenceDataRequest":
            payloads = [self._portal.call(reference, self._client, element.toPy())]
        elif name == "HistoricalDataRequest":
            payloads = self._portal.call(history, self._client, element.toPy())
        else:
            raise ValueError(f"Unsupported Bloomberg request {name}")
        for index, payload in enumerate(payloads):
            kind = sdk.Event.RESPONSE if index == len(payloads) - 1 else sdk.Event.PARTIAL_RESPONSE
            self._emit(kind, definition, payload, cid, source)
        return cid

    async def _refresh(self, cid: sdk.CorrelationId, sub: _Subscription) -> None:
        fields = {f: _ALIASES.get(f, f) for f in sub.fields}
        result = await reference(
            self._client, {"securities": [sub.security], "fields": list(dict.fromkeys(fields.values()))}
        )
        if self._subscriptions.get(cid) is not sub:
            return  # Unsubscribed while a delayed HTTP response was in flight.
        row = result.get("securityData", [{}])[0]
        error = result.get("responseError") or row.get("securityError")
        if not error and row.get("fieldExceptions"):
            error = row["fieldExceptions"][0]["errorInfo"]
        if error:
            code = error["code"]
            if (code == 429 or code >= 500) and sub.retries < 3:
                sub.retries += 1
                return
            self._subscriptions.pop(cid, None)
            reason = {"errorCode": code, "category": error["category"], "description": error["message"]}
            self._emit(sdk.Event.SUBSCRIPTION_STATUS, sdk.Names.SUBSCRIPTION_FAILURE, {"reason": reason}, cid)
            return
        sub.retries = 0
        data = row["fieldData"]
        if not sub.last:
            self._emit(sdk.Event.SUBSCRIPTION_STATUS, sdk.Names.SUBSCRIPTION_STARTED, {}, cid)
        snapshot = {name: data[key] for name, key in fields.items()}
        if snapshot != sub.last:
            source = self.getService(MKTDATA_SERVICE)
            definition = source.getEventDefinition("MarketDataEvents")
            self._emit(sdk.Event.SUBSCRIPTION_DATA, definition, snapshot, cid, source)
            sub.last = snapshot

    async def _poll(self) -> None:
        while self._running:
            await asyncio.sleep(self._poll_interval)
            for cid, sub in list(self._subscriptions.items()):
                if self._subscriptions.get(cid) is sub:
                    await self._refresh(cid, sub)

    async def _subscribe(self, subscriptionList: sdk.SubscriptionList) -> None:
        pending: dict[sdk.CorrelationId, _Subscription] = {}
        for index in range(subscriptionList.size()):
            cid = self._cid(subscriptionList.correlationIdAt(index))
            if cid in pending:
                raise ValueError("Duplicate correlation ID in subscription list")
            topic, _, query = subscriptionList.topicStringAt(index).partition("?")
            security = unquote(topic).removeprefix(MKTDATA_SERVICE + "/").lstrip("/").removeprefix("ticker/")
            raw_fields = parse_qs(query).get("fields", [])
            fields = [f.strip().upper() for raw in raw_fields for f in raw.split(",") if f.strip()]
            pending[cid] = _Subscription(security, fields or ["LAST_PRICE"])
        for cid, sub in pending.items():
            self._subscriptions[cid] = sub
            await self._refresh(cid, sub)

    def subscribe(self, subscriptionList: sdk.SubscriptionList) -> None:
        self.getService(MKTDATA_SERVICE)
        self._portal.call(self._subscribe, subscriptionList)
        if self._poller is None:
            self._poller = self._portal.start_task_soon(self._poll)

    def _unsubscribe(self, subscriptionList: sdk.SubscriptionList) -> None:
        for index in range(subscriptionList.size()):
            cid = subscriptionList.correlationIdAt(index)
            if self._subscriptions.pop(cid, None) is not None:
                self._emit(sdk.Event.SUBSCRIPTION_STATUS, sdk.Names.SUBSCRIPTION_TERMINATED, {}, cid)

    def unsubscribe(self, subscriptionList: sdk.SubscriptionList) -> None:
        self.getService(MKTDATA_SERVICE)
        self._portal.call(self._unsubscribe, subscriptionList)

    def tryNextEvent(self) -> sdk.Event | None:
        try:
            return self._events.get_nowait()
        except Empty:
            return None

    def nextEvent(self, timeout: int = 0) -> sdk.Event:
        """Bloomberg timeouts are in milliseconds. Zero waits indefinitely while running."""
        if timeout < 0:
            raise ValueError("Negative event timeout")
        try:
            return self._events.get(block=self._running, timeout=timeout / 1000 if timeout else None)
        except Empty:
            return testutil.createEvent(sdk.Event.TIMEOUT)
