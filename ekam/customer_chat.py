from datetime import date, datetime, timedelta
import re

from .calculations import answer_calculation
from .catalog import active, catalogue_answer, money, phrase_in, select_catalog, variant_name, variant_price
from .database import identifier_words
from .display import date_label, time_label
from .inventory import (
    NotBookable,
    OTHER_LOCATIONS,
    STOCK_REQUEST,
    UnresolvedInventory,
    answer_inventory,
    location_matches,
    lookup_stock,
)
from .language import asks_for_feature, asks_for_location
from .record_chat import answer_records
from .service_chat import answer_service
from .transit_chat import answer_transit


ORDER_NUMBER = re.compile(
    r"\b(?:order|booking|reservation|purchase)\s+(?:(?:number|id|code)\s+)?#?\s*"
    r"([a-z]*\d[a-z0-9-]*|[a-z]+-\d[a-z0-9-]*)\b", re.I,
)
WARRANTY = re.compile(r"\bwarr[ae]nty\b", re.I)
HUMAN_REQUEST = re.compile(
    r"\b(refund|chargeback|dispute|charged twice|phone number|mobile number|"
    r"custom size|custom sized|made to measure|launch|launching)\b",
    re.I,
)
ORDER_FOLLOW_UP = re.compile(
    r"\b(cancel|what did i order|items|return|warr[ae]nty|status|pick it up|pickup|collection)\b", re.I,
)
STORE = re.compile(
    r"\b(stores?|branch(?:es)?|outlets?|depots?|pickup (?:points?|locations?)|"
    r"terminals?|stations?|stops?|ports?|docks?)\b", re.I,
)
BOARDING_LOCATION = re.compile(
    r"\bwhere\b.*\b(?:board|embark)\b|\b(?:boarding|embarkation) (?:point|location|terminal)\b",
    re.I,
)
BAGGAGE = re.compile(r"\b(baggage|luggage|bags?)\b", re.I)
HOURS = re.compile(r"\b(hours|open|opens|opening|close|closes|closing|weekly off|band|khul\w*)\b", re.I)
PARTY = re.compile(r"\b(passengers?|travell?ers?|guests?|people|party size|headcount)\b", re.I)
NEXT_VARIANT = re.compile(r"^\s*(?:and|what about|how about)\s+", re.I)
CURRENCY = re.compile(r"(?<!\w)(Rs\.?|INR|USD|GBP|EUR|CAD|AUD)\s*(?=\d)|([₹$£€])\s*(?=\d)", re.I)
LOCATION_CLAUSE = re.compile(r"\b(?:at|in|from|near)\s+(?!stock\b)([^?.!,;]+)", re.I)
BOOKING_ACTION = re.compile(
    r"\b(rent|rental|renting|rentable|book|booking|bookable|reserve|reservable|hire)\b", re.I,
)
BOOKABILITY_QUERY = re.compile(
    r"\b(?:can|could|may)\s+(?:i|we)\s+(?:rent|hire|book|reserve)\b"
    r"|\b(?:is|are)\b.*\b(?:rentable|bookable|reservable)\b", re.I,
)


def policy_text(conn, schema, *keywords):
    if not schema.policies:
        raise UnresolvedInventory("Policy table not recognized")
    rows = schema.policies.rows(conn, limit=101)
    matches = [
        row["text"] for row in rows
        if isinstance(row.get("text"), str) and any(phrase_in(key, row["key"]) for key in keywords)
    ]
    if len(matches) != 1:
        raise UnresolvedInventory("Policy could not be identified")
    return matches[0]


def currency_for(conn, schema, variants=()):
    supplied = {row["currency"] for row in variants if row.get("currency")}
    if len(supplied) == 1:
        return next(iter(supplied))
    if supplied or not schema.policies:
        return ""
    found = set()
    for row in schema.policies.rows(conn, limit=101):
        for match in CURRENCY.finditer(row.get("text") or ""):
            unit = (match[1] or match[2]).rstrip(".")
            found.add("Rs" if unit.casefold() in {"rs", "inr", "₹"} else unit.upper())
    return next(iter(found)) if len(found) == 1 else ""


