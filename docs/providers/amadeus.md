# Amadeus Self-Service flight shopping

Use provider `amadeus` with `test.api.amadeus.com` or `api.amadeus.com` through the emulator
transport, the gateway prefix `/amadeus` or local port 44139. Both hosts share the test inventory.

## Seed and access

Flights connect the four world offices at YYZ, JFK, ORD and LHR. City codes YTO, NYC, CHI
and LON map to those airports. Each of the 12 directed routes starts with nine seats on
synthetic carrier 6X. Times use the local time zones of the departure and arrival offices.

Send form fields `client_id=local`, `client_secret=local-secret` and
`grant_type=client_credentials` to the token route and use the Bearer access token for
1,799 seconds. Local tokens from `POST /_emulator/tokens` also work. Offers are bound to
the original client and delegated user, if any.

## Endpoints

| Method | Path | Behaviour |
|---|---|---|
| POST | `/v1/security/oauth2/token` | Client credentials using a URL-encoded form. |
| GET | `/v2/shopping/flight-offers` | [Flight search](https://github.com/amadeus4dev/amadeus-open-api-specification/blob/main/spec/json/FlightOffersSearch_v2_swagger_specification.json) with originLocationCode, destinationLocationCode, departureDate and adults. |
| POST | `/v1/shopping/flight-offers/pricing` | [Confirm prices](https://github.com/amadeus4dev/amadeus-open-api-specification/blob/main/spec/json/FlightOffersPrice_v1_swagger_specification.json) using `{"data":{"type":"flight-offers-pricing","flightOffers":[...]}}` with one to six unmodified offers. |

Try `?originLocationCode=YYZ&destinationLocationCode=LHR&departureDate=2090-05-10&adults=1`.
Search supports returnDate, travelClass, children, infants, currencyCode (EUR, USD, CAD or GBP),
includedAirlineCodes, excludedAirlineCodes, maxPrice and max. Search returns at most two
nonstop options per day. The optional [SDK test](../../tests/sdk/test_amadeus_sdk.py) shows the round trip.

## Actions and webhooks

POST `{"route":"YYZLHR","seats":0}` to `/_emulator/actions/set_availability` between
search and pricing to simulate a sold-out flight. Pricing checks each leg, including the
return flight. Reset restores capacity and invalidates prior offers and tokens.
Shopping has no webhooks or signatures.

## Known gaps

Dates share route-level capacity. Offers last 30 minutes. Schedules, fare classes, fares,
conversion factors and failure details are synthetic. No connecting flights, advanced POST
search, taxes, ancillary services, reservations, passenger records or ticketing.
