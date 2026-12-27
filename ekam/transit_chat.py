from datetime import date, datetime, time, timedelta
from decimal import Decimal
import re

from .catalog import money, phrase_in
from .display import date_label, time_label
from .inventory import UnresolvedInventory, location_matches
from .language import COUNT_WORD, count_value
from .relations import bounded, one


ROUTE_REQUEST = re.compile(r"\bfrom\s+(.+?)\s+to\s+([^?!.;,]+)", re.I)
TRIP_REF = re.compile(
    r"\b(?:sailing|voyage|ferry|train|flight|trip|bus|departure|service)\s+"
    r"(?:(?:number|no\.?|id|code)\s+)?#?\s*([a-z]*\d[a-z0-9-]*|[a-z]+-\d[a-z0-9-]*)\b", re.I,
)
STANDALONE_CODE = re.compile(r"\b[a-z]+-\d[a-z0-9-]*\b", re.I)
FARE = re.compile(r"\b(fares?|how much|cheapest|prices?|cost|lowest)\b", re.I)
CUTOFF = re.compile(r"\b(cancel|cancellation)\b", re.I)
DURATION = re.compile(r"\b(how long|duration|travel time|journey time)\b", re.I)
DEPARTURE = re.compile(r"\b(depart|departs|departing|departure|leave|leaves)\b", re.I)
ARRIVAL = re.compile(r"\b(arrive|arrives|arriving|arrival|get there)\b", re.I)
BICYCLE_SPACES = re.compile(r"\b(bicycles?|bikes?|cycles?)\b", re.I)
SEATS = re.compile(r"\b(seats?|seating|passenger spaces)\b", re.I)
TRIP_STATUS = re.compile(r"\b(status|cancell?ed|scheduled|running|on time|delayed|still take)\b", re.I)
PASSENGER_GROUP = re.compile(r"\b(adults?|children|child|infants?|seniors?|students?|youth)\b", re.I)


def route_for(conn, transit, start, end):
    locations = transit.locations.rows(conn, limit=201)
    if len(locations) > 200:
        raise UnresolvedInventory("The origin and destination could not be safely resolved")
    origin = location_matches(locations, start)
    destination = location_matches(locations, end)
    if len(origin) != 1 or len(destination) != 1:
        raise UnresolvedInventory("A specific origin and destination are required")
    candidates = transit.routes.rows(conn, where=("origin", origin[0]["route_key"]), limit=201)
    matches = [row for row in candidates if row["destination"] == destination[0]["route_key"]]
    if len(candidates) > 200 or len(matches) != 1:
        raise UnresolvedInventory("The route could not be resolved uniquely")
    return matches[0], origin[0]["name"], destination[0]["name"]


def fare_calculation(rows, message):
    total = re.search(r"\b(total|combined|altogether|together)\b", message, re.I)
    saving = re.search(r"\b(save|savings?|difference|cheaper|less)\b", message, re.I)
    # Include fare categories supplied by the operator, even if not in the usual vocabulary.
    labels = {row["passenger"].lower() for row in rows if row.get("passenger")}
    groups = {re.sub(r"s$", "", label) for label in labels}
    groups.update(re.sub(r"s$", "", hit[0].lower()) for hit in PASSENGER_GROUP.finditer(message))
    names = "|".join(re.escape(group) for group in sorted(groups, key=len, reverse=True))
    mentions = list(re.finditer(rf"\b({names})s?\b", message, re.I)) if names else []
    group_request = any(re.search(rf"\b{COUNT_WORD}\s*$", message[:m.start()], re.I) for m in mentions)
    if not total and not saving and not group_request:
        return None
    currency = one(list({row.get("currency") for row in rows}))
    if not currency or (saving and total):
        raise UnresolvedInventory("Unclear fare calculation")
    if saving:
        if len(rows) != 2:
            raise UnresolvedInventory("Need two comparable fares")
        values = sorted(row["amount"] for row in rows)
        return f"The difference per passenger is {money(values[1] - values[0], currency)}."

    # Each specified passenger group must resolve to exactly one fare.
    counts = {}
    for match in mentions:
        group = match[1].casefold()
        quantity = re.search(rf"\b({COUNT_WORD}|an?)\s*$", message[:match.start()], re.I)
        if not quantity or group in counts:
            raise UnresolvedInventory("Missing or repeated passenger count")
        counts[group] = 1 if quantity[1].lower() in ("a", "an") else count_value(quantity[1])
    counted = re.findall(rf"\b{COUNT_WORD}\s+(?=[a-z])", message, re.I)
    if len(counted) > len(counts) or re.search(
        rf"\b(?:plus|and|with)\s+(?:an?\s+|{COUNT_WORD}\s+)?(?:pets?|cars?|bikes?|dogs?|vehicles?)\b",
        message, re.I,
    ):
        raise UnresolvedInventory("Unconfirmed supplemental charge")
    if not counts or len(counts) != len(rows):
        raise UnresolvedInventory("Unclear group fare")
    amount = 0
    for group, count in counts.items():
        rate = one([row for row in rows if phrase_in(group, row.get("passenger"))])
        amount += count * rate["amount"]
    return f"The total fare for {sum(counts.values())} passengers is {money(amount, currency)}."


