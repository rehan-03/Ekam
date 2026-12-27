"""Resolve service questions against the connected source, including follow-ups."""

import re
from datetime import datetime
from math import isfinite

from .catalog import money, phrase_in, terms
from .display import date_label, time_label
from .inventory import UnresolvedInventory, location_matches


REFERENCE = re.compile(
    r"\b(?:request|ticket|case|incident|job)\s+(?:(?:number|no\.?|id|code|ref)\s*)?#?\s*"
    r"([a-z]*-?\d[a-z0-9-]*)\b", re.I,
)
VISIT = re.compile(r"\b(revisit|visit|return|coming back|come back|follow[- ]?up|appointment)\b", re.I)
STATUS = re.compile(r"\b(status|state|progress|update|resolved|closed|scheduled)\b", re.I)
COLLECT = re.compile(r"\b(collect(?:ed|ion|s|ions)?|pick[ -]?ups?|picked up)\b", re.I)
FREQUENCY = re.compile(r"\b(how often|frequency|interval|how frequently|how many weeks)\b", re.I)
TIMING = re.compile(r"\b(when|day|date|time|start|starts|next|schedule|weekday)\b", re.I)
PRICE = re.compile(r"\b(costs?|how much|charges?|prices?|fees?|rates?|cheapest|least|lowest)\b", re.I)
LOWEST = re.compile(r"\b(cheapest|least|lowest|minimum|most affordable)\b", re.I)
DROPOFF = re.compile(r"\b(drop[ -]?off|take|bring|leave)\b", re.I)
CURBSIDE = re.compile(r"\b(curbside|kerbside|roadside)\b", re.I)
DISPOSAL = re.compile(r"\b(bins?|containers?|dispose|disposal|sort|recycle|discard|throw away|prepare)\b", re.I)


def one(rows):
    if len(rows) != 1:
        raise UnresolvedInventory("Expected one matching record")
    return rows[0]


def bounded(relation, conn, where=None):
    if not relation:
        raise UnresolvedInventory("Missing service data")
    rows = relation.rows(conn, where=where, limit=501)
    if len(rows) > 500:
        raise UnresolvedInventory("Incomplete result set")
    return rows


def request_answer(conn, requests, conversation, message):
    refs = {match[1] for match in REFERENCE.finditer(message)}
    visit = VISIT.search(message)
    status = STATUS.search(message)
    if visit or status:
        refs.update(re.findall(r"\b[a-z]+-\d[a-z0-9-]*\b", message, re.I))
    if not refs and conversation.request_ref and (visit or status):
        refs.add(conversation.request_ref)
    conversation.request_ref = None
    if not refs:
        return None
    if not (visit or status) or re.search(
        r"\b(cancel|change|reschedule|reopen|contact|reporter|address|email|phone)\b", message, re.I
    ):
        raise UnresolvedInventory("Only status and visit dates can be shared")
    ref = one(list(refs))
    rows = requests.rows(conn, where=("key", ref), limit=2)
    if not rows and ref != ref.upper():
        rows = requests.rows(conn, where=("key", ref.upper()), limit=2)
    row = one(rows)
    label = f"Request {row['key']}"
    if visit:
        value = row.get("revisit")
        if not value:
            raise UnresolvedInventory("No confirmed visit")
        answer = f"{label} has a visit scheduled for {date_label(value)}"
        if isinstance(value, datetime):
            answer += f" at {time_label(value)}"
    elif row.get("status"):
        state = str(row["status"])
        answer = f"{label} is {state if state.isupper() else state[0].lower() + state[1:]}"
    else:
        raise UnresolvedInventory("No request status")
    conversation.request_ref = str(row["key"])
    return answer + "."


def schedule_answer(conn, services, conversation, message):
    prior = conversation.schedule
    conversation.schedule = None
    areas = bounded(services.areas, conn)
    matches = [area for area in areas if phrase_in(area["name"], message)]
    if not matches and prior and not re.search(r"\b(in|at|for|from|near)\b", message, re.I):
        matches = [area for area in areas if area["key"] == prior[0]]
    area = one(matches)
    records = bounded(services.schedules, conn, ("area", area["key"]))
    selected = [row for row in records if phrase_in(row["service"], message)]
    if not selected and prior and prior[0] == area["key"] and re.search(
        r"\b(?:does|will|is|the)\s+(?:it|collection|pickup)\b|\b(?:it|that|this)\b", message, re.I
    ):
        selected = [row for row in records if row["service"] == prior[1]]
    row = one(selected)
    label = f"{row['service']} collection in {area['name']}"
    if FREQUENCY.search(message):
        weeks = row.get("weeks")
        if not weeks or not isfinite(weeks) or weeks < 1 or weeks % 1:
            raise UnresolvedInventory("Missing repeat interval")
        answer = "is weekly" if weeks == 1 else f"is every {int(weeks)} weeks"
    elif re.search(r"\b(time|start|starts|how early)\b", message, re.I):
        if not row.get("start"):
            raise UnresolvedInventory("Missing start time")
        answer = f"starts at {time_label(row['start'])}"
    elif re.search(r"\b(next|date|when)\b", message, re.I) and row.get("upcoming"):
        answer = f"is next scheduled for {date_label(row['upcoming'])}"
    elif row.get("day") and re.search(r"\b(day|weekday|when|schedule)\b", message, re.I) and not phrase_in("next", message):
        answer = f"is on {row['day']}"
    else:
        raise UnresolvedInventory("Requested schedule detail is missing")
    conversation.schedule = (area["key"], row["service"])
    return f"{label} {answer}."


