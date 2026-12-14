"""Published ceilings for selected API families. Sources and approximations in docs/howto/rate-limits.md."""

from __future__ import annotations

from typing import Any

from emulators.core.usage import Budget, Plan


def _budget(limit: int, seconds: int, *paths: str, **options: Any) -> Budget:
    return Budget(limit=limit, seconds=seconds, paths=list(paths), **options)


def _plan(*rules: Budget) -> Plan:
    return Plan(budgets=list(rules))


def presets(provider: str) -> dict[str, Plan]:
    if provider == "asana":
        return {
            name: _plan(
                _budget(limit, 60, "/api/1.0/*", by="credential"),
                _budget(60, 60, "/api/1.0/workspaces/*/tasks/search", by="credential"),
            )
            for name, limit in [("free", 150), ("paid", 1500)]
        }
    if provider == "box":
        return {
            "standard": _plan(
                _budget(1000, 60, "/2.0/*", by="user"),
                _budget(240, 60, "/2.0/files/content", "/2.0/files/*/content", methods=["POST"], by="user"),
                _budget(6, 1, "/2.0/search", by="user"),
                _budget(60, 60, "/2.0/search", by="user"),
            )
        }
    if provider == "airtable":
        return {
            "standard": _plan(
                _budget(5, 1, "/v0/app*/*", segment=2, cooldown=30),
                _budget(50, 1, "/v0/*", by="user", cooldown=30),
            )
        }
    if provider == "alphavantage":
        return {
            "free": _plan(
                _budget(
                    25,
                    86400,
                    "/query",
                    by="credential",
                    status=200,
                    body={"Information": "The standard API rate limit is 25 requests per day."},
                )
            ),
            "premium": Plan(),
        }
    if provider == "alpaca":
        return {
            name: _plan(_budget(limit, 60, "/v2/stocks/*/bars", "/v2/stocks/bars", by="user"))
            for name, limit in [("basic", 200), ("algo_trader_plus", 10000)]
        }
    if provider == "google":
        return {
            "sheets": _plan(
                *(
                    _budget(limit, 60, "/v4/spreadsheets*", by=owner, methods=methods)
                    for methods in (["GET"], ["PUT", "POST", "PATCH", "DELETE"])
                    for owner, limit in [("client_user", 60), ("client", 300)]
                )
            )
        }
    if provider == "notion":
        return {"standard": _plan(_budget(3, 1, "/v1/*", by="client", exclude=["/v1/oauth/*"]))}
    if provider == "quickbooks":
        return {
            "standard": _plan(
                _budget(500, 60, "/v3/company/*", segment=3),
                _budget(10, 1, "/v3/company/*", segment=3, by="client", cooldown=60),
                _budget(120, 60, "/v3/company/*/batch", segment=3),
                _budget(40, 60, "/v3/company/*/batch", segment=3, by="client"),
            )
        }
    if provider == "linear":
        return {
            name: _plan(
                _budget(
                    limit,
                    3600,
                    "/graphql",
                    by="user",
                    body={
                        "errors": [{"message": "Rate limit exceeded", "extensions": {"code": "RATELIMITED"}}]
                    },
                )
            )
            for name, limit in [("api_key", 2500), ("oauth", 5000)]
        }
    if provider == "stripe":
        return {
            name: _plan(
                _budget(limit, 1, "/v1/*", headers={"Stripe-Rate-Limited-Reason": "global-rate"}),
                _budget(25, 1, "/v1/*", segment=2, headers={"Stripe-Rate-Limited-Reason": "endpoint-rate"}),
                _budget(
                    20,
                    1,
                    "/v1/*/search",
                    methods=["GET"],
                    headers={"Stripe-Rate-Limited-Reason": "endpoint-rate"},
                ),
            )
            for name, limit in [("sandbox", 25), ("live", 100)]
        }
    if provider == "slack":
        return {
            name: _plan(
                _budget(
                    limit,
                    60,
                    "/api/conversations.history",
                    "/api/conversations.replies",
                    by="client",
                    segment=2,
                )
            )
            for name, limit in [("unlisted", 1), ("marketplace", 50), ("internal", 50)]
        }
    if provider == "hubspot":
        crm = ["/crm/*", "/account-info/*", "/owners/*", "/properties/*"]
        return {
            name: _plan(
                _budget(burst, 10, *crm, by="client", exclude=["/crm/*/search"]),
                _budget(daily, 86400, *crm, exclude=["/crm/*/search"]),
                _budget(5, 1, "/crm/*/search"),
            )
            for name, burst, daily in [
                ("free", 100, 250000),
                ("starter", 100, 250000),
                ("professional", 190, 625000),
                ("enterprise", 190, 1000000),
            ]
        }
    if provider == "intercom":
        return {
            name: _plan(
                _budget(1667, 10, "/*", by=owner, exclude=["/auth/*", "/oauth/*"]),
                _budget(4167, 10, "/*", exclude=["/auth/*", "/oauth/*"]),
            )
            for name, owner in [("private", "account"), ("public", "client")]
        }
    if provider == "trello":
        return {
            "standard": _plan(
                _budget(
                    300,
                    10,
                    "/1/*",
                    by="client",
                    body={"error": "API_KEY_LIMIT_EXCEEDED", "message": "Rate limit exceeded"},
                ),
                _budget(100, 10, "/1/*", by="credential"),
                _budget(100, 900, "/1/members/*", by="credential"),
            )
        }
    if provider == "gitlab":
        return {
            name: _plan(
                _budget(2000, 60, "/api/v4/*", by="user"),
                *(
                    [_budget(100, 60, "/api/v4/*", by="user"), _budget(5000, 3600, "/api/v4/*", by="user")]
                    if name == "free"
                    else []
                ),
            )
            for name in ["free", "paid"]
        }
    if provider == "zendesk":
        return {
            name: _plan(_budget(limit, 60, "/api/v2/*"))
            for name, limit in [
                ("team", 200),
                ("growth", 400),
                ("professional", 400),
                ("enterprise", 700),
                ("enterprise_plus", 2500),
            ]
        }
    if provider == "figma":
        plans = {}
        for name, t1, t2, t3 in [
            ("starter", 20, 5, 10),
            ("view", 20, 5, 10),
            ("professional", 10, 25, 50),
            ("organization", 15, 50, 100),
            ("enterprise", 20, 100, 150),
        ]:
            monthly = name in ("view", "starter")
            second = [
                "/v1/files/*/comments*",
                "/v1/files/*/versions",
                "/v1/files/*/images",
                "/v1/teams/*/projects",
                "/v1/projects/*/files",
                "/v2/webhooks*",
                "/v2/teams/*/webhooks",
            ]
            third = ["/v1/me", "/v1/files/*/meta", "/v1/*/components", "/v1/*/styles", "/v1/*/component_sets"]
            plans[name] = _plan(
                _budget(
                    t1,
                    2678400 if monthly else 60,
                    "/v1/files/*",
                    "/v1/images/*",
                    methods=["GET"],
                    by="client_user",
                    exclude=second + third,
                    calendar_month=monthly,
                ),
                _budget(t2, 60, *second, by="client_user"),
                _budget(t3, 60, *third, by="client_user"),
            )
        return plans
    if provider == "clio":
        return {"peak": _plan(_budget(50, 60, "/api/v4/*", by="client_user"))}
    if provider == "bitbucket":
        return {"standard": _plan(_budget(1000, 3600, "/2.0/repositories/*", by="user"))}
    if provider == "benchling":
        return {"standard": _plan(_budget(60, 30, "/api/v2/*"))}
    if provider == "onfleet":
        return {"standard": _plan(_budget(20, 1, "/api/v2/*"))}
    if provider == "samsara":
        return {"standard": _plan(_budget(150, 1, "/*", by="credential", exclude=["/oauth/*"]))}
    if provider == "cin7":
        return {"standard": _plan(_budget(60, 60, "/ExternalApi/*", status=503))}
    if provider == "zoom":
        return {
            name: _plan(
                _budget(limit, 1, "/v2/users/*", methods=["GET"], exclude=["/v2/users/*/*"]),
                *(
                    [_budget(6000, 86400, "/v2/users/*", methods=["GET"], exclude=["/v2/users/*/*"])]
                    if name == "free"
                    else []
                ),
            )
            for name, limit in [("free", 4), ("pro", 30), ("business", 80)]
        }
    if provider == "wise":
        return {
            "platform": _plan(
                _budget(100, 1, "/v[1-4]/*", by="client"), _budget(1000, 60, "/v[1-4]/*", by="client")
            )
        }
    if provider == "questrade":
        return {
            "standard": _plan(
                _budget(30, 1, "/v1/accounts*", "/v1/time", by="user"),
                _budget(30000, 3600, "/v1/accounts*", "/v1/time", by="user"),
                _budget(20, 1, "/v1/markets*", "/v1/symbols*", by="user"),
                _budget(15000, 3600, "/v1/markets*", "/v1/symbols*", by="user"),
            )
        }
    if provider == "easypost":
        return {
            "standard": _plan(
                _budget(
                    5,
                    1,
                    "/v2/trackers",
                    "/v2/shipments",
                    "/v2/addresses",
                    "/v2/refunds",
                    "/v2/pickups",
                    "/v2/events",
                    "/v2/webhooks",
                    methods=["GET"],
                )
            )
        }
    if provider == "microsoft":
        paths = [
            f"/{api}/me/{suffix}*"
            for api in ["v1.0", "beta"]
            for suffix in ["messages", "mailFolders", "sendMail", "events", "calendar", "contacts"]
        ]
        return {"outlook": _plan(_budget(10000, 600, *paths, by="client_user"))}
    if provider == "moderntreasury":
        listing = [
            "/api/" + obj
            for obj in [
                "internal_accounts",
                "external_accounts",
                "counterparties",
                "payment_orders",
                "transactions",
                "returns",
                "incoming_payment_details",
                "expected_payments",
                "virtual_accounts",
            ]
        ]
        return {
            name: _plan(
                _budget(limit, 1, "/api/*", except_get=listing),
                _budget(page, 1, *listing, methods=["GET"]),
            )
            for name, limit, page in [("production", 100, 20), ("sandbox", 25, 5)]
        }
    if provider == "plaid":
        return {
            name: _plan(
                _budget(
                    1200,
                    60,
                    "/accounts/balance/get",
                    by="client",
                    body={
                        "error_type": "RATE_LIMIT_EXCEEDED",
                        "error_code": "ACCOUNTS_BALANCE_GET_LIMIT",
                        "error_message": "Balance request limit exceeded for this client.",
                        "display_message": None,
                    },
                )
            )
            for name in ["sandbox", "production"]
        }
    return {}
