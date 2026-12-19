"""Named provider bundles/profiles for lightweight subset installs and runtime selection.

Users can select a subset of emulators by provider name or by ``@profile`` / ``--profile``:

    uv run emulators serve --profile logistics,storage
    uv run emulators serve --providers @clinical,sftp
    EmulatorHub(providers=["@warehouse", "s3"])
"""

from __future__ import annotations

from collections.abc import Iterable

PROFILES: dict[str, tuple[str, ...]] = {
    "workspace": ("microsoft", "google", "box", "dropbox"),
    "storage": ("filesystem", "sftp", "s3", "box", "dropbox"),
    "desktop": ("drake", "cch", "lis", "bloomberg"),
    "portfolio": (
        "questrade",
        "alpaca",
        "alphavantage",
        "bloomberg",
        "yahoofinance",
        "eodhd",
        "nasdaq",
        "macrodata",
        "marketfiles",
        "cryptomarkets",
        "predictionmarkets",
    ),
    "crm": ("salesforce", "hubspot", "zendesk"),
    "finance": (
        "stripe",
        "quickbooks",
        "xero",
        "square",
        "plaid",
        "wise",
        "moderntreasury",
        "alpaca",
        "alphavantage",
        "questrade",
        "root",
    ),
    "messaging": ("slack", "twilio", "meta", "zoom", "webex"),
    "productivity": ("notion", "atlassian", "asana", "trello", "airtable"),
    "healthcare": ("epic", "cerner", "healthcare", "lis", "benchling"),
    "clinical": ("epic", "cerner", "healthcare", "lis", "benchling"),
    "warehouse": ("shipbob", "cin7", "shopify"),
    "inventory": ("shipbob", "cin7", "shopify"),
    "logistics": ("onfleet", "samsara", "project44", "easypost"),
    "supply_chain": ("shipbob", "cin7", "shopify", "onfleet", "samsara", "project44", "easypost"),
    "devtools": ("github", "gitlab", "bitbucket", "linear", "pagerduty", "atlassian", "slack"),
    "support": ("zendesk", "servicenow", "intercom", "pagerduty", "slack", "twilio"),
    "design": ("figma", "notion", "box", "google"),
    "hr": ("bamboohr", "greenhouse", "gusto", "checkr"),
    "recruiting": ("greenhouse", "checkr", "bamboohr"),
    "legal_edu_hr": ("clio", "canvas", "checkr", "bamboohr", "greenhouse", "gusto", "amadeus"),
    "operations": (
        "lis",
        "benchling",
        "shipbob",
        "cin7",
        "onfleet",
        "samsara",
        "project44",
        "filesystem",
        "sftp",
        "s3",
    ),
}


def expand_provider_selection(
    providers: Iterable[str] | None = None,
    *,
    profiles: Iterable[str] | None = None,
) -> list[str] | None:
    """Expand ``@profile`` tokens and ``--profile`` names into a deduplicated provider list."""
    raw_items: list[str] = []
    if profiles:
        for prof in profiles:
            key = prof.strip().lower().lstrip("@")
            if not key:
                continue
            if key not in PROFILES:
                raise ValueError(f"unknown profile {prof!r}; available: {sorted(PROFILES)}")
            raw_items.extend(PROFILES[key])
    if providers is not None:
        for item in providers:
            token = item.strip()
            if not token:
                continue
            if token.startswith("@"):
                key = token[1:].lower()
                if key not in PROFILES:
                    raise ValueError(f"unknown profile {token!r}; available: {sorted(PROFILES)}")
                raw_items.extend(PROFILES[key])
            else:
                raw_items.append(token)
    if not raw_items:
        return None
    return list(dict.fromkeys(raw_items))
