"""Native adapters for the pinned catalogs bundled by scripts/gen_mirror_schemas.py."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from .protocol import McpCallContext, McpError, McpTool

Record = dict[str, Any]
Handler = Callable[[str, McpCallContext, Record], Awaitable[Any]]
_CATALOGS = json.loads(Path(__file__).with_name("mirror_schemas.json").read_text(encoding="utf8"))


def mirror_tools(provider: str, handler: Handler) -> list[McpTool]:
    return [
        McpTool(
            name=t["name"],
            description=t["description"],
            input_schema=t["inputSchema"],
            annotations=t.get("annotations"),
            execution=t.get("execution"),
            handler=partial(handler, t["name"]),
        )
        for t in _CATALOGS[provider]
    ]


def _path(template: str, args: Record) -> str:
    """Only interpolate quoted path parameters into a fixed local route."""

    def parameter(match: re.Match[str]) -> str:
        value = str(args.pop(match[1]))
        if not value or value in (".", ".."):
            raise ValueError("Invalid path parameter")
        return quote(value, safe="")

    return re.sub(r"\{(\w+)\}", parameter, template)


async def twilio(name: str, call: McpCallContext, arguments: Record) -> Any:
    method, template = _CATALOGS["routes"][name.removeprefix("TwilioApiV2010--")]
    credentials = call.ctx.provider.info(call.ctx)["credentials"]
    args = dict(arguments)
    path = _path(template, args)
    response = await call.request(
        method,
        path,
        host="api.twilio.com",
        auth=(credentials["account_sid"], credentials["auth_token"]),
        params=args if method == "GET" else None,
        data=args if method == "POST" else None,
    )
    if response.status_code == 204:
        # The pinned package attempts to parse the empty success response as JSON.
        raise McpError(-32603, "An error occurred while making the request")
    if response.is_error:
        raise RuntimeError(f"HTTP {response.status_code} on {method} {path}: {response.text[:600]}")
    if response.is_redirect and name.endswith("--FetchRecordingAddOnResultPayloadData"):
        # Only fetch the local payload route, never follow a redirect to an arbitrary URL.
        target = urlsplit(response.headers["location"]).path.removeprefix("/twilio")
        if not re.fullmatch(r"/2010-04-01/LocalPayloads/[A-Za-z0-9]+\.json", target):
            raise ValueError("Unexpected payload route")
        return await call.api_json(
            "GET", target, host="api.twilio.com", auth=(credentials["account_sid"], credentials["auth_token"])
        )
    if "json" in response.headers.get("content-type", ""):
        return response.json()
    return response.text


_NOTION = {
    "get-user": ("GET", "users/{user_id}"),
    "get-users": ("GET", "users"),
    "get-self": ("GET", "users/me"),
    "post-search": ("POST", "search"),
    "get-block-children": ("GET", "blocks/{block_id}/children"),
    "patch-block-children": ("PATCH", "blocks/{block_id}/children"),
    "retrieve-a-block": ("GET", "blocks/{block_id}"),
    "update-a-block": ("PATCH", "blocks/{block_id}"),
    "delete-a-block": ("DELETE", "blocks/{block_id}"),
    "retrieve-a-page": ("GET", "pages/{page_id}"),
    "patch-page": ("PATCH", "pages/{page_id}"),
    "post-page": ("POST", "pages"),
    "retrieve-a-page-property": ("GET", "pages/{page_id}/properties/{property_id}"),
    "retrieve-a-comment": ("GET", "comments"),
    "create-a-comment": ("POST", "comments"),
    "query-data-source": ("POST", "data_sources/{data_source_id}/query"),
    "retrieve-a-data-source": ("GET", "data_sources/{data_source_id}"),
    "update-a-data-source": ("PATCH", "data_sources/{data_source_id}"),
    "create-a-data-source": ("POST", "data_sources"),
    "list-data-source-templates": ("GET", "data_sources/{data_source_id}/templates"),
    "retrieve-a-database": ("GET", "databases/{database_id}"),
    "move-page": ("POST", "pages/{page_id}/move"),
    "retrieve-page-markdown": ("GET", "pages/{page_id}/markdown"),
    "update-page-markdown": ("PATCH", "pages/{page_id}/markdown"),
}


async def notion(name: str, call: McpCallContext, arguments: Record) -> Any:
    method, template = _NOTION[name.removeprefix("API-")]
    args = dict(arguments)
    path = "/v1/" + _path(template, args)
    version = args.pop("Notion-Version", "2026-03-11")
    if call.user or call.access_token:
        token = await call.bearer_token(host="api.notion.com")
    else:
        token = call.ctx.provider.info(call.ctx)["credentials"]["internal_token"]
    for key, value in list(args.items()):
        if (
            isinstance(value, str)
            and value.lstrip().startswith(("{", "["))
            and key not in {"query", "start_cursor"}
        ):
            try:
                args[key] = json.loads(value)
            except ValueError:
                pass
    params = {}
    if "filter_properties" in args:
        params["filter_properties"] = args.pop("filter_properties")
    if method == "GET":
        params.update(args)
    return await call.api_json(
        method,
        path,
        host="api.notion.com",
        headers={"Authorization": f"Bearer {token}", "Notion-Version": version},
        params=params,
        json_body=args if method in ("POST", "PATCH") else None,
    )


_ACCOUNTING = "/api.xro/2.0/"
_PAYROLL = "/payroll.xro/2.0/"
_XERO_RESOURCES = {
    "contact": "Contacts",
    "credit-note": "CreditNotes",
    "invoice": "Invoices",
    "quote": "Quotes",
    "manual-journal": "ManualJournals",
    "item": "Items",
    "bank-transaction": "BankTransactions",
    "payment": "Payments",
    "tracking-category": "TrackingCategories",
}
_XERO_LIST = {
    "organisation-details": "Organisation",
    "accounts": "Accounts",
    "contacts": "Contacts",
    "invoices": "Invoices",
    "items": "Items",
    "payments": "Payments",
    "quotes": "Quotes",
    "credit-notes": "CreditNotes",
    "manual-journals": "ManualJournals",
    "tax-rates": "TaxRates",
    "bank-transactions": "BankTransactions",
    "contact-groups": "ContactGroups",
    "tracking-categories": "TrackingCategories",
    "trial-balance": "Reports/TrialBalance",
    "profit-and-loss": "Reports/ProfitAndLoss",
    "report-balance-sheet": "Reports/BalanceSheet",
    "aged-receivables-by-contact": "Reports/AgedReceivablesByContact",
    "aged-payables-by-contact": "Reports/AgedPayablesByContact",
}
_PAYROLL_ROUTES = {
    "list-payroll-employees": ("GET", "Employees"),
    "list-payroll-employee-leave": ("GET", "Employees/{employeeId}/Leave"),
    "list-payroll-leave-periods": ("GET", "Employees/{employeeId}/LeavePeriods"),
    "list-payroll-employee-leave-types": ("GET", "Employees/{employeeId}/LeaveTypes"),
    "list-payroll-employee-leave-balances": ("GET", "Employees/{employeeId}/LeaveBalances"),
    "list-payroll-leave-types": ("GET", "LeaveTypes"),
    "list-timesheets": ("GET", "Timesheets"),
    "create-timesheet": ("POST", "Timesheets"),
    "get-timesheet": ("GET", "Timesheets/{timesheetID}"),
    "delete-timesheet": ("DELETE", "Timesheets/{timesheetID}"),
    "approve-timesheet": ("POST", "Timesheets/{timesheetID}/Approve"),
    "revert-timesheet": ("POST", "Timesheets/{timesheetID}/RevertToDraft"),
    "add-timesheet-line": ("POST", "Timesheets/{timesheetID}/Lines"),
    "update-timesheet-line": ("PUT", "Timesheets/{timesheetID}/Lines/{timesheetLineID}"),
}


def _xero_record(args: Record) -> Record:
    result = {}
    for field, value in args.items():
        key = "JournalLines" if field == "manualJournalLines" else field[0].upper() + field[1:]
        if field in ("contactId", "bankAccountId", "invoiceId", "accountId"):
            resource = key[:-2]
            result[resource] = {("Account" if resource == "BankAccount" else resource) + "ID": value}
        elif field == "email":
            result["EmailAddress"] = value
        elif field == "phone":
            result["Phones"] = [{"PhoneType": "DEFAULT", "PhoneNumber": value}]
        elif field == "address":
            result["Addresses"] = [_xero_record(value)]
        elif isinstance(value, list):
            result[key] = [_xero_record(v) if isinstance(v, dict) else v for v in value]
        elif isinstance(value, dict):
            result[key] = _xero_record(value)
        else:
            result[key] = value
    return result


async def xero(name: str, call: McpCallContext, arguments: Record) -> Any:
    args = dict(arguments)
    host = "api.xero.com"
    headers = {"Authorization": f"Bearer {await call.bearer_token(host=host)}", "Accept": "application/json"}
    conns = await call.api_json("GET", "/connections", host=host, headers=headers)
    if not conns:
        raise ValueError("No connected Xero organisation.")
    headers["xero-tenant-id"] = conns[0]["tenantId"]

    async def send(method: str, path: str, body: Record | None = None, params: Record | None = None) -> Any:
        return await call.api_json(method, path, host=host, headers=headers, json_body=body, params=params)

    if name in _PAYROLL_ROUTES:
        method, template = _PAYROLL_ROUTES[name]
        route = _PAYROLL + _path(template, args)
        if method == "GET":
            return await send(method, route, params=args)
        return await send(method, route, args.get("timesheetLine", args) or None)
    action, kind = name.split("-", 1)
    if action == "list":
        route = _ACCOUNTING + _XERO_LIST[kind]
        if kind == "contact-groups" and "contactGroupId" in args:
            route += _path("/{contactGroupId}", args)
        if "modifiedAfter" in args:
            headers["If-Modified-Since"] = args.pop("modifiedAfter")
        if "reportDate" in args:
            args["date"] = args.pop("reportDate")
        if "manualJournalId" in args:
            route += _path("/{manualJournalId}", args)
        for key, value in args.items():
            if isinstance(value, list):
                args[key] = ",".join(map(str, value))
        return await send("GET", route, params=args)
    if kind == "tracking-options":
        route = _ACCOUNTING + _path("TrackingCategories/{trackingCategoryId}/Options", args)
        results = []
        if action == "create":
            for option in args["optionNames"]:
                results.extend((await send("PUT", route, {"Name": option}))["Options"])
        else:
            for item in args["options"]:
                fields = dict(item)
                path = route + _path("/{trackingOptionId}", fields)
                results.extend((await send("POST", path, _xero_record(fields)))["Options"])
        return {"Options": results}
    route = _ACCOUNTING + _XERO_RESOURCES[kind]
    if action == "update":
        key = next(k for k in args if k.lower() == kind.replace("-", "") + "id")
        route += _path("/{" + key + "}", args)
    body = _xero_record(args)
    if action == "create" and kind == "credit-note":
        body["Type"] = "ACCRECCREDIT"
    return await send("PUT" if action == "create" else "POST", route, body)
