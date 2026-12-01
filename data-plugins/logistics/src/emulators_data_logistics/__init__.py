"""A fictional freight and fulfillment services organisation."""

from __future__ import annotations

from datetime import datetime

from emulators.world.model import World
from emulators_data_logistics.adapter import adapt

CONFIG = {
    "key": "logistics",
    "name": "Northstar Freight Network",
    "legal_name": "Northstar Freight Network Ltd.",
    "slug": "northstarfreight",
    "domain": "northstarfreight.example",
    "industry": "Freight and logistics",
    "client_industry": "Shipping and distribution",
    "service": "Logistics operations",
    "engagement": "Freight capacity and delivery review",
    "document": "Freight capacity, lane utilization and delivery plan",
    "meeting": "Shipment planning review",
    "meeting_description": "Review delivery milestones, capacity and exception handling.",
    "clients": [
        "Harborline Foods",
        "Maple Ridge Retail",
        "Cedar Coast Supplies",
        "Blue River Components",
        "Summit Packaging",
        "North Shore Medical Supply",
        "Prairie Field Equipment",
        "Granite Housewares",
        "Silver Lake Produce",
        "Pinegate Manufacturing",
        "Horizon Consumer Goods",
        "Portside Materials",
        "Oak Valley Textiles",
        "Willowbrook Distributors",
        "Redwood Industrial Parts",
        "Clearwater Foods",
        "Westhaven Electronics",
        "Bridgewater Wholesale",
        "Aurora Cold Chain",
        "Meadowbrook Brands",
        "Ironwood Machinery",
        "Riverton Goods",
        "Lakeside Furnishings",
        "Evergreen Commodities",
    ],
}


def build(seed: str, anchor: datetime) -> World:
    return adapt(seed, anchor, CONFIG)
