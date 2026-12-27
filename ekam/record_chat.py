"""Read named records and compute availability from explicit database facts."""

from datetime import datetime
import re

from .catalog import phrase_in
from .display import date_label, time_label
from .inventory import OTHER_LOCATIONS, UnresolvedInventory, location_matches
from .language import COUNT_WORD, count_value
from .relations import bounded, one


TERM_REF = re.compile(
    r"\b(?:loan|checkout|lease|subscription|membership|contract)\s+"
    r"(?:(?:number|no\.?|id|code|ref)\s*)?#?\s*([a-z]*-?\d[a-z0-9-]*)\b", re.I,
)
RENEW = re.compile(r"\b(renew(?:al|als|ed)?|extend|extensions?)\b", re.I)
DUE = re.compile(r"\b(due|expires?|expiry|deadline|return by|bring back)\b", re.I)
SPACES = re.compile(r"\b(places?|spots?|spaces?|seats?|slots?|capacity|vacancies)\b", re.I)
WHEN = re.compile(r"\b(when|what time|which day|date|start|starts|begin|begins)\b", re.I)
WHERE = re.compile(r"\b(where|venue|location|held|which (?:branch|site|building|room))\b", re.I)
AUTHOR = re.compile(r"\b(who wrote|written by|author|writer|artist|creator|composer|who created|kisne likh\w*)\b", re.I)
FORMAT = re.compile(r"\b(medium|format|media|edition type|paperback|hardback|hardcover|audio ?book|e-?book)\b", re.I)
LOCATOR = re.compile(r"\b(shelf|shelves|rack|aisle|call number|locator)\b", re.I)
TAKE = re.compile(r"\b(borrow|take .+ home|check out|lend|loanable|circulate|reference only)\b", re.I)
COUNT = re.compile(r"\b(available|availability|copies|in stock|how many|on hand)\b", re.I)
FOLLOW = re.compile(r"\b(it|that|this|there|its)\b", re.I)


def required(row, field):
    value = row.get(field)
    if value is None or value == "":
        raise UnresolvedInventory(f"Unknown {field}")
    return value


def remaining(row):
    maximum, used = required(row, "maximum"), required(row, "used")
    if not 0 <= used <= maximum:
        raise UnresolvedInventory("Invalid count or limit")
    return maximum - used


def hold_blocks_renewal(conn, policies):
    # A hold is a fact about a record. Its effect must be supported by a rule.
    rules = [row["text"] for row in bounded(policies, conn)
             if phrase_in("renewal", row["key"]) and row.get("text")]
    rule = one(rules)
    return re.search(
        r"\b(?:holds?|reservations?)\s+(?:blocks?|prevents?|prohibits?|disallows?)\s+(?:a\s+)?renewals?\b"
        r"|\b(?:cannot|can't|may not) (?:be )?renew(?:ed)?\b[^.!?]*\b(?:if|when|while)\b[^.!?]*\bhold\b",
        rule, re.I,
    )


def term_answer(conn, relation, key, message, policies):
    rows = relation.rows(conn, where=("key", key), limit=2)
    if not rows and isinstance(key, str) and key.upper() != key:
        rows = relation.rows(conn, where=("key", key.upper()), limit=2)
    row = one(rows)
    label = str(row["key"])
    if RENEW.search(message):
        if required(row, "hold"):
            if not hold_blocks_renewal(conn, policies):
                raise UnresolvedInventory("No clear renewal restriction")
            answer = f"No. A pending hold blocks renewal of {label}."
        else:
            left = remaining(row)
            answer = f"{label} has {left} renewal{'s' if left != 1 else ''} remaining."
    elif DUE.search(message):
        due = required(row, "due")
        answer = f"{label} is due on {date_label(due)}"
        if isinstance(due, datetime):
            answer += f" at {time_label(due)}"
        answer += "."
    else:
        raise UnresolvedInventory("Unsupported record request")
    return answer, ("term", row["key"], None)


