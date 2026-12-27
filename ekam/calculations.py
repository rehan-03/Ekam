"""Bounded date series and decimal arithmetic over discovered, unit-bearing fields."""

import calendar
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, DecimalException, ROUND_HALF_UP, localcontext
import re

from .calculation_schema import UNITS
from .database import Table
from .display import date_label
from .inventory import UnresolvedInventory, words
from .relations import bounded, one
from .retail_schema import Relation


@dataclass(frozen=True)
class CalculationContext:
    table: Table
    key: object
    interval: tuple[date, date] | None = None


REFERENCE = re.compile(r"\b(?!m3\b)[a-z]+-?\d[\da-z]*(?:-[a-z0-9]+)*\b|#\d+\b", re.I)
BILL = re.compile(r"\b(invoice|bill|statement|balance|outstanding|owe|unpaid)\b", re.I)
FOLLOW = re.compile(r"\b(it|its|that|this|same|there)\b", re.I)
MONTHS = {name.lower(): number for names in (calendar.month_name, calendar.month_abbr)
          for number, name in enumerate(names) if number}
MONTH = "(?:" + "|".join(MONTHS) + ")"
DATE = re.compile(rf"\b(?:\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}\s+{MONTH}\s+\d{{4}})\b")
SHORT_RANGE = re.compile(r"\b(\d{1,2})\s*(?:through|to|until|and|[-–])\s*$")
MAX_DAYS = 366


def date_range(message):
    text = REFERENCE.sub(" ", message).casefold()
    hits = list(DATE.finditer(text))
    if not hits:
        if re.search(rf"\b({MONTH}|today|tomorrow|yesterday|last week|next week|\d{{4}})\b", text):
            raise UnresolvedInventory("An explicit calendar date is required")
        return None
    dates = []
    try:
        for hit in hits:
            if "-" in hit[0]:
                dates.append(date.fromisoformat(hit[0]))
            else:
                day, month, year = hit[0].split()
                dates.append(date(int(year), MONTHS[month], int(day)))
        short = SHORT_RANGE.search(text[:hits[0].start()])
        if short:
            dates.insert(0, dates[0].replace(day=int(short[1])))
    except ValueError as exc:
        raise UnresolvedInventory("Invalid calendar date") from exc
    if len(hits) == 1 and not short and re.search(r"\b(from|between|through|before|after|since|until)\b", text):
        raise UnresolvedInventory("Missing a date boundary")
    if len(hits) == 2:
        separator = text[hits[0].end():hits[1].start()].strip()
        if separator not in {"through", "to", "until", "-", "–"} and not (
            separator == "and" and "between" in text[:hits[0].start()]
        ):
            raise UnresolvedInventory("Unclear date range")
    if len(dates) > 2 or not 0 <= (dates[-1] - dates[0]).days < MAX_DAYS:
        raise UnresolvedInventory("Unclear or oversized date range")
    return dates[0], dates[-1]


def number(value):
    if value is None:
        raise UnresolvedInventory("Missing numeric value")
    result = Decimal(str(value))
    if not result.is_finite() or result < 0 or result.adjusted() > 15 or result.as_tuple().exponent < -12:
        raise UnresolvedInventory("Unsupported quantity")
    return result


def display(value):
    return format(value.normalize(), "f") if value else "0"


def amount(value):
    return f"{value:.2f}" if value == value.quantize(Decimal("0.01")) else display(value)


def difference(total, part):
    if part > total:
        raise UnresolvedInventory("Component exceeds total")
    return total - part


def aggregate(values, message):
    functions = {"average": lambda v: sum(v) / len(v), "minimum": min, "maximum": max}
    ops = [op for op, pattern in (
        ("average", r"\b(average|mean)\b"), ("minimum", r"\b(minimum|lowest|min)\b"),
        ("maximum", r"\b(maximum|highest|max)\b"), ("total", r"\b(sum|total|altogether)\b"),
    ) if re.search(pattern, message, re.I)]
    if len(ops) > 1 or not values:
        raise UnresolvedInventory("Unclear aggregation")
    operation = ops[0] if ops else "total"
    return functions.get(operation, sum)(values), operation


def concepts(text):
    # Normalize common inflections before matching against discovered measure names.
    result = set()
    for token in words(text):
        if token in UNITS:
            continue
        if token in {"banayi", "banai", "banaya", "banaye", "utpadan"}:
            result.update(("gener", "produc"))
            continue
        if len(token) > 4:
            token = re.sub(r"(?:ations?|ated|ates?|ing|ed|s)$", "", token)
            token = re.sub(r"([b-df-hj-np-tv-z])\1$", r"\1", token)
        result.add(token)
    return result


