"""Amadeus Self-Service shopping for flights between the shared world's offices."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta
from itertools import permutations
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request

from emulators.core.auth import Grant, OAuthError, bearer_token
from emulators.core.errors import EmulatorError
from emulators.core.ids import stable_hash
from emulators.core.provider import Provider, ProviderContext, external_base
from emulators.core.store import Record

AIRPORTS = {"toronto": "YYZ", "new_york": "JFK", "london": "LHR", "chicago": "ORD"}
CITIES = {"YYZ": "YTO", "JFK": "NYC", "LHR": "LON", "ORD": "CHI"}
CLASSES = {"ECONOMY": 1, "PREMIUM_ECONOMY": 2, "BUSINESS": 3, "FIRST": 5}
CURRENCIES = {"USD": 100, "EUR": 93, "CAD": 135, "GBP": 79}


def _fail(code: int, title: str, detail: str, status: int = 400) -> EmulatorError:
    return EmulatorError(
        status, {"errors": [{"status": status, "code": code, "title": title, "detail": detail}]}
    )


def _auth(ctx: ProviderContext, req: Request) -> Grant:
    grant = ctx.tokens.resolve(bearer_token(req))
    if not grant:
        raise _fail(38190, "Invalid access token", "The access token provided is invalid", 401)
    return grant


def _airport(value: str) -> str:
    if len(value) != 3 or not value.isascii() or not value.isalpha():
        raise _fail(477, "INVALID FORMAT", "Expected a three-letter IATA code.")
    value = value.upper()
    return next((k for k, v in CITIES.items() if v == value), value)


def _leg(ctx: ProviderContext, origin: str, dest: str, day: date, slot: int, index: int) -> Record:
    route = ctx.store["routes"].get(origin + dest)
    start = datetime.combine(day, time(8 + slot * 6), tzinfo=ZoneInfo(route["from"]))
    end = (start.astimezone(UTC) + timedelta(minutes=route["minutes"])).astimezone(ZoneInfo(route["to"]))
    hours, minutes = divmod(route["minutes"], 60)
    duration = f"PT{hours}H{minutes}M"
    return {
        "duration": duration,
        "segments": [
            {
                "departure": {"iataCode": origin, "at": start.replace(tzinfo=None).isoformat()},
                "arrival": {"iataCode": dest, "at": end.replace(tzinfo=None).isoformat()},
                "carrierCode": "6X",
                "number": str(route["number"] + slot),
                "aircraft": {"code": route["aircraft"]},
                "operating": {"carrierCode": "6X"},
                "duration": duration,
                "id": str(index),
                "numberOfStops": 0,
                "blacklistedInEU": False,
            }
        ],
    }


def _offer(
    legs: list[Record], cabin: str, currency: str, amount: int, types: list[str], slot: int, seats: int
) -> Record:
    travelers = []
    total = 0
    for i, kind in enumerate(types, 1):
        fare = amount * {"ADULT": 100, "CHILD": 75, "HELD_INFANT": 10}[kind] // 100
        total += fare
        traveler = {
            "travelerId": str(i),
            "fareOption": "STANDARD",
            "travelerType": kind,
            "price": {"currency": currency, "total": f"{fare}.00", "base": f"{fare}.00"},
            "fareDetailsBySegment": [
                {
                    "segmentId": leg["segments"][0]["id"],
                    "cabin": cabin,
                    "fareBasis": "YHAL",
                    "class": "Y",
                    "includedCheckedBags": {"quantity": 1},
                }
                for leg in legs
            ],
        }
        if kind == "HELD_INFANT":
            traveler["associatedAdultId"] = str(i - types.count("ADULT") - types.count("CHILD"))
        travelers.append(traveler)
    return {
        "type": "flight-offer",
        "id": str(slot + 1),
        "source": "GDS",
        "instantTicketingRequired": False,
        "nonHomogeneous": False,
        "oneWay": False,
        "numberOfBookableSeats": seats,
        "itineraries": legs,
        "price": {
            "currency": currency,
            "total": f"{total}.00",
            "base": f"{total}.00",
            "grandTotal": f"{total}.00",
            "fees": [],
        },
        "pricingOptions": {"fareType": ["PUBLISHED"], "includedCheckedBagsOnly": True},
        "validatingAirlineCodes": ["6X"],
        "travelerPricings": travelers,
    }


def _offer_key(grant: Grant, offer: Record) -> str:
    """Offer IDs restart at one for each search, so bind the complete result to the client."""
    return stable_hash(grant.client_id, grant.user_id, json.dumps(offer, sort_keys=True), length=40)


def _search(ctx: ProviderContext, req: Request, grant: Grant) -> Record:
    q = req.query_params
    for field in ("originLocationCode", "destinationLocationCode", "departureDate", "adults"):
        if not q.get(field):
            raise _fail(32171, "MANDATORY DATA MISSING", field)
    origin = _airport(q["originLocationCode"])
    dest = _airport(q["destinationLocationCode"])
    cabin = q.get("travelClass", "ECONOMY")
    currency = q.get("currencyCode", "EUR")
    try:
        depart = date.fromisoformat(q["departureDate"])
        back = date.fromisoformat(q["returnDate"]) if "returnDate" in q else None
        adults, children, infants = (int(q.get(k, "0")) for k in ("adults", "children", "infants"))
        size = int(q.get("max", "250"))
        limit = int(q.get("maxPrice", "1000000"))
    except ValueError as exc:
        raise _fail(477, "INVALID FORMAT", "Invalid date or number.") from exc
    if depart < ctx.clock.now().date() or (back and back < depart) or (back or depart) == date.max:
        raise _fail(38161, "INVALID DATE", "Invalid travel dates.")
    if not (
        1 <= adults <= 9
        and 0 <= children <= 9 - adults
        and 0 <= infants <= adults
        and size >= 1
        and limit >= 1
    ):
        raise _fail(4926, "INVALID DATA RECEIVED", "Invalid passenger count or request limit.")
    if origin == dest or currency not in CURRENCIES or cabin not in CLASSES:
        raise _fail(4926, "INVALID DATA RECEIVED", "Check route, currency and travel class.")
    include = q.get("includedAirlineCodes", "").split(",")
    exclude = q.get("excludedAirlineCodes", "").split(",")
    if include[0] and exclude[0]:
        raise _fail(2668, "PARAMETER COMBINATION INVALID", "Cannot both include and exclude airlines.")
    route = ctx.store["routes"].get(origin + dest)
    offers = []
    if route and "6X" not in exclude and (not include[0] or "6X" in include):
        types = ["ADULT"] * adults + ["CHILD"] * children + ["HELD_INFANT"] * infants
        seats = (
            min(route["seats"], ctx.store["routes"].get(dest + origin)["seats"]) if back else route["seats"]
        )
        for slot in range(min(2, size)):
            legs = [_leg(ctx, origin, dest, depart, slot, 1)]
            if back:
                legs.append(_leg(ctx, dest, origin, back, slot, 2))
                if legs[0]["segments"][0]["arrival"]["at"] >= legs[1]["segments"][0]["departure"]["at"]:
                    continue
            amount = (route["fare"] + slot * 30) * len(legs) * CLASSES[cabin] * CURRENCIES[currency] // 100
            if amount > limit or seats < adults + children:
                continue
            offer = _offer(legs, cabin, currency, amount, types, slot, seats)
            offers.append(offer)
            ctx.store["offers"].put_as(
                _offer_key(grant, offer), {"expires": ctx.clock.timestamp() + 1800, "offer": offer}
            )
    result = {
        "meta": {
            "count": len(offers),
            "links": {"self": external_base(req) + "/v2/shopping/flight-offers?" + str(q)},
        },
        "data": offers,
    }
    if offers:
        result["dictionaries"] = {
            "locations": {
                k: {"cityCode": CITIES[k], "countryCode": ctx.store["airports"].get(k)["country"]}
                for k in (origin, dest)
            },
            "currencies": {currency: currency},
            "carriers": {"6X": ctx.world.org.name},
            "aircraft": {route["aircraft"]: "B787" if route["aircraft"] == "788" else "A320"},
        }
    return result


class Amadeus(Provider):
    name = "amadeus"
    title = "Amadeus Self-Service"
    description = "Flight offers search, fare confirmation and availability for Halcyon office travel."
    hosts = ("test.api.amadeus.com", "api.amadeus.com")
    default_port = 44139
    credentials = {"client_id": "local", "client_secret": "local-secret"}

    def seed(self, ctx: ProviderContext) -> None:
        ctx.tokens.register_client(**self.credentials)
        for office in ctx.world.offices:
            if office.id in AIRPORTS:
                ctx.store["airports"].put(
                    {
                        "id": AIRPORTS[office.id],
                        "country": office.address.country_code,
                        "zone": office.timezone,
                    }
                )
        for n, (a, b) in enumerate(permutations(ctx.store["airports"], 2)):
            transatlantic = "LHR" in (a["id"], b["id"])
            ctx.store["routes"].put(
                {
                    "id": a["id"] + b["id"],
                    "from": a["zone"],
                    "to": b["zone"],
                    "minutes": 450 if transatlantic else 110,
                    "aircraft": "788" if transatlantic else "320",
                    "number": 100 + 2 * n,
                    "fare": 550 if transatlantic else 180,
                    "seats": 9,
                }
            )

    def error_body(self, status: int, code: str, message: str) -> Record:
        return {
            "errors": [
                {
                    "status": status,
                    "code": 38196 if status == 404 else 38189,
                    "title": code,
                    "detail": message,
                }
            ]
        }

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        @app.post("/v1/security/oauth2/token")
        async def token(req: Request) -> Record:
            form = await req.form()
            if form.get("grant_type") != "client_credentials":
                raise EmulatorError(
                    400, {"error": "unsupported_grant_type", "error_description": "Use client_credentials."}
                )
            key, secret = str(form.get("client_id", "")), str(form.get("client_secret", ""))
            try:
                if not secret:
                    raise OAuthError("invalid_client")
                ctx.tokens.authenticate_client(key, secret)
            except OAuthError as exc:
                raise EmulatorError(
                    401,
                    {
                        "error": "invalid_client",
                        "error_description": "Client credentials are invalid",
                        "code": 38187,
                    },
                ) from exc
            grant = ctx.tokens.issue_access(
                client_id=key, user_id=None, app_only=True, ttl=timedelta(seconds=1799)
            )
            return {
                "type": "amadeusOAuth2Token",
                "username": ctx.world.active_employees[0].email,
                "application_name": ctx.world.org.name,
                "client_id": key,
                "token_type": "Bearer",
                "access_token": grant.token,
                "expires_in": 1799,
                "state": "approved",
                "scope": "",
            }

        @app.get("/v2/shopping/flight-offers")
        async def search(req: Request) -> Record:
            return _search(ctx, req, _auth(ctx, req))

        @app.post("/v1/shopping/flight-offers/pricing")
        async def price(req: Request, body: Record) -> Record:
            grant = _auth(ctx, req)
            data = body.get("data")
            if (
                not isinstance(data, dict)
                or data.get("type") != "flight-offers-pricing"
                or not isinstance(data.get("flightOffers"), list)
                or not 1 <= len(data["flightOffers"]) <= 6
            ):
                raise _fail(477, "INVALID FORMAT", "Provide one to six flight offers.")
            results = []
            for item in data["flightOffers"]:
                entry = ctx.store["offers"].get(_offer_key(grant, item)) if isinstance(item, dict) else None
                if not entry or entry["expires"] <= ctx.clock.timestamp():
                    raise _fail(34651, "SEGMENT SELL FAILURE", "Flight offer no longer available.")
                offer = entry["offer"]
                for leg in offer["itineraries"]:
                    seg = leg["segments"][0]
                    route = ctx.store["routes"].get(seg["departure"]["iataCode"] + seg["arrival"]["iataCode"])
                    needed = sum(t["travelerType"] != "HELD_INFANT" for t in offer["travelerPricings"])
                    if needed > route["seats"]:
                        raise _fail(34651, "SEGMENT SELL FAILURE", "Insufficient seats.")
                results.append(offer)
            return {"data": {"type": "flight-offers-pricing", "flightOffers": results}}


PROVIDER = Amadeus()


@PROVIDER.action("set_availability")
def availability(ctx: ProviderContext, payload: Record) -> Record:
    route = ctx.store["routes"].get(payload.get("route"))
    seats = payload.get("seats")
    if not route or type(seats) is not int or not 0 <= seats <= 9:
        raise _fail(477, "INVALID FORMAT", "Expected route and seats (0 to 9).")
    route["seats"] = seats
    return {"route": route["id"], "seats": seats}