def charge_answer(conn, services, material, message):
    if not services.charges or material.get("rate_key") is None:
        raise UnresolvedInventory("No pricing relation")
    sites = bounded(services.sites, conn)
    cheapest = LOWEST.search(message)
    location = re.search(r"\b(?:at|in|near|from)\s+([^?.!]+)", message, re.I)
    if location or not cheapest:
        sites = location_matches(sites, location[1] if location else message)
        if not cheapest:
            sites = [one(sites)]
    by_key = {site["rate_key"]: site["name"] for site in sites if site.get("rate_key") is not None}
    rows = bounded(services.charges, conn, ("material", material["rate_key"]))
    rows = [row for row in rows if row["site"] in by_key]
    if not rows or len({row["site"] for row in rows}) != len(rows):
        raise UnresolvedInventory("Ambiguous site charges")
    if any(row["amount"] is None or not isfinite(row["amount"]) or row["amount"] < 0
           or not row["currency"] or not row["unit"] for row in rows):
        raise UnresolvedInventory("Incomplete fee")
    if len({(row["currency"], row["unit"]) for row in rows}) != 1:
        raise UnresolvedInventory("Different currencies or billing units")
    best = min(row["amount"] for row in rows)
    names = sorted(by_key[row["site"]] for row in rows if row["amount"] == best)
    unit = rows[0]["unit"]
    basis = unit if phrase_in("per", unit) or unit.startswith("/") else f"per {unit}"
    label = "The lowest listed fee" if cheapest else "The fee"
    return f"{label} at {', '.join(names)} is {money(best, rows[0]['currency'])} {basis}."


def material_answer(conn, services, message):
    material = one([row for row in bounded(services.materials, conn) if phrase_in(row["name"], message)])
    if PRICE.search(message):
        return charge_answer(conn, services, material, message)
    if DROPOFF.search(message) and not (CURBSIDE.search(message) or DISPOSAL.search(message)):
        if material.get("site") is None:
            raise UnresolvedInventory("Missing destination")
        site = one(bounded(services.sites, conn, ("destination", material["site"])))
        return f"You can drop it off at {site['name']} in {site['city']}."
    details = []
    if CURBSIDE.search(message):
        if not isinstance(material["accepted"], bool):
            raise UnresolvedInventory("Eligibility is unknown")
        details.append("Yes." if material["accepted"] else "No.")
    if material.get("stream") and not phrase_in(material["stream"], material.get("instructions")):
        details.append(f"Use the {material['stream']} bin.")
    if material.get("instructions"):
        details.append(material["instructions"])
    if not details:
        raise UnresolvedInventory("No handling guidance")
    return " ".join(details)


def limit_answer(conn, policies, message):
    tokens = set(terms(message))
    matches = []
    for policy in bounded(policies, conn):
        topic = set(terms(policy["key"]))
        limits = topic & {"limit", "maximum", "allowance", "quota", "cap"}
        subject = topic - limits
        if limits and subject and subject <= tokens and policy["text"]:
            matches.append(policy["text"])
    return one(matches)


def answer_service(conn, services, policies, conversation, message):
    if services.requests:
        answer = request_answer(conn, services.requests, conversation, message)
        if answer:
            conversation.schedule = None
            return answer
    if re.search(r"\bcancel(?:lation)?\b", message, re.I):
        return None
    if services.schedules:
        limit = re.search(r"\b(how many|limit|maximum|allowance)\b", message, re.I)
        if COLLECT.search(message) and limit and not FREQUENCY.search(message):
            return limit_answer(conn, policies, message)
        follow_up = conversation.schedule and re.search(r"\b(it|this|that|how often)\b", message, re.I)
        if (COLLECT.search(message) or follow_up) and (TIMING.search(message) or FREQUENCY.search(message)):
            return schedule_answer(conn, services, conversation, message)
        conversation.schedule = None
    if services.materials and any(pattern.search(message) for pattern in (PRICE, CURBSIDE, DISPOSAL, DROPOFF)):
        return material_answer(conn, services, message)
    return None