def event_answer(conn, records, row, message):
    label = required(row, "name")
    if SPACES.search(message):
        left = remaining(row)
        if re.search(r"\b(if|assuming|suppose|after)\b", message, re.I):
            sizes = re.findall(rf"\b({COUNT_WORD})\s+(?:of us|people|guests?|sign up|places?|seats?|spots?)\b",
                               message, re.I)
            if (not re.search(r"\b(sign up|register|enroll?|book|reserve)\b", message, re.I)
                    or re.search(r"\b(cancel|withdraw|don't|not)\b", message, re.I)):
                raise UnresolvedInventory("Unsupported scenario")
            added = count_value(one(sizes))
            if added > left:
                return f"Only {left} places are open, fewer than the requested {added}.", None
            left -= added
            answer = f"After {added} signups, {left} place{'s' if left != 1 else ''} would remain for {label}."
        else:
            answer = f"{label} has {left} place{'s' if left != 1 else ''} remaining."
    else:
        parts = [label]
        if WHERE.search(message):
            venue = required(row, "site")
            site = one(records.sites.rows(conn, where=("event_key", venue), limit=2))
            parts.append(f"is at {required(site, 'name')}")
        else:
            parts.append("starts")
        if WHEN.search(message):
            start = required(row, "start")
            parts.append(f"on {date_label(start)}")
            if isinstance(start, datetime):
                parts.append(f"at {time_label(start)}")
        answer = " ".join(parts) + "."
    return answer, ("event", row["key"], None)


def permitted(item):
    flags = []
    if "restricted" in item:
        flags.append(not required(item, "restricted"))
    if "allowed" in item:
        flags.append(required(item, "allowed"))
    if not flags or len(set(flags)) != 1:
        raise UnresolvedInventory("No consistent lending permission")
    return flags[0]


def checked_quantity(row):
    quantity = required(row, "available")
    if quantity < 0 or (row.get("total") is not None and quantity > row["total"]):
        raise UnresolvedInventory("Unreliable availability")
    return quantity


def availability(conn, records, item, message, excluded=None):
    name = item["name"]
    locating = LOCATOR.search(message) and excluded is None
    if TAKE.search(message) or excluded is not None or (not locating and ("restricted" in item or "allowed" in item)):
        if not permitted(item):
            reason = "for reference only" if item.get("restricted") else "not available to borrow"
            return f"No. {name} is {reason}.", None
        if excluded is None and not COUNT.search(message) and not re.search(r"\b(at|from|in)\b", message, re.I):
            return f"{name} is eligible for borrowing. Availability depends on the location.", None
    sites = bounded(records.sites, conn)
    balances = bounded(records.quantities, conn, ("item", required(item, "quantity_key")))
    if re.search(r"\b(across (?:all )?(?:branches|locations|sites)|all (?:branches|locations|sites)|combined)\b", message, re.I):
        if not balances or len({required(row, "site") for row in balances}) != len(balances):
            raise UnresolvedInventory("Missing or duplicate balances")
        available = sum(checked_quantity(row) for row in balances)
        if re.search(r"\b(off the shelf|unavailable|not available)\b", message, re.I):
            absent = sum(required(row, "total") for row in balances) - available
            return f"Across recorded locations, {absent} copies of {name} are off the shelf.", None
        if not re.search(r"\b(available|availability|on the shelf|in stock)\b", message, re.I):
            raise UnresolvedInventory("Unclear quantity")
        return f"Across recorded locations, {available} copies of {name} are available.", None
    if excluded is not None:
        sites = [site for site in sites if site["quantity_key"] != excluded]
    else:
        sites = [one(location_matches(sites, re.sub(re.escape(name), " ", message, flags=re.I)))]
    matches = []
    for site in sites:
        entries = [row for row in balances if row["site"] == site["quantity_key"]]
        if not entries and excluded is not None:
            continue
        row = one(entries)
        label = required(site, "name")
        if locating:
            return f"Find {name} at {label} under {required(row, 'locator')}.", None
        quantity = checked_quantity(row)
        if quantity or excluded is None:
            matches.append(f"{label} has {quantity} available")
    if excluded is not None and not matches:
        raise UnresolvedInventory("No confirmed alternative")
    context = ("item", item["key"], sites[0]["quantity_key"] if excluded is None else excluded)
    return " and ".join(matches) + f" for {name}.", context