def store_answer(conn, schema, message):
    if not schema.locations:
        raise UnresolvedInventory("Store table not recognized")
    rows = schema.locations.rows(conn, limit=101)
    if len(rows) > 100:
        raise UnresolvedInventory("Too many stores to identify")
    features = []
    for field in schema.locations.fields:
        if field.startswith("feature:"):
            label = field.removeprefix("feature:")
            if asks_for_feature(label, message):
                features.append((field, label))
    if len(features) > 1:
        raise UnresolvedInventory("Multiple store features requested")
    if features:
        field, label = features[0]
        selected = location_matches(rows, message)
        if selected:
            rows = selected
            if len(rows) == 1 and isinstance(rows[0].get(field), bool):
                verb = "has" if rows[0][field] else "does not have"
                return f"{rows[0]['name']} {verb} {label}."
        elif not re.search(r"\b(which|what|list|any|where)\b", message, re.I):
            raise UnresolvedInventory("Unidentified location")
        supported = [row for row in rows if row.get(field) is True]
        if not supported:
            if rows and all(row.get(field) is False for row in rows):
                return f"No listed locations have {label}."
            raise UnresolvedInventory("No confirmed locations with this feature")
        return f"Locations with {label}: " + "; ".join(
            f"{row['name']} ({row['city']})" for row in supported
        ) + "."
    matches = location_matches(rows, message)
    if not matches:
        raise UnresolvedInventory("Store could not be identified")
    if HOURS.search(message):
        return " ".join(location_hours(row) for row in matches)
    if not asks_for_location(message):
        raise UnresolvedInventory("No matching location attribute")
    return "Yes. " + "; ".join(f"{row['name']} in {row['city']}" for row in matches) + "."


def location_hours(row):
    if not row.get("opens") or not row.get("closes"):
        raise UnresolvedInventory("Hours could not be confirmed")
    opens, closes = (time_label(row[key]) for key in ("opens", "closes"))
    answer = f"{row['name']} opens at {opens} and closes at {closes}."
    day = row.get("weekly_off")
    if day and day.casefold() not in {"none", "no", "n/a"}:
        answer += f" It is closed on {day}s."
    return answer


def stock_question_parts(conn, schema, message):
    clauses = list(LOCATION_CLAUSE.finditer(message))
    if not clauses:
        return message, message
    locations = schema.locations.rows(conn, limit=101) if schema.locations else []
    for clause in reversed(clauses):
        hint = clause[1].strip()
        if not locations or location_matches(locations, hint):
            return (message[:clause.start()] + message[clause.end():]).strip(), hint
    return message, message


def stock_answer(conn, schema, message, filters, other_locations):
    if not schema.inventory:
        raise UnresolvedInventory("Stock schema not recognized")
    item_question, location_question = stock_question_parts(conn, schema, message)
    booking_requested = bool(BOOKING_ACTION.search(item_question))
    if not schema.products or not schema.variants:
        if filters and filters != message:
            raise UnresolvedInventory("Stock variant follow-up is unsupported for this source")
        try:
            return answer_inventory(
                conn, schema.inventory, item_question, location_question,
                other_locations=other_locations, require_bookable=booking_requested,
            )
        except NotBookable as error:
            return str(error)
    size_question = filters if filters and filters != message else item_question
    selection = select_catalog(conn, schema, item_question, size_message=size_question)
    if not selection.named or not active(selection.named):
        raise UnresolvedInventory("Stock query needs a currently offered product")
    if selection.variants and all(row["booking_allowed"] is False for row in selection.variants):
        label = variant_name(selection.variants[0]) if len(selection.variants) == 1 else "The matching options"
        return f"{label} cannot be booked."
    variants = [row for row in selection.variants if row.get("sellable", True) is not False]
    if booking_requested:
        variants = [row for row in variants if row["booking_allowed"] is True]
    else:
        variants = [row for row in variants if row["booking_allowed"] is not False]
    if not variants or len(variants) > 16:
        raise UnresolvedInventory("Stock variant could not be identified")
    indexed = {}
    for variant in variants:
        for key, location, city, quantity in lookup_stock(conn, schema.inventory, variant["id"]):
            if type(quantity) is int and quantity >= 0:
                indexed.setdefault(key, (location, city, []))[2].append((variant, quantity))
    if not indexed:
        raise UnresolvedInventory("No stock quantities available")
    locations = [{"key": key, "name": name, "city": city} for key, (name, city, _) in indexed.items()]
    matches = location_matches(locations, location_question)
    if len(matches) != 1:
        raise UnresolvedInventory("Stock query needs a specific store")
    key = matches[0]["key"]
    name, city, local = indexed[key]
    positives = [(row, quantity) for row, quantity in local if quantity > 0]
    others = [
        (other_name, other_city, sum(qty for _, qty in values), len(values))
        for other_key, (other_name, other_city, values) in indexed.items() if other_key != key
    ]
    others.sort(key=lambda row: (-row[2], row[0]))
    if other_locations:
        if len(variants) != 1:
            raise UnresolvedInventory("Specify a variant before comparing other stores")
        available = [f"{other_name} ({qty})" for other_name, _, qty, _ in others if qty > 0]
        zero = [other_name for other_name, _, qty, count in others if qty == 0 and count == len(variants)]
        if not positives and len(local) == len(variants):
            zero.append(name)
        answer = ("In stock at " + ", ".join(available) + "." if available
                  else "No other location with recorded stock has it in stock.")
        return answer + (" Out of stock at " + ", ".join(sorted(zero)) + "." if zero else "")
    if positives:
        currency = currency_for(conn, schema, variants)
        entries = []
        for row, qty in positives:
            detail = f"{qty} in stock of {variant_name(row)}"
            if row.get("price") is not None:
                rate = variant_price(row, currency)
                detail += f" ({rate}{'' if row.get('price_period') else ' each'})"
            entries.append(detail)
        return f"{name} has " + "; ".join(entries) + "."
    if len(local) != len(variants):
        raise UnresolvedInventory("Some variant stock levels are unknown")
    size_labels = {row["size"] for row in variants if row.get("size")}
    size = f" {next(iter(size_labels))}" if len(size_labels) == 1 else ""
    answer = f"{name} is out of stock (0 available) for {selection.named['name']}{size}."
    nearby = next((row for row in others if city and row[1] == city and row[2] > 0), None)
    if nearby:
        answer += f" {nearby[0]} also serves {city} and has {nearby[2]} in stock."
    return answer


