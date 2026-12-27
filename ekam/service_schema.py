"""Discover public service records from typed fields and unambiguous links."""

from dataclasses import dataclass

from .database import identifier_words
from .retail_schema import NUMBER_TYPES, TEXT_TYPES, Relation, unique_column


DATES = {"date", "timestamp with time zone", "timestamp without time zone"}
TIMES = {"time with time zone", "time without time zone"}
LABEL = {"name", "label", "title"}


@dataclass
class ServiceSchema:
    sites: Relation | None
    materials: Relation | None
    charges: Relation | None
    areas: Relation | None
    schedules: Relation | None
    requests: Relation | None


def unique(options):
    return options[0] if len(options) == 1 else None


def column(schema, table, types, keywords, *, exclude=()):
    return unique_column(schema, table, types, lambda _, w: bool(w & keywords) and not w.intersection(exclude))


def project(table, **fields):
    return Relation(table, {role: name for role, name in fields.items() if name})


def reference(schema, table, target):
    if target:
        return unique([fk for fk in schema.foreign_keys.get(table, ()) if fk.target == target.table])


def discover_materials(schema, sites):
    candidates = []
    for table in schema.types:
        name = column(schema, table, TEXT_TYPES, LABEL)
        accepted = column(schema, table, {"boolean"}, {"curbside", "kerbside", "roadside"},
                          exclude={"not", "no", "excluded", "prohibited", "blocked", "rejected", "banned", "denied"})
        instructions = column(schema, table, TEXT_TYPES, {"instructions", "guidance", "preparation", "directions"})
        stream = column(schema, table, TEXT_TYPES, {"bin", "stream", "container", "fraction"})
        if name and accepted and (instructions or stream) and name not in (instructions, stream):
            candidates.append(project(table, name=name, accepted=accepted, instructions=instructions, stream=stream))
    materials = unique(candidates)
    if materials:
        link = reference(schema, materials.table, sites)
        if link:
            materials.fields["site"] = link.column
            sites.fields["destination"] = link.target_column
    return materials


def discover_charges(schema, materials, sites):
    if not materials or not sites or sites.table == materials.table:
        return None
    candidates = []
    for table in schema.foreign_keys:
        item = reference(schema, table, materials)
        site = reference(schema, table, sites)
        if not item or not site:
            continue
        amount = column(schema, table, NUMBER_TYPES, {"price", "charge", "cost", "amount", "rate", "fee"},
                        exclude={"tax", "discount", "minor", "cents", "maximum", "minimum"})
        currency = column(schema, table, TEXT_TYPES, {"currency", "ccy"})
        unit = column(schema, table, TEXT_TYPES, {"unit", "basis", "denomination"})
        if amount and currency and unit and currency != unit:
            rates = project(table, material=item.column, site=site.column, amount=amount, currency=currency, unit=unit)
            candidates.append((rates, item.target_column, site.target_column))
    match = unique(candidates)
    if match:
        rates, materials.fields["rate_key"], sites.fields["rate_key"] = match
        return rates


def discover_schedules(schema):
    candidates = []
    for table, links in schema.foreign_keys.items():
        service = column(schema, table, TEXT_TYPES, {"stream", "category", "service", "fraction", "type"})
        day = column(schema, table, TEXT_TYPES, {"weekday", "day"})
        upcoming = column(schema, table, DATES, {"next", "upcoming"})
        if not service or not (day or upcoming):
            continue
        start = column(schema, table, TIMES, {"first", "start", "starts", "begin", "begins", "from"})
        weeks = unique_column(schema, table, NUMBER_TYPES, lambda _, w:
                              bool(w & {"week", "weeks"}) and
                              bool(w & {"repeat", "every", "interval", "frequency", "cycle"}))
        for link in links:
            area = link.target
            label = column(schema, area, TEXT_TYPES, LABEL)
            tokens = set(identifier_words(area.name) + identifier_words(link.column))
            if label and tokens & {"zone", "zones", "district", "districts", "ward", "wards",
                                    "area", "areas", "sector", "sectors"}:
                areas = project(area, key=link.target_column, name=label)
                schedules = project(table, area=link.column, service=service, day=day,
                                    upcoming=upcoming, start=start, weeks=weeks)
                candidates.append((areas, schedules))
    return unique(candidates) or (None, None)


def discover_requests(schema):
    candidates = []
    for table, key in schema.primary_keys.items():
        tokens = set(identifier_words(table.name))
        if not tokens & {"requests", "request", "cases", "case", "tickets", "ticket", "incidents", "jobs"}:
            continue
        status = column(schema, table, TEXT_TYPES, {"state", "status", "stage"}, exclude={"address", "province"})
        revisit = column(schema, table, DATES, {"revisit", "return", "followup", "visit", "appointment"},
                         exclude={"previous", "last", "actual", "completed"})
        if status and key != status and schema.types[table].get(key) in TEXT_TYPES | {"integer", "bigint"}:
            candidates.append(project(table, key=key, status=status, revisit=revisit))
    return unique(candidates)


def discover_services(schema, locations):
    sites = project(locations.table, name=locations.fields["name"], city=locations.fields["city"]) if locations else None
    materials = discover_materials(schema, sites)
    charges = discover_charges(schema, materials, sites)
    areas, schedules = discover_schedules(schema)
    return ServiceSchema(sites, materials, charges, areas, schedules, discover_requests(schema))
