from dataclasses import dataclass

from .database import identifier_words
from .retail_schema import NUMBER_TYPES, TEMPORAL_TYPES, TEXT_TYPES, Relation, unique_column


ORIGIN = {"origin", "from", "departure", "depart", "start", "embark", "boarding"}
DESTINATION = {"destination", "to", "arrival", "arrive", "end", "alight"}
REMAINING = {"left", "remaining", "available", "free", "open", "vacant"}
BICYCLES = {"bike", "bikes", "bicycle", "bicycles", "cycle", "cycles"}
DURATION_UNITS = {
    "minutes": {"minute", "minutes", "min", "mins"},
    "hours": {"hour", "hours", "hr", "hrs"},
    "seconds": {"second", "seconds", "sec", "secs"},
}


@dataclass
class TransitSchema:
    locations: Relation
    routes: Relation
    duration_unit: str | None
    trips: Relation | None
    fares: Relation | None


def duration_unit(column):
    words = set(identifier_words(column))
    if not words & {"duration", "crossing", "journey", "travel", "transit", "trip", "ride", "flight"}:
        return None
    if words & {"delay", "wait", "minimum", "maximum"}:
        return None
    matched = [unit for unit, aliases in DURATION_UNITS.items() if words & aliases]
    return matched[0] if len(matched) == 1 else None


def trip_fields(schema, table):
    return {
        "id": schema.primary_keys.get(table),
        "departure": unique_column(schema, table, TEMPORAL_TYPES, lambda _, w: bool(w & ORIGIN)),
        "arrival": unique_column(schema, table, TEMPORAL_TYPES, lambda _, w: bool(w & DESTINATION)),
        "status": unique_column(schema, table, TEXT_TYPES, lambda _, w: bool(w & {"status", "state"})),
        "seats": unique_column(schema, table, NUMBER_TYPES, lambda _, w: bool(w & REMAINING)
                               and bool(w & {"seat", "seats"}) and not (w & BICYCLES)),
        "bicycles": unique_column(schema, table, NUMBER_TYPES, lambda _, w: bool(w & REMAINING)
                                  and bool(w & BICYCLES)),
    }


def fare_fields(schema, table):
    return {
        "amount": unique_column(schema, table, NUMBER_TYPES, lambda _, w: bool(
            w & {"fare", "price", "cost", "amount"}
        ) and not (w & {"tax", "discount", "fee", "cents", "minor", "total"})),
        "passenger": unique_column(schema, table, TEXT_TYPES, lambda _, w: bool(
            w & {"passenger", "rider", "traveler", "traveller"}
        ) and bool(w & {"type", "group", "class", "category", "segment"})),
        "tier": unique_column(schema, table, TEXT_TYPES, lambda _, w: bool(w & {"ticket", "fare", "rate"})
                              and bool(w & {"class", "type", "tier", "level"})),
        "currency": unique_column(schema, table, TEXT_TYPES, lambda _, w: "currency" in w),
    }


def discover_transit(schema, locations):
    if not locations:
        return None
    route_candidates = []
    for table, links in schema.foreign_keys.items():
        if table == locations.table or table not in schema.primary_keys:
            continue
        endpoints = [link for link in links if link.target == locations.table]
        origins = [link for link in endpoints if set(identifier_words(link.column)) & ORIGIN]
        destinations = [link for link in endpoints if set(identifier_words(link.column)) & DESTINATION]
        if len(origins) == len(destinations) == 1 and origins[0] != destinations[0]:
            if origins[0].target_column == destinations[0].target_column:
                route_candidates.append((table, origins[0], destinations[0]))
    if len(route_candidates) != 1:
        return None
    route_table, origin, destination = route_candidates[0]
    location_fields = {**locations.fields, "route_key": origin.target_column}
    route_fields = {"origin": origin.column, "destination": destination.column}
    duration = unique_column(schema, route_table, NUMBER_TYPES, lambda col, _: duration_unit(col) is not None)
    if duration:
        route_fields["duration"] = duration

    trip_candidates, fare_candidates = [], []
    for table, links in schema.foreign_keys.items():
        route_links = [link for link in links if link.target == route_table]
        if len(route_links) != 1:
            continue
        trip = trip_fields(schema, table)
        fare = fare_fields(schema, table)
        fare_terms = set(identifier_words(table.name)) & {"fare", "fares", "tariff", "tariffs", "ticket", "tickets", "pricing"}
        if trip["id"] and (trip["departure"] or trip["arrival"]):
            trip_candidates.append((table, trip))
        elif fare["amount"] and (fare["tier"] or fare["passenger"] or fare_terms):
            fare["route"] = route_links[0].column
            fare_candidates.append((table, fare, route_links[0].target_column))
    trips = None
    fares = None
    if len(trip_candidates) == 1:
        table, fields = trip_candidates[0]
        trips = Relation(table, {role: name for role, name in fields.items() if name})
    if len(fare_candidates) == 1:
        table, fields, target_column = fare_candidates[0]
        fares = Relation(table, {role: name for role, name in fields.items() if name})
        route_fields["fare_key"] = target_column
    return TransitSchema(
        Relation(locations.table, location_fields),
        Relation(route_table, route_fields),
        duration_unit(duration) if duration else None,
        trips,
        fares,
    )