def order_rows(conn, schema, order_id):
    if not all((schema.lines, schema.variants, schema.products)):
        raise UnresolvedInventory("Order items could not be joined")
    results = []
    for item in schema.lines.rows(conn, where=("order", order_id), limit=21):
        variants = schema.variants.rows(conn, where=("id", item["variant"]), limit=2)
        if len(variants) != 1:
            raise UnresolvedInventory("Order variant not found")
        variant = variants[0]
        products = schema.products.rows(conn, where=("id", variant["product"]), limit=2)
        if len(products) != 1:
            raise UnresolvedInventory("Order product not found")
        results.append({**item, **variant, "product_row": products[0]})
    if not results or len(results) > 20:
        raise UnresolvedInventory("Order items could not be listed")
    return results


def order_location_name(conn, schema, order):
    if not schema.order_location or order.get("location") is None:
        return None
    matches = schema.locations.rows(conn, where=("order_key", order["location"]), limit=2)
    return matches[0]["name"] if len(matches) == 1 else None


def order_answer(conn, schema, order_id, message, today):
    if not schema.orders:
        raise UnresolvedInventory("Orders table not recognized")
    rows = schema.orders.rows(conn, where=("id", order_id), limit=2)
    if len(rows) != 1:
        raise UnresolvedInventory("Order not found")
    order = rows[0]
    if not order.get("status"):
        raise UnresolvedInventory("Order status is unavailable")
    status = order["status"].casefold()
    record = (schema.orders.kind or "order").capitalize()
    delivered = order.get("delivered")
    if isinstance(delivered, datetime):
        delivered = delivered.date()

    if PARTY.search(message) and re.search(r"\b(how many|number|count|size|kitne|kitni)\b", message, re.I):
        count = order.get("party")
        if type(count) is not int or count < 0:
            raise UnresolvedInventory("Unknown party size")
        return f"The party size on {record.lower()} {order_id} is {count}."
    if BOARDING_LOCATION.search(message):
        location = order_location_name(conn, schema, order)
        if not location:
            raise UnresolvedInventory("The boarding location could not be confirmed")
        return f"Boarding location for {record.lower()} {order_id}: {location}."

    if re.search(r"\bcancel\b", message, re.I):
        policy = policy_text(conn, schema, "cancellation", "cancel")
        if status in {"processing", "pending", "confirmed", "unshipped"} and re.search(
            r"free of charge until (?:they are |it is )?shipped", policy, re.I
        ):
            return f"Yes. Order {order_id} has not shipped and can be cancelled free of charge."
        return f"{record} {order_id} is {status}. {policy}"
    if re.search(r"\breturn\b", message, re.I):
        policy = policy_text(conn, schema, "returns", "return")
        match = re.search(r"within (\d+) days? of delivery", policy, re.I)
        if delivered and match:
            days = int(match[1])
            trial = re.search(r"\b([A-Za-z]+) have a (\d+)-night trial\b", policy)
            if trial and phrase_in(trial[1], message):
                days = int(trial[2])
            deadline = delivered + timedelta(days=days)
            if today > deadline:
                return (
                    f"No. Order {order_id} was delivered on {date_label(delivered)}. "
                    f"The {days}-day return window closed on {date_label(deadline)}."
                )
        return f"For order {order_id}, the return policy is: {policy}"
    if WARRANTY.search(message):
        items = [row for row in order_rows(conn, schema, order_id)
                 if phrase_in(row["product_row"]["category"], message)]
        if len(items) != 1 or not delivered or not items[0]["product_row"].get("warranty"):
            raise UnresolvedInventory("Warranty needs an identifiable delivered item")
        item = items[0]
        months = item["product_row"]["warranty"]
        months_elapsed = (today.year - delivered.year) * 12 + today.month - delivered.month
        within_warranty = (months_elapsed, today.day) <= (months, delivered.day)
        prefix = "Yes, it is within warranty." if within_warranty else "The warranty period has passed."
        policy = policy_text(conn, schema, "warranty")
        return (
            f"{prefix} Order {order_id} ({variant_name(item)}) was delivered on {date_label(delivered)} "
            f"and has a {months}-month warranty. {policy}"
        )
    if re.search(r"\b(what did i order|items|what was in)\b", message, re.I):
        items = order_rows(conn, schema, order_id)
        currency = currency_for(conn, schema, items)
        formatted = [
            f"{variant_name(row)} at {money(row['unit_price'], currency)}"
            + (f" each (quantity {row['quantity']})" if row["quantity"] != 1 else "")
            for row in sorted(items, key=variant_name)
        ]
        return f"{record} {order_id} contains " + "; ".join(formatted) + "."

    answer = f"{record} {order_id} is {status}"
    if record == "Order" and status == "processing":
        answer += " (not shipped yet)"
    answer += "."
    pickup = order.get("pickup")
    if isinstance(pickup, datetime):
        answer += f" Pickup is {date_label(pickup)} at {time_label(pickup)}."
    elif isinstance(pickup, date):
        answer += f" Pickup is on {date_label(pickup)}."
    elif delivered:
        answer += f" Delivered on {date_label(delivered)}."
    elif order.get("promised"):
        answer += f" Promised delivery is {date_label(order['promised'])}."
    location = order_location_name(conn, schema, order)
    if location:
        tokens = set(identifier_words(schema.order_location.column))
        label = "Pickup location" if pickup or record == "Booking" else "Order store"
        if tokens & {"board", "boarding", "embark", "embarkation"}:
            label = "Boarding location"
        answer += f" {label}: {location}."
    return answer