def select_measure(measures, text):
    requested = concepts(text)
    units = {UNITS[w] for w in words(text) if w in UNITS}
    scored = []
    for metric in measures:
        if units and metric.unit not in units:
            continue
        labels = concepts(metric.label)
        overlap = len(labels & requested)
        if overlap:
            scored.append(((labels <= requested, overlap), metric))
    if not scored:
        # Correct a single accidental repeated letter only against a unique known label.
        corrected = {word[:i] + word[i+1:] for word in requested if len(word) >= 6
                     for i in range(1, len(word)) if word[i] == word[i-1]}
        close = [metric for metric in measures if concepts(metric.label) & corrected
                 and (not units or metric.unit in units)]
        return one(close) if close else None
    best = max(score for score, _ in scored)
    return one([metric for score, metric in scored if score == best])


def daily_values(conn, subject, entity, interval, measures):
    if not interval or not subject.daily or entity.get("owner") is None:
        raise UnresolvedInventory("Need a dated series and a linked record")
    start, end = interval
    count = (end - start).days + 1
    if not 1 <= count <= MAX_DAYS or len({m.unit for m in measures}) != 1:
        raise UnresolvedInventory("Unsupported period or incompatible units")
    fields = {f"v{i}": measure.column for i, measure in enumerate(measures)}
    series = Relation(subject.daily.table, {**subject.daily.fields, **fields})
    rows = series.rows(conn, where=("owner", entity["owner"]), between=("day", start, end), limit=count + 1)
    if len(rows) != count or len({r["day"] for r in rows}) != count:
        raise UnresolvedInventory("Incomplete or duplicate daily readings")
    values = []
    for row in rows:
        value = number(row["v0"])
        if len(measures) == 2:
            value = difference(value, number(row["v1"]))
        values.append(value)
    return values


def lookup(conn, candidates, key):
    if len(candidates) > 4:
        raise UnresolvedInventory("Too many possible sources")
    matches = []
    for candidate, relation in candidates:
        if relation.kind in {"integer", "bigint", "smallint"} and not str(key).isdigit():
            continue
        rows = relation.rows(conn, where=("key", key), limit=2)
        if not rows and isinstance(key, str) and key != key.upper():
            rows = relation.rows(conn, where=("key", key.upper()), limit=2)
        matches.extend((candidate, row) for row in rows)
    return one(matches)


def bill_answer(conn, bills, key, message):
    bill, row = lookup(conn, [(bill, bill) for bill in bills], key)
    ref = row["key"]
    if re.search(r"\b(percent|percentage)\b|%", message, re.I):
        total, paid = number(row["total"]), number(row["paid"])
        if not total or not re.search(r"\b(paid|outstanding|unpaid|remaining)\b", message, re.I):
            raise UnresolvedInventory("Unknown percentage basis")
        unpaid = bool(re.search(r"\b(unpaid|outstanding|remaining)\b", message, re.I))
        numerator = difference(total, paid) if unpaid else paid
        percent = (100 * numerator / total).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        answer = f"{percent}% of {ref} is {'outstanding' if unpaid else 'paid'}."
    elif re.search(r"\b(outstanding|owe|left|remaining|balance|unpaid)\b", message, re.I):
        balance = difference(number(row["total"]), number(row["paid"]))
        if not row["currency"]:
            raise UnresolvedInventory("Missing billing currency")
        answer = f"The outstanding balance on {ref} is {row['currency']} {amount(balance)}."
    elif re.search(r"\b(due|deadline|payable)\b", message, re.I) and row["due"]:
        answer = f"{ref} is due on {date_label(row['due'])}."
    else:
        raise UnresolvedInventory("Unsupported billing request")
    return answer, CalculationContext(bill.table, ref)


def rate_answer(conn, subject, entity, rate, interval, message, policies):
    if not rate or entity.get("plan") is None:
        raise UnresolvedInventory("No applicable rate")
    plan = Relation(subject.plan.table, {**subject.plan.fields, "price": rate.column})
    row = one(plan.rows(conn, where=("key", entity["plan"]), limit=2))
    currency, price = row["currency"], number(row["price"])
    if not currency or not row["name"]:
        raise UnresolvedInventory("Unconfirmed plan")
    if not re.search(r"\b(credit|earn|earned|charge|cost|payment)\b", message, re.I):
        return f"The {row['name']} {rate.label} rate is {currency} {display(price)} per {rate.unit}."
    metric = one([m for m in subject.observations if m.unit == rate.unit
                  and concepts(m.label) == concepts(rate.label)])
    # Never evaluate policy text as an expression. Require evidence of a linear rate.
    rules = [p for p in bounded(policies, conn) if p.get("text")
             and concepts(rate.label) <= concepts(p["key"]) and concepts(p["key"]) <= concepts(message)]
    policy = one(rules)
    rule = policy["text"]
    factors = re.split(r"\b(?:multiplied by|times)\b|×", rule, flags=re.I)
    if (len(factors) != 2 or rate.unit.casefold() not in words(factors[0])
            or not concepts(rate.label) <= concepts(factors[0])
            or not set(words(factors[1])) & {"rate", "price", "fee", "cost"}
            or re.search(r"\b(capped|tiered|unless|except|excluding|minimum|maximum|plus|minus|not|tax)\b", rule, re.I)):
        raise UnresolvedInventory("No supported pricing formula")
    values = daily_values(conn, subject, entity, interval, [metric])
    amounts = [value * price for value in values]
    if re.search(r"\bnearest (penny|cent)\b", rule, re.I):
        amounts = [v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) for v in amounts]
    if len(amounts) > 1 and "daily" not in words(rule):
        raise UnresolvedInventory("Unclear pricing interval")
    answer = f"The {policy['key']} for {entity['key']} is {currency} {amount(sum(amounts))}."
    if len(values) == 1:
        answer += f" This uses {display(values[0])} {metric.unit} at {currency} {display(price)} per {rate.unit}."
    return answer


