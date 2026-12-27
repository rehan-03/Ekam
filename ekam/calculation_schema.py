"""Discover measurable entities, dated observations, unit rates and bills."""

from dataclasses import dataclass

from .database import identifier_words
from .relations import DATES, LABEL, project, role, unique
from .retail_schema import NUMBER_TYPES, TEXT_TYPES, Relation


UNITS = {
    unit.casefold(): unit for unit in (
        "W", "kW", "MW", "Wh", "kWh", "MWh", "kg", "mg", "tonnes", "litres", "liters",
        "m3", "km", "miles", "hours", "minutes", "units", "GB", "MB", "pieces", "parcels",
    )
}
CURRENCY = {"currency", "ccy"}
RATE = {"rate", "price", "fee", "cost", "tariff"}
KEY_TYPES = TEXT_TYPES | {"integer", "bigint", "smallint"}


@dataclass(frozen=True)
class Measure:
    column: str
    label: str
    unit: str


@dataclass
class Subject:
    entity: Relation
    attributes: list[Measure]
    daily: Relation | None
    observations: list[Measure]
    plan: Relation | None
    rates: list[Measure]


@dataclass
class Calculations:
    subjects: list[Subject]
    bills: list[Relation]


def measures(schema, table, *, rates=False):
    result = []
    refs = {link.column for link in schema.foreign_keys.get(table, ())}
    for column, kind in schema.types[table].items():
        if kind not in NUMBER_TYPES or column in refs or column == schema.primary_keys.get(table):
            continue
        parts = identifier_words(column)
        units = [word for word in parts if word in UNITS]
        if len(units) != 1 or set(parts) & {"id", "key", "ref", "internal", "private", "secret", "cents", "minor"}:
            continue
        if bool(set(parts) & (RATE | {"per"})) != rates:
            continue
        label = " ".join(word for word in parts if word != units[0] and word not in RATE | {"per"})
        if label:
            result.append(Measure(column, label, UNITS[units[0]]))
    return result


def discover_calculations(schema):
    # Only unambiguous, declared single-column links can supply a series or a rate.
    series = {}
    plans = {}
    for table, links in schema.foreign_keys.items():
        day = role(schema, table, {"date"}, {"day", "date", "on"}, avoid={"created", "updated"})
        metrics = measures(schema, table) if day else []
        for link in links:
            if sum(fk.target == link.target for fk in links) != 1:
                continue
            if metrics:
                daily = project(table, owner=link.column, day=day)
                series.setdefault(link.target, []).append((daily, link.target_column, metrics))
            target = link.target
            currency = role(schema, target, TEXT_TYPES, CURRENCY)
            name = role(schema, target, TEXT_TYPES, LABEL)
            rates = measures(schema, target, rates=True)
            if currency and name and rates:
                plan = project(target, key=link.target_column, currency=currency, name=name)
                plans.setdefault(table, []).append((plan, link.column, rates))

    subjects, bills = [], []
    for table, key in schema.primary_keys.items():
        if schema.types[table].get(key) not in KEY_TYPES:
            continue
        attrs = measures(schema, table)
        daily, owner, metrics = unique(series.get(table, [])) or (None, None, [])
        plan, plan_ref, rates = unique(plans.get(table, [])) or (None, None, [])
        if attrs or daily:
            entity = project(table, key=key, owner=owner, plan=plan_ref)
            entity.kind = schema.types[table][key]
            subjects.append(Subject(entity, attrs, daily, metrics, plan, rates))

        currency = role(schema, table, TEXT_TYPES, CURRENCY)
        due = role(schema, table, DATES, {"due", "deadline", "payable"})
        total = role(schema, table, NUMBER_TYPES, {"billed", "invoiced", "total", "gross", "charged"},
                     avoid={"tax", "paid", "discount", "cents", "net", "balance", "outstanding"})
        paid = role(schema, table, NUMBER_TYPES, {"paid", "settled", "received"}, avoid={"cents", "tax"})
        if currency and due and total and paid and len({key, total, paid}) == 3:
            bill = project(table, key=key, currency=currency, due=due, total=total, paid=paid)
            bill.kind = schema.types[table][key]
            bills.append(bill)
    return Calculations(subjects, bills)