def describe(conn, records, message, prior_key=None):
    items = records.items
    if re.search(r"\bby\b", message, re.I) and not re.search(r"\bwho\b", message, re.I):
        rows = items.rows(conn, mentioned=("creator", message), limit=21)
        if rows:
            if len(rows) > 20 or len({row["creator"] for row in rows}) != 1:
                raise UnresolvedInventory("Ambiguous or lengthy list")
            if TAKE.search(message) or COUNT.search(message):
                site = one(location_matches(bounded(records.sites, conn), message))
                names = []
                for item in rows:
                    balances = bounded(records.quantities, conn, ("item", required(item, "quantity_key")))
                    local = [r for r in balances if r["site"] == site["quantity_key"]]
                    if local and permitted(item) and checked_quantity(one(local)):
                        names.append(required(item, "name"))
                if not names:
                    raise UnresolvedInventory("No confirmed matches")
                return f"Available at {site['name']} by {rows[0]['creator']}: " + ", ".join(sorted(names)) + ".", None
            names = sorted(required(row, "name") for row in rows)
            return f"Works by {rows[0]['creator']} include " + " and ".join(names) + ".", None
    if not any(pattern.search(message) for pattern in (AUTHOR, FORMAT, COUNT, LOCATOR, TAKE)):
        return None
    matches = items.rows(conn, mentioned=("name", message), limit=2)
    if not matches and prior_key is not None and FOLLOW.search(message) and (AUTHOR.search(message) or FORMAT.search(message)):
        matches = items.rows(conn, where=("key", prior_key), limit=2)
    if not matches:
        if LOCATOR.search(message) or TAKE.search(message):
            raise UnresolvedInventory("Unrecognized item")
        return None
    item = one(matches)
    if AUTHOR.search(message):
        return f"{item['name']} is by {required(item, 'creator')}.", ("item", item["key"], None)
    if FORMAT.search(message):
        return f"The format of {item['name']} is {required(item, 'medium')}.", ("item", item["key"], None)
    return availability(conn, records, item, message)


def answer_records(conn, records, policies, message, prior):
    topic, key, site = prior or (None, None, None)
    if records.terms:
        refs = {match[1] for match in TERM_REF.finditer(message)}
        if refs:
            return term_answer(conn, records.terms, one(list(refs)), message, policies)
        if topic == "term" and FOLLOW.search(message) and (RENEW.search(message) or DUE.search(message)):
            if re.search(r"\b[a-z]+-\d", message, re.I):
                raise UnresolvedInventory("Follow-up contains another reference")
            return term_answer(conn, records.terms, key, message, policies)
        if TAKE.search(message) and re.search(r"\b(how long|period|duration|how many days)\b", message, re.I):
            rules = [row for row in bounded(policies, conn)
                     if any(phrase_in(subject, row["key"]) for subject in
                            ("loan period", "borrowing period", "loan duration", "lending period"))]
            return required(one(rules), "text"), None
    if records.events and (WHEN.search(message) or WHERE.search(message) or SPACES.search(message)):
        matches = records.events.rows(conn, mentioned=("name", message), limit=3)
        if len(matches) == 2 and SPACES.search(message) and re.search(r"\b(more|fewer|difference|compare)\b", message, re.I):
            low, high = sorted(matches, key=remaining)
            delta = remaining(high) - remaining(low)
            if not delta:
                return "Both events have the same number of places remaining.", None
            return f"{high['name']} has {delta} more open places than {low['name']}.", None
        if not matches and topic == "event" and FOLLOW.search(message):
            matches = records.events.rows(conn, where=("key", key), limit=2)
        if matches:
            return event_answer(conn, records, one(matches), message)
    if records.items:
        if topic == "item" and site is not None and OTHER_LOCATIONS.search(message) and FOLLOW.search(message):
            item = one(records.items.rows(conn, where=("key", key), limit=2))
            return availability(conn, records, item, message, site)
        return describe(conn, records, message, key if topic == "item" else None)
    return None