def deposit_answer(conn, schema, message):
    policy = policy_text(conn, schema, "deposit")
    try:
        selection = select_catalog(conn, schema, message)
    except UnresolvedInventory:
        return policy
    category = selection.category or (selection.named or {}).get("category")
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Za-z])", policy)
    relevant = [sentence for sentence in sentences if phrase_in(category, sentence)]
    return " ".join(relevant) if relevant else policy


def price_policy_answer(conn, schema, selection, message, currency):
    variants = selection.sellable()
    if len(variants) != 1:
        raise UnresolvedInventory("Policy calculation requires one sellable variant")
    row = variants[0]
    price = row["price"]
    if re.search(r"\bemi\b", message, re.I):
        policy = policy_text(conn, schema, "emi")
        match = re.search(r"\babove\s*(?:Rs\.?|INR|₹|USD|\$)?\s*([\d,]+)", policy, re.I)
        if match and re.search(r"\bno.cost EMI\b", policy, re.I):
            threshold = int(match[1].replace(",", ""))
            qualifies = price > threshold
            relation = "above" if qualifies else "at or below"
            result = "Yes" if qualifies else "No"
            return f"{result}. The price is {money(price, currency)}, {relation} {money(threshold, currency)}. {policy}"
        return f"The price is {money(price, currency)}. {policy}"
    policy = policy_text(conn, schema, "delivery charges", "shipping charges")
    if not schema.locations or len(location_matches(schema.locations.rows(conn, limit=101), message)) != 1:
        raise UnresolvedInventory("Delivery destination could not be confirmed")
    match = re.search(
        r"free delivery on orders of\s*(?:Rs\.?|INR|₹|USD|\$)?\s*([\d,]+)\s*or more within city limits"
        r"\.\s*orders below that pay\s*(?:Rs\.?|INR|₹|USD|\$)?\s*([\d,]+)", policy, re.I,
    )
    if not match:
        return f"The price is {money(price, currency)}. {policy}"
    threshold, fee = (int(value.replace(",", "")) for value in match.groups())
    charge = "free" if price >= threshold else money(fee, currency)
    return (
        f"{variant_name(row)} costs {money(price, currency)}. "
        f"Within city limits, orders below {money(threshold, currency)} pay {money(fee, currency)}, "
        f"so delivery for this item is {charge}."
    )