def compare_readings(conn, candidates, refs, interval, message):
    if not re.search(r"\b(more|less|fewer|difference|compare)\b", message, re.I):
        raise UnresolvedInventory("Unclear comparison")
    records = [lookup(conn, candidates, key) for key in refs]
    subject, metric, rate = records[0][0]
    if rate or metric not in subject.observations or records[1][0] != records[0][0]:
        raise UnresolvedInventory("Cannot compare unrelated quantities")
    results = []
    for _, row in records:
        values = daily_values(conn, subject, row, interval, [metric])
        value, operation = aggregate(values, message)
        results.append((value, str(row["key"])))
    (low, first), (high, second) = sorted(results)
    label = f"{operation} {metric.label}"
    if low == high:
        return f"Both records have the same {label} of {display(low)} {metric.unit}.", None
    return f"For {label}, {second} had {display(high - low)} {metric.unit} more than {first}.", None


def calculate(conn, calculations, policies, message, prior):
    refs = list(dict.fromkeys(code.lstrip("#") for code in REFERENCE.findall(message)))
    if not refs and not (prior and FOLLOW.search(message)):
        return None
    if re.search(r"\b(forecast|predict|projected|estimated|estimate|will|median|percentile|variance)\b", message, re.I):
        return None
    if calculations.bills and (BILL.search(message) or (
        not refs and any(prior.table == bill.table for bill in calculations.bills)
    )):
        return bill_answer(conn, calculations.bills, one(refs) if refs else prior.key, message)

    parts = re.split(r"\b(?:not|minus|less|excluding)\b", REFERENCE.sub(" ", message), flags=re.I)
    pricing = re.search(r"\b(plan|tariff|rate|credit|earn|earned|charge|cost|payment)\b", message, re.I)
    candidates = []
    for subject in calculations.subjects:
        if not refs and prior.table != subject.entity.table:
            continue
        rate = select_measure(subject.rates, message) if pricing else None
        metric = select_measure(subject.attributes + subject.observations, parts[0]) if not pricing else None
        if not metric and not rate:
            continue
        fields = dict(subject.entity.fields)
        if metric in subject.attributes:
            fields["value"] = metric.column
        candidates.append(((subject, metric, rate), Relation(subject.entity.table, fields, kind=subject.entity.kind)))
    if not candidates:
        return None
    interval = date_range(message)
    if len(refs) == 2 and len(parts) == 1:
        return compare_readings(conn, candidates, refs, interval, message)
    key = one(refs) if refs else prior.key
    (subject, metric, rate), entity = lookup(conn, candidates, key)
    if not refs and not interval:
        interval = prior.interval
    context = CalculationContext(subject.entity.table, entity["key"], interval)
    if rate:
        return rate_answer(conn, subject, entity, rate, interval, message, policies), context
    if metric in subject.attributes:
        if len(parts) != 1:
            raise UnresolvedInventory("Unsupported attribute calculation")
        value = number(entity["value"])
        return f"{entity['key']} has {display(value)} {metric.unit} of {metric.label}.", context
    metrics = [metric]
    label = metric.label
    if len(parts) > 1:
        other = select_measure(subject.observations, parts[1])
        if len(parts) != 2 or not other or other == metric:
            raise UnresolvedInventory("Unclear subtraction")
        metrics.append(other)
        label += " minus " + other.label
    values = daily_values(conn, subject, entity, interval, metrics)
    value, operation = aggregate(values, message)
    start, end = interval
    period = date_label(start) if start == end else f"{date_label(start)} through {date_label(end)}"
    return f"The {operation} for {entity['key']} ({label}, {period}) is {display(value)} {metric.unit}.", context


def answer_calculation(conn, calculations, policies, message, prior):
    if not calculations.subjects and not calculations.bills:
        return None
    try:
        with localcontext() as ctx:
            ctx.prec = 64
            return calculate(conn, calculations, policies, message, prior)
    except DecimalException as exc:
        raise UnresolvedInventory("Invalid arithmetic") from exc
