from datetime import date, datetime, time
from decimal import Decimal
import re

from .catalog import money, phrase_in
from .display import date_label, time_label
from .inventory import UnresolvedInventory, location_matches


ROUTE_REQUEST = re.compile(r"\bfrom\s+(.+?)\s+to\s+([^?!.;,]+)", re.I)
TRIP_REF = re.compile(
    r"\b(?:sailing|voyage|ferry|train|flight|trip|bus|departure|service)\s+"
    r"(?:(?:number|no\.?|id|code)\s+)?#?\s*([a-z]*\d[a-z0-9-]*|[a-z]+-\d[a-z0-9-]*)\b", re.I,
)
STANDALONE_CODE = re.compile(r"\b[a-z]+-\d[a-z0-9-]*\b", re.I)
FARE = re.compile(r"\b(fares?|how much|cheapest|prices?|cost|lowest)\b", re.I)
DURATION = re.compile(r"\b(how long|duration|travel time|journey time)\b", re.I)
DEPARTURE = re.compile(r"\b(depart|departs|departing|departure|leave|leaves)\b", re.I)
ARRIVAL = re.compile(r"\b(arrive|arrives|arriving|arrival|get there)\b", re.I)
BICYCLE_SPACES = re.compile(r"\b(bicycles?|bikes?|cycles?)\b", re.I)
SEATS = re.compile(r"\b(seats?|seating|passenger spaces)\b", re.I)
TRIP_STATUS = re.compile(r"\b(status|cancell?ed|on time|delayed|still (?:take|running))\b", re.I)
PASSENGER_GROUP = re.compile(r"\b(adults?|children|child|infants?|seniors?|students?|youth)\b", re.I)


def route_for(conn, transit, match):
    locations = transit.locations.rows(conn, limit=201)
    if len(locations) > 200:
        raise UnresolvedInventory("The origin and destination could not be safely resolved")
    origin = location_matches(locations, match[1])
    destination = location_matches(locations, match[2])
    if len(origin) != 1 or len(destination) != 1:
        raise UnresolvedInventory("A specific origin and destination are required")
    candidates = transit.routes.rows(conn, where=("origin", origin[0]["route_key"]), limit=201)
    matches = [row for row in candidates if row["destination"] == destination[0]["route_key"]]
    if len(candidates) > 200 or len(matches) != 1:
        raise UnresolvedInventory("The route could not be resolved uniquely")
    return matches[0], origin[0]["name"], destination[0]["name"]


def fare_answer(conn, transit, route, origin, destination, message):
    if not transit.fares:
        raise UnresolvedInventory("Fare data was not identified")
    candidates = transit.fares.rows(conn, where=("route", route["fare_key"]), limit=101)
    if len(candidates) > 100:
        raise UnresolvedInventory("Too many fares to compare")
    rows = candidates
    for field in ("passenger", "tier"):
        matches = {row[field] for row in candidates if row.get(field) and phrase_in(row[field], message)}
        if matches:
            rows = [row for row in rows if row.get(field) in matches]
        elif field == "passenger" and PASSENGER_GROUP.search(message):
            raise UnresolvedInventory("The requested passenger fare could not be identified")
    if not rows or any(row["amount"] is None or row["amount"] < 0 for row in rows):
        raise UnresolvedInventory("No confirmed fare")

    cheapest = bool(re.search(r"\b(cheapest|lowest|least expensive)\b", message, re.I))
    if cheapest:
        currencies = {row.get("currency") for row in rows}
        if len(rows) > 1 and (len(currencies) != 1 or not next(iter(currencies))):
            raise UnresolvedInventory("The fares cannot be compared in one currency")
        minimum = min(row["amount"] for row in rows)
        rows = [row for row in rows if row["amount"] == minimum]
    if len(rows) > 8:
        raise UnresolvedInventory("A more specific fare is needed")
    prices = []
    for row in rows:
        label = " ".join(row[field] for field in ("tier", "passenger") if row.get(field))
        amount = money(row["amount"], row.get("currency") or "")
        prices.append(f"{label} fare {amount}" if label else amount)
    return f"{origin} to {destination}: " + ", ".join(dict.fromkeys(prices)) + "."


def scheduled_time(value):
    if isinstance(value, datetime):
        return f"on {date_label(value)} at {time_label(value)}"
    if isinstance(value, date):
        return f"on {date_label(value)}"
    if isinstance(value, time):
        return f"at {time_label(value)}"
    raise UnresolvedInventory("The scheduled time is missing")


def trip_answer(conn, transit, reference, intent):
    if not transit.trips:
        raise UnresolvedInventory("Scheduled services were not identified")
    matches = []
    for code in dict.fromkeys((reference, reference.upper())):
        matches = transit.trips.rows(conn, where=("id", code), limit=2)
        if matches:
            break
    if len(matches) != 1:
        raise UnresolvedInventory("The service reference could not be resolved")
    trip = matches[0]
    status = trip.get("status")
    label = f"Service {trip['id']}"
    if status and str(status).casefold() in {"cancelled", "canceled", "suspended"}:
        return f"{label} is {status}."
    if intent in {"departure", "arrival"}:
        verb = "departs" if intent == "departure" else "arrives"
        return f"{label} {verb} {scheduled_time(trip.get(intent))}."
    if intent in {"seats", "bicycles"}:
        quantity = trip.get(intent)
        if not isinstance(quantity, (int, Decimal)) or quantity < 0 or quantity % 1:
            raise UnresolvedInventory("Remaining capacity is unavailable")
        noun = "seat" if intent == "seats" else "bicycle space"
        suffix = "" if quantity == 1 else "s"
        return f"{label} has {int(quantity)} {noun}{suffix} left."
    if status:
        return f"{label} is {status}."
    raise UnresolvedInventory("The service status is missing")


def answer_transit(conn, transit, message, prior_trip):
    if not transit:
        return None
    route = ROUTE_REQUEST.search(message)
    if route and (FARE.search(message) or DURATION.search(message)):
        record, origin, destination = route_for(conn, transit, route)
        if FARE.search(message):
            return fare_answer(conn, transit, record, origin, destination, message), None
        duration = record.get("duration")
        if duration is None or duration <= 0:
            raise UnresolvedInventory("The route duration is unrecorded")
        unit = transit.duration_unit.rstrip("s") if duration == 1 else transit.duration_unit
        return f"The trip from {origin} to {destination} takes {duration} {unit}.", None

    intent = next((role for pattern, role in (
        (BICYCLE_SPACES, "bicycles"), (SEATS, "seats"), (ARRIVAL, "arrival"),
        (DEPARTURE, "departure"), (TRIP_STATUS, "status"),
    ) if pattern.search(message)), None)
    references = {match[1] for match in TRIP_REF.finditer(message)}
    if intent:
        references.update(STANDALONE_CODE.findall(message))
    if len(references) > 1:
        raise UnresolvedInventory("A single service reference is required")
    reference = next(iter(references), prior_trip if intent else None)
    if reference:
        return trip_answer(conn, transit, reference, intent), reference
    return None