def answer_customer(conn, schema, conversation, message, *, transit=None, services=None, records=None,
                    calculations=None):
    previous, conversation.record = conversation.record, None
    prior_calc, conversation.calculation = conversation.calculation, None
    if HUMAN_REQUEST.search(message):
        raise UnresolvedInventory("This request needs a person")

    order = ORDER_NUMBER.search(message) or re.search(
        r"\b([a-z]+-\d[a-z0-9-]*)\s+(?:(?:ka|ki|ke)\s+)?(?:booking|reservation|order|purchase)\b",
        message, re.I,
    )
    if order:
        order_id = order[1]
        answer = order_answer(conn, schema, order_id, message, date.today())
        conversation.order_id = order_id
        return answer

    if calculations and not WARRANTY.search(message):
        result = answer_calculation(conn, calculations, schema.policies, message, prior_calc)
        if result is not None:
            answer, conversation.calculation = result
            return answer

    if records:
        result = answer_records(conn, records, schema.policies, message, previous)
        if result is not None:
            answer, conversation.record = result
            return answer

    if services:
        result = answer_service(conn, services, schema.policies, conversation, message)
        if result is not None:
            return result

    transit_result = answer_transit(conn, transit, message, conversation.trip_ref, schema.policies)
    if transit_result is not None:
        answer, reference = transit_result
        if reference:
            conversation.trip_ref = reference
        return answer

    if conversation.order_id and (ORDER_FOLLOW_UP.search(message) or BOARDING_LOCATION.search(message)
                                  or PARTY.search(message)):
        return order_answer(conn, schema, conversation.order_id, message, date.today())

    other_locations = bool(OTHER_LOCATIONS.search(message))
    variant_follow_up = bool(conversation.stock_question and NEXT_VARIANT.search(message))
    if other_locations or variant_follow_up:
        if not conversation.stock_question:
            raise UnresolvedInventory("Stock follow-up needs a prior stock question")
        filters = message if variant_follow_up else conversation.stock_filters
        answer = stock_answer(conn, schema, conversation.stock_question, filters, other_locations)
        conversation.stock_filters = filters
        return answer

    if re.search(r"\bdelivery time\b", message, re.I):
        raise UnresolvedInventory("No order or delivery estimate was identified")
    if re.search(r"\bdeposit\b", message, re.I):
        return deposit_answer(conn, schema, message)
    if re.search(r"\bcancel(?:lation)?\b", message, re.I):
        return policy_text(conn, schema, "cancellation", "cancel")
    if transit and BAGGAGE.search(message):
        return policy_text(conn, schema, "baggage", "luggage", "bag")
    stock_question = STOCK_REQUEST.search(message) or BOOKABILITY_QUERY.search(message)
    price_policy = bool(re.search(r"\b(emi|delivery charges|shipping charges)\b", message, re.I))
    if stock_question and not price_policy:
        answer = stock_answer(conn, schema, message, message, False)
        conversation.stock_question = message
        conversation.stock_filters = message
        return answer
    feature = schema.locations and any(
        asks_for_feature(field.removeprefix("feature:"), message)
        for field in schema.locations.fields if field.startswith("feature:")
    )
    if feature or (STORE.search(message) and not price_policy):
        return store_answer(conn, schema, message)

    selection = select_catalog(conn, schema, message)
    currency = currency_for(conn, schema, selection.variants)
    if price_policy:
        return price_policy_answer(conn, schema, selection, message, currency)
    if WARRANTY.search(message):
        products = [selection.named] if selection.named else selection.products
        terms = {row.get("warranty") for row in products}
        if len(terms) != 1 or None in terms:
            raise UnresolvedInventory("Warranty term could not be resolved")
        months = terms.pop()
        years = f" ({months // 12} years)" if months >= 12 and months % 12 == 0 else ""
        names = ", ".join(row["name"] for row in products)
        answer = f"{names}: {months}-month{years} warranty."
        try:
            policy = policy_text(conn, schema, "returns")
        except UnresolvedInventory:
            return answer
        trial = re.search(r"\b([A-Za-z]+) have a (\d+)-night trial\b", policy)
        category = selection.category or (selection.named or {}).get("category")
        return answer + (f" {trial[0]}." if trial and phrase_in(trial[1], category) else "")
    return catalogue_answer(selection, message, currency)
