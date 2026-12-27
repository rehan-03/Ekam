"""Typed role discovery for descriptive records, balances and linked locations."""

from dataclasses import dataclass

from .relations import DATES, LABEL, project, reference, role, unique
from .retail_schema import TEXT_TYPES, Relation


COUNT = {"smallint", "integer", "bigint"}
FLAG = {"boolean"}


@dataclass
class Records:
    items: Relation | None
    sites: Relation | None
    quantities: Relation | None
    terms: Relation | None
    events: Relation | None


def discover_descriptions(schema):
    matches = []
    for table, key in schema.primary_keys.items():
        name = role(schema, table, TEXT_TYPES, LABEL, avoid={"author", "artist", "writer", "creator"})
        creator = role(schema, table, TEXT_TYPES, {"author", "writer", "creator", "artist", "written", "composer"},
                       avoid={"id", "ref", "email", "phone", "address", "bio"})
        medium = role(schema, table, TEXT_TYPES, {"medium", "format", "media"})
        restricted = role(schema, table, FLAG, {"reference", "onsite", "premises", "display"}, {"only"})
        allowed = role(schema, table, FLAG, {"lendable", "loanable", "borrowable", "circulating"},
                       avoid={"no", "not", "non"})
        if name and creator and name != creator and (medium or restricted or allowed):
            matches.append(project(table, key=key, name=name, creator=creator, medium=medium,
                                   restricted=restricted, allowed=allowed))
    return unique(matches)


def discover_quantities(schema, items, sites):
    if not items or not sites or items.table == sites.table:
        return None
    candidates = []
    for table in schema.foreign_keys:
        item, site = reference(schema, table, items), reference(schema, table, sites)
        if not item or not site:
            continue
        available = role(schema, table, COUNT, {"available", "remaining", "free", "ready", "hand", "shelf"},
                         {"available", "remaining", "free", "ready", "units", "copies", "quantity", "qty", "on"},
                         avoid={"total", "owned", "id", "number", "position", "capacity", "unavailable"})
        total = role(schema, table, COUNT, {"total", "owned", "capacity"}, avoid={"id"})
        locator = role(schema, table, TEXT_TYPES, {"shelf", "rack", "locator", "call", "aisle", "bin"})
        if available and available not in {item.column, site.column}:
            relation = project(table, item=item.column, site=site.column, available=available,
                               total=total, locator=locator)
            candidates.append((relation, item.target_column, site.target_column))
    match = unique(candidates)
    if match:
        relation, items.fields["quantity_key"], sites.fields["quantity_key"] = match
        return relation


def discover_terms(schema):
    matches = []
    for table, key in schema.primary_keys.items():
        due = role(schema, table, DATES, {"due", "deadline", "expiry", "expires"},
                   avoid={"original", "initial", "previous"})
        renew = {"renewal", "renewals", "extension", "extensions", "renew"}
        used = role(schema, table, COUNT, renew, {"used", "made", "consumed", "taken", "count"})
        maximum = role(schema, table, COUNT, renew, {"limit", "maximum", "max", "allowed", "cap"})
        hold = role(schema, table, FLAG, {"hold", "holds", "reservation", "waitlist"},
                    avoid={"not", "no", "expired", "released", "cancelled"})
        if due and used and maximum and used != maximum:
            matches.append(project(table, key=key, due=due, used=used, maximum=maximum, hold=hold))
    return unique(matches)


def discover_events(schema, sites):
    matches = []
    for table, key in schema.primary_keys.items():
        label = role(schema, table, TEXT_TYPES, LABEL, avoid={"contact", "customer", "attendee", "guest"})
        start = role(schema, table, DATES, {"starts", "begins", "start", "scheduled", "begin"},
                     avoid={"registration", "booking", "sales"})
        capacity = role(schema, table, COUNT, {"capacity", "maximum", "limit", "slots"},
                        avoid={"free", "available", "remaining"})
        occupied = role(schema, table, COUNT,
                        {"registered", "registrations", "enrolled", "booked", "reserved", "taken", "signups"},
                        avoid={"cancelled", "limit", "maximum", "capacity"})
        if label and start and capacity and occupied and capacity != occupied:
            link = reference(schema, table, sites)
            event = project(table, key=key, name=label, start=start, maximum=capacity, used=occupied,
                            site=link.column if link else None)
            matches.append((event, link))
    match = unique(matches)
    if match:
        event, link = match
        if link:
            sites.fields["event_key"] = link.target_column
        return event


def discover_records(schema, locations):
    sites = project(locations.table, name=locations.fields["name"], city=locations.fields["city"]) if locations else None
    items = discover_descriptions(schema)
    quantities = discover_quantities(schema, items, sites)
    return Records(items, sites, quantities, discover_terms(schema), discover_events(schema, sites))
