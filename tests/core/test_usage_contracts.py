"""One authenticated host/prefix transaction and configurable subscription boundary per provider."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from xml.etree import ElementTree

import httpx
import pytest

from emulators.core.hub import EmulatorHub
from emulators.mcp.registry import discover_mcp_specs
from emulators.testing.helpers import bearer

# Successful response anchors. An array or XML document is checked separately.
PROBES = {
    "airtable": ("api.airtable.com/v0/meta/bases", "bases"),
    "alpaca": ("paper-api.alpaca.markets/v2/account", "id"),
    "alphavantage": ("www.alphavantage.co/query?function=GLOBAL_QUOTE&symbol=HAG001", "Global Quote"),
    "amadeus": (
        "test.api.amadeus.com/v2/shopping/flight-offers?originLocationCode=YYZ&destinationLocationCode=LON&departureDate=2090-05-10&adults=2",
        "data",
    ),
    "asana": ("app.asana.com/api/1.0/users/me", "data"),
    "atlassian": ("halcyonadvisory.atlassian.net/rest/api/3/myself", "accountId"),
    "bamboohr": ("api.bamboohr.com/api/gateway.php/halcyonadvisory/v1/employees/directory", "employees"),
    "benchling": ("halcyonadvisory.benchling.com/api/v2/projects", "projects"),
    "bitbucket": ("api.bitbucket.org/2.0/user", "uuid"),
    "bloomberg": ("bloomberg.emulators.local/v1/session", "user"),
    "box": ("api.box.com/2.0/users/me", "id"),
    "canvas": ("canvas.instructure.com/api/v1/courses", "[]"),
    "cch": ("cch.emulators.local/api/v1/me", "user"),
    "cerner": (
        "fhir-ehr.cerner.com/r4/ec2458f2-1e24-41c8-b71b-0e701af7583d/Patient?identifier=p018",
        "resourceType",
    ),
    "checkr": ("api.checkr.com/v1/candidates", "object"),
    "cin7": ("inventory.dearsystems.com/ExternalApi/v2/ref/location", "Total"),
    "clio": ("app.clio.com/api/v4/users/who_am_i", "data"),
    "cryptomarkets": ("data-api.binance.vision/api/v3/exchangeInfo?permissions=SPOT", "symbols"),
    "drake": ("drake.emulators.local/api/v1/screens", "screens"),
    "dropbox": ("api.dropboxapi.com/2/users/get_current_account", "account_id"),
    "easypost": ("api.easypost.com/v2/trackers", "trackers"),
    "eodhd": ("eodhd.com/api/eod/HAG.US", "[]"),
    "epic": ("fhir.epic.com/interconnect-fhir-oauth/api/FHIR/R4/Patient?identifier=p018", "resourceType"),
    "figma": ("api.figma.com/v1/me", "id"),
    "filesystem": ("fs.halcyonadvisory.example/v1/mounts", "mounts"),
    "github": ("api.github.com/user", "login"),
    "gitlab": ("gitlab.com/api/v4/user", "id"),
    "google": ("www.googleapis.com/drive/v3/files", "files"),
    "greenhouse": ("harvest.greenhouse.io/v1/jobs", "[]"),
    "gusto": ("api.gusto.com/v1/token_info", "resource_owner"),
    "healthcare": (
        "healthcare.googleapis.com/v1/projects/halcyon/locations/us-central1/datasets/clinical/hl7V2Stores/main/messages",
        "hl7V2Messages",
    ),
    "hubspot": ("api.hubapi.com/crm/v3/objects/contacts", "results"),
    "intercom": ("api.intercom.io/me", "id"),
    "linear": ("api.linear.app/graphql", "data"),
    "lis": ("api.lis.halcyonadvisory.example/v1/patients", "data"),
    "macrodata": ("www.bankofcanada.ca/valet/observations/FXUSDCAD/json?recent=1", "observations"),
    "marketfiles": ("apewisdom.io/api/v1.0/filter/all-stocks/page/1", "results"),
    "meta": ("graph.facebook.com/v21.0/me", "id"),
    "microsoft": ("graph.microsoft.com/v1.0/me", "id"),
    "moderntreasury": ("app.moderntreasury.com/api/internal_accounts", "[]"),
    "nasdaq": ("api.nasdaq.com/api/quote/HAG/summary?assetclass=stocks", "data"),
    "notion": ("api.notion.com/v1/users/me", "id"),
    "onfleet": ("onfleet.com/api/v2/organization", "id"),
    "pagerduty": ("api.pagerduty.com/services", "services"),
    "plaid": ("sandbox.plaid.com/accounts/get", "accounts"),
    "predictionmarkets": ("gamma-api.polymarket.com/markets?limit=1", "[]"),
    "project44": ("na12.api.project44.com/api/v4/shipments", "results"),
    "questrade": ("api01.iq.questrade.com/v1/accounts", "accounts"),
    "quickbooks": (
        "sandbox-quickbooks.api.intuit.com/v3/company/9341569385067351/companyinfo/9341569385067351",
        "CompanyInfo",
    ),
    "root": ("sandbox.uk.rootplatform.com/v1/insurance/policyholders", "[]"),
    "s3": ("s3.amazonaws.com/", "XML"),
    "salesforce": ("halcyonadvisory.my.salesforce.com/services/data/v62.0/sobjects/", "sobjects"),
    "samsara": ("api.samsara.com/fleet/vehicles", "data"),
    "servicenow": ("halcyonadvisory.service-now.com/api/now/table/incident", "result"),
    "sftp": ("api.sftp.halcyonadvisory.example/api/v2/users", "[]"),
    "shipbob": ("api.shipbob.com/1.0/channel", "[]"),
    "shopify": ("halcyonadvisory.myshopify.com/admin/api/2024-10/shop.json", "shop"),
    "slack": ("slack.com/api/auth.test", "ok"),
    "square": ("connect.squareup.com/v2/locations", "locations"),
    "stripe": ("api.stripe.com/v1/customers", "data"),
    "trello": ("api.trello.com/1/members/me", "id"),
    "twilio": ("api.twilio.com/2010-04-01/Accounts.json", "accounts"),
    "webex": ("webexapis.com/v1/people/me", "id"),
    "wise": ("api.wise.com/v2/profiles", "[]"),
    "xero": ("api.xero.com/connections", "[]"),
    "yahoofinance": ("query1.finance.yahoo.com/v8/finance/chart/HAG?range=5d", "chart"),
    "zendesk": ("halcyon.zendesk.com/api/v2/tickets.json", "tickets"),
    "zoom": ("api.zoom.us/v2/users/me", "id"),
}

POLICY = {
    "default": "standard",
    "clients": {"limited": "restricted"},
    "plans": {
        "standard": {"budgets": [{"limit": 1, "seconds": 10}]},
        "restricted": {"deny": [{"paths": ["/*"]}]},
    },
}


@pytest.fixture(scope="module")
def providers() -> EmulatorHub:
    settings = {k: {"USAGE_POLICY": json.dumps(POLICY)} for k in PROBES}
    hub = EmulatorHub(settings=settings, anchor="2026-10-16")
    assert set(hub.providers) == set(PROBES)
    hub.clock.freeze(hub.world.anchor)
    return hub


@pytest.mark.parametrize("name", sorted(PROBES))
async def test_provider_plan_boundary(name: str, providers: EmulatorHub) -> None:
    ctx = providers.context(name)
    target, anchor = PROBES[name]
    host, path = target.split("/", 1)
    base = "https://" + host
    method = "POST" if name in ("linear", "plaid", "dropbox", "slack") else "GET"
    options: dict[str, Any] = {}
    if name == "linear":
        options["json"] = {"query": "{ viewer { id } }"}
    elif name == "plaid":
        options["json"] = {}
    payload = {} if name in {"sftp", "moderntreasury", "stripe"} else {"user": "p018"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=providers.gateway)) as client:
        issued = await client.post(base + "/_emulator/tokens", json=payload)
        headers = bearer(issued.json()["access_token"])
        if name == "eodhd":
            headers = {}
            options["params"] = {"api_token": issued.json()["access_token"], "fmt": "json"}
        if name == "notion":
            headers["Notion-Version"] = "2026-03-11"
        if name == "quickbooks":
            headers["Accept"] = "application/json"
        response = await client.request(method, base + "/" + path, headers=headers, **options)
        assert response.status_code == 200
        if anchor == "XML":
            assert ElementTree.fromstring(response.content).tag.endswith("ListAllMyBucketsResult")
        else:
            content = response.json()
            if anchor == "[]":
                assert isinstance(content, list)
            else:
                assert anchor in content
                if name == "slack":
                    assert content["ok"] is True
        throttled = await client.request(
            method, f"http://localhost:44080/{name}/{path}", headers=headers, **options
        )
        assert throttled.status_code == 429
        assert int(throttled.headers["Retry-After"]) == 10
        restricted = ctx.tokens.issue_access(client_id="limited", user_id="p018")
        limited = {**options, "headers": bearer(restricted.token)}
        if name == "eodhd":
            limited = {"params": {"api_token": restricted.token, "fmt": "json"}}
        blocked = await client.request(method, base + "/" + path, **limited)
        assert blocked.status_code == 403
        assert (await client.get(base + "/_emulator/health")).status_code == 200
        providers.clock.advance(timedelta(seconds=10))
        restored = await client.request(method, base + "/" + path, headers=headers, **options)
        assert restored.status_code == 200
        assert (await client.post(base + "/_emulator/reset")).status_code == 200
        assert ctx.usage and not ctx.usage.windows


@pytest.mark.parametrize("name", sorted(k for k, s in discover_mcp_specs().items() if s.matches_official))
async def test_mcp_rejects_invalid_identity_before_provider_dispatch(
    name: str, providers: EmulatorHub
) -> None:
    ctx = providers.context(name)
    url = f"https://mcp.{name}.emulators.local/mcp"
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    issued = ctx.tokens.issue_access(client_id="integration", user_id="p018", ttl=timedelta(seconds=2))
    headers = bearer(issued.token)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=providers.gateway)) as client:
        accepted = await client.post(url, headers=headers, json=rpc)
        assert accepted.status_code == 200 and accepted.json()["result"]["tools"]
        conflict = await client.post(url, headers={**headers, "X-Emulator-User": "p035"}, json=rpc)
        assert conflict.status_code == 403
        revoked = ctx.tokens.issue_access(client_id="integration", user_id="p018")
        ctx.tokens.revoke(revoked.token)
        providers.clock.advance(timedelta(seconds=2))
        for auth in [headers, bearer(revoked.token), bearer("invalid")]:
            rejected = await client.post(url, headers=auth, json=rpc)
            assert rejected.status_code == 401
            assert "invalid_token" in rejected.headers["WWW-Authenticate"]
            assert "result" not in rejected.json()
        assert ctx.usage and not ctx.usage.windows
