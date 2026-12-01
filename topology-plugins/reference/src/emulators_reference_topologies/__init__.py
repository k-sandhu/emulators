"""Reference graphs describe integrations, not executable connector processes."""

from __future__ import annotations

from emulators.topologies import ConnectorEdge as Edge
from emulators.topologies import ProviderBinding as Binding
from emulators.topologies import Topology


def professional_services() -> Topology:
    return Topology(
        id="professional-services",
        title="Professional services meeting archive",
        providers=(
            Binding("meetings", "zoom"),
            Binding("archive", "google"),
            Binding("notifications", "slack"),
        ),
        edges=(
            Edge(
                "meetings", "archive", "recording transcript completed", "archive WebVTT in engagement folder"
            ),
            Edge("archive", "notifications", "archive completed", "post archive link"),
        ),
    )


def regional_freight() -> Topology:
    return Topology(
        id="regional-freight",
        title="Regional freight delivery",
        providers=(
            Binding("shipments", "airtable"),
            Binding("proof", "google"),
            Binding("messaging", "twilio"),
            Binding("accounting", "quickbooks"),
        ),
        edges=(
            Edge("shipments", "proof", "delivery milestone", "store proof of delivery"),
            Edge("shipments", "messaging", "delivery milestone", "notify recipient"),
            Edge("shipments", "accounting", "delivery completed", "create freight invoice"),
            Edge("messaging", "shipments", "delivery status callback", "update notification status"),
        ),
    )


def b2b_saas() -> Topology:
    return Topology(
        id="b2b-saas",
        title="B2B SaaS billing",
        providers=(
            Binding("billing", "stripe"),
            Binding("crm", "hubspot"),
            Binding("ledger", "xero"),
            Binding("exceptions", "slack"),
        ),
        edges=(
            Edge("billing", "crm", "invoice or refund event", "update plan and renewal fields"),
            Edge("billing", "ledger", "invoice or refund event", "post or reconcile accounting entry"),
            Edge("billing", "exceptions", "repeated processing failure", "notify operations"),
        ),
    )


def microsoft_advisory() -> Topology:
    return Topology(
        id="microsoft-advisory",
        title="Microsoft advisory meeting archive",
        providers=(
            Binding("meetings", "microsoft"),
            Binding("archive", "microsoft"),
            Binding("notifications", "microsoft"),
        ),
        edges=(
            Edge("meetings", "archive", "meeting transcript completed", "archive in SharePoint"),
            Edge("archive", "notifications", "archive completed", "post link to Teams"),
        ),
    )