def fare_answer(conn, transit, route, origin, destination, message):
    if not transit.fares:
        raise UnresolvedInventory("Fare data was not identified")
    candidates = transit.fares.rows(conn, where=("route", route["fare_key"]), limit=101)
    if len(candidates) > 100:
        raise UnresolvedInventory("Too many fares to compare")
    rows = candidates
    message = re.sub(r"\bchildren\b", "child", message, flags=re.I)
    for field in ("passenger", "tier"):
        matches = {row[field] for row in candidates if row.get(field) and phrase_in(row[field], message)}
        if matches:
            rows = [row for row in rows if row.get(field) in matches]
        elif field == "passenger" and PASSENGER_GROUP.search(message):
            raise UnresolvedInventory("The requested passenger fare could not be identified")
    if not rows or any(row["amount"] is None or row["amount"] < 0 for row in rows):
        raise UnresolvedInventory("No confirmed fare")

    calculation = fare_calculation(rows, message)
    if calculation:
        return calculation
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


def cancellation_deadline(conn, policies, departure):
    if not isinstance(departure, datetime):
        raise UnresolvedInventory("Need a dated departure")
    rule = one([row["text"] for row in bounded(policies, conn)
                if phrase_in("cancellation", row["key"]) and row.get("text")])
    offsets = re.findall(r"\bat least\s+(\d+)\s+(hours?|minutes?|days?)\s+before\b", rule, re.I)
    count, unit = one(offsets)
    if (not re.search(r"\b(without a fee|free of charge|no charge|without penalty)\b", rule, re.I)
            or re.search(r"\b(except|unless|excluding|not|nonrefundable)\b", rule, re.I)):
        raise UnresolvedInventory("No unambiguous free cancellation policy")
    try:
        cutoff = departure - timedelta(**{unit.lower().rstrip("s") + "s": int(count)})
    except (ValueError, OverflowError) as exc:
        raise UnresolvedInventory("Invalid cancellation interval") from exc
    return f"Cancel by {date_label(cutoff)} at {time_label(cutoff)} to avoid a fee."


def trip_answer(conn, transit, reference, intent, policies=None):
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
    if intent == "cutoff":
        return cancellation_deadline(conn, policies, trip.get("departure"))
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


def answer_transit(conn, transit, message, prior_trip, policies=None):
    if not transit:
        return None
    comparison = re.search(r"\b(?:faster|slower|longer|shorter)\s+(?:is\s+)?(.+?)\s+than\s+(.+?)[?.!]*$", message, re.I)
    if comparison:
        times = []
        for segment in comparison.groups():
            pair = re.split(r"\s+to\s+", segment, flags=re.I)
            if len(pair) != 2:
                raise UnresolvedInventory("Need two directed routes")
            record, start, end = route_for(conn, transit, *pair)
            duration = record.get("duration")
            if not duration or duration < 0:
                raise UnresolvedInventory("Duration missing")
            times.append((duration, start, end))
        short, long = sorted(times)
        if short[0] == long[0]:
            return "Both routes take the same time.", None
        return (f"{short[1]} to {short[2]} is {long[0] - short[0]} {transit.duration_unit} faster "
                f"than {long[1]} to {long[2]}."), None
    hindi_route = re.search(r"^(.+?)\s+se\s+(.+?)\s+tak\b", message, re.I)
    if hindi_route and re.search(r"\b(time|samay|waqt)\b", message, re.I):
        message = f"journey time from {hindi_route[1]} to {hindi_route[2]}"
    route = ROUTE_REQUEST.search(message)
    if route and (FARE.search(message) or DURATION.search(message)):
        record, origin, destination = route_for(conn, transit, *route.groups())
        if FARE.search(message):
            return fare_answer(conn, transit, record, origin, destination, message), None
        duration = record.get("duration")
        if duration is None or duration <= 0:
            raise UnresolvedInventory("The route duration is unrecorded")
        unit = transit.duration_unit.rstrip("s") if duration == 1 else transit.duration_unit
        return f"The trip from {origin} to {destination} takes {duration} {unit}.", None

    intent = next((role for pattern, role in (
        (CUTOFF, "cutoff"),
        (BICYCLE_SPACES, "bicycles"), (SEATS, "seats"), (ARRIVAL, "arrival"),
        (DEPARTURE, "departure"), (TRIP_STATUS, "status"),
    ) if pattern.search(message)), None)
    references = {match[1] for match in TRIP_REF.finditer(message)}
    if intent:
        references.update(STANDALONE_CODE.findall(message))
    if len(references) > 1:
        raise UnresolvedInventory("A single service reference is required")
    reference = next(iter(references), prior_trip if intent and intent != "cutoff" else None)
    if reference:
        return trip_answer(conn, transit, reference, intent, policies), reference
    return None
