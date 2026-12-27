import re
from dataclasses import dataclass

from psycopg import sql

from .database import ForeignKey, Table, booking_permissions, booking_state


STOCK_REQUEST = re.compile(r"\b(stock|available|availability|in\s+inventory)\b", re.I)
OTHER_LOCATIONS = re.compile(
    r"\b(other|elsewhere|anywhere else|where else)\b.*\b(stores?|branch(?:es)?|locations?)\b"
    r"|\b(anywhere else|where else|elsewhere)\b",
    re.I,
)
LOCATION_LABELS = ("store_name", "branch_name", "location_name", "warehouse_name", "outlet_name")
CITY_LABELS = ("city", "town", "municipality")
ITEM_LABELS = ("product_name", "item_name", "name", "title", "label")
QUANTITY_LABELS = (
    "qty_available", "quantity_available", "available_quantity", "available_qty",
    "on_hand", "stock_quantity", "stock_qty", "stock_level", "quantity_in_stock", "quantity",
)
DESCRIPTORS = (("size", "item_size"), ("colour", "color", "finish"), ("sku", "item_code"))
GENERIC_WORDS = frozenset({"a", "an", "at", "do", "have", "in", "is", "it", "of", "the",
                           "store", "stores", "branch", "location", "stock", "you"})


class UnresolvedInventory(ValueError):
    pass


class NotBookable(UnresolvedInventory):
    pass


@dataclass(frozen=True)
class Inventory:
    stock: Table
    quantity: str
    location: ForeignKey
    location_name: str
    location_city: str | None
    item: ForeignKey
    product: ForeignKey | None
    product_name: str
    descriptors: tuple[str, ...]
    sellable: str | None
    booking_permissions: dict[str, bool]


def first_column(columns, aliases):
    return next((name for name in aliases if name in columns), None)


def discover_inventory(schema):
    candidates = []
    for stock, references in schema.foreign_keys.items():
        quantity = first_column(schema.columns[stock], QUANTITY_LABELS)
        if quantity is None:
            continue
        locations = []
        for ref in references:
            columns = schema.columns[ref.target]
            city = first_column(columns, CITY_LABELS)
            name = first_column(columns, LOCATION_LABELS)
            if city and not name:
                name = first_column(columns, ("name", "title", "label"))
            if name:
                locations.append((ref, name, city))
        if len(locations) != 1:
            continue
        location, location_name, city = locations[0]
        items = [ref for ref in references if ref != location]
        if len(items) != 1:
            continue
        item = items[0]
        item_columns = schema.columns[item.target]
        product_links = [
            (ref, first_column(schema.columns[ref.target], ITEM_LABELS))
            for ref in schema.foreign_keys.get(item.target, ())
            if ref.target != location.target
        ]
        product_links = [(ref, name) for ref, name in product_links if name]
        if len(product_links) > 1:
            continue
        product, product_name = product_links[0] if product_links else (
            None, first_column(item_columns, ITEM_LABELS)
        )
        if product_name:
            descriptors = tuple(
                column for aliases in DESCRIPTORS
                if (column := first_column(item_columns, aliases))
            )
            candidates.append(Inventory(
                stock, quantity, location, location_name, city, item, product,
                product_name, descriptors, first_column(item_columns, ("is_sellable", "sellable")),
                booking_permissions(schema.types[item.target]),
            ))
    return candidates[0] if len(candidates) == 1 else None


def words(value):
    return re.findall(r"[^\W_]+", str(value).casefold())


def phrase_in(value, question):
    phrase = " ".join(words(value))
    return bool(phrase) and f" {phrase} " in f" {' '.join(words(question))} "


def find_label(options, question, *, generic_words=GENERIC_WORDS):
    tokens = set(words(question)) - generic_words
    matches = []
    for key, label in options:
        label_tokens = set(words(label)) - generic_words
        overlap = len(tokens & label_tokens)
        if overlap:
            matches.append(((phrase_in(label, question), overlap), key))
    if matches:
        best = max(score for score, _ in matches)
        winners = [key for score, key in matches if score == best]
        if len(winners) == 1:
            return winners[0]
    return None


def location_matches(rows, message):
    # Resolve explicit geographic constraints before fuzzy name overlap.
    named = [row for row in rows if phrase_in(row["name"], message)]
    cities = {row["city"] for row in rows if row.get("city") and phrase_in(row["city"], message)}
    if cities:
        return [row for row in (named or rows) if row.get("city") in cities]
    if named:
        return named
    location_words = GENERIC_WORDS | {
        "terminal", "terminals", "station", "stations", "port", "ports",
        "dock", "docks", "stop", "stops", "wharf", "wharves",
        "depot", "depots", "centre", "center", "facility", "site", "hub",
    }
    # Use the destination itself, not generic words preceding "in <town>".
    clause = re.search(r"\bin\s+(?!stock\b)([^?.!,;]+)\s*[?.!]*$", message, re.I)
    if clause:
        message = clause[1]
    by_name = find_label(
        ((i, row["name"]) for i, row in enumerate(rows)), message, generic_words=location_words,
    )
    if by_name is not None:
        return [rows[by_name]]
    cities = {row["city"] for row in rows if row.get("city")}
    match = find_label(((city, city) for city in cities), message)
    return [row for row in rows if match and row.get("city") == match]


def lookup_product(conn, inventory, question):
    link = inventory.product or inventory.item
    tokens = sorted(set(words(question)) - GENERIC_WORDS)
    query = sql.SQL("""
        SELECT {key}, {name}
        FROM {table}
        WHERE regexp_split_to_array(lower({name}::text), '[^[:alnum:]]+') && %s::text[]
        LIMIT 101
    """).format(
        key=sql.Identifier(link.target_column),
        name=sql.Identifier(inventory.product_name),
        table=link.target.identifier(),
    )
    rows = conn.execute(query, (tokens,)).fetchall()
    if len(rows) <= 100:
        key = find_label(rows, question)
        if key is not None:
            return key
    raise UnresolvedInventory("Product could not be resolved")


def lookup_item(conn, inventory, product_key, question, require_bookable):
    descriptor_end = 1 + len(inventory.descriptors)
    columns = (inventory.item.target_column, *inventory.descriptors, *inventory.booking_permissions)
    lookup_column = inventory.product.column if inventory.product else inventory.item.target_column
    query = sql.SQL("SELECT {columns} FROM {table} WHERE {lookup} = %s").format(
        columns=sql.SQL(", ").join(map(sql.Identifier, columns)),
        table=inventory.item.target.identifier(),
        lookup=sql.Identifier(lookup_column),
    )
    if inventory.sellable:
        query += sql.SQL(" AND {} IS TRUE").format(sql.Identifier(inventory.sellable))
    rows = conn.execute(query + sql.SQL(" LIMIT 101"), (product_key,)).fetchall()
    if len(rows) > 100:
        raise UnresolvedInventory("Too many possible variants")
    # Resolve all matching attributes so that size and colour must agree on one row.
    for index in range(1, descriptor_end):
        matches = {
            row[index] for row in rows
            if row[index] is not None and phrase_in(row[index], question)
        }
        if matches:
            rows = [row for row in rows if row[index] in matches]
    if len(rows) != 1:
        raise UnresolvedInventory("Variant could not be resolved")
    permission_values = dict(zip(inventory.booking_permissions, rows[0][descriptor_end:]))
    permission = booking_state(permission_values, inventory.booking_permissions)
    if permission is False:
        raise NotBookable("The selected option cannot be booked.")
    if require_bookable and permission is not True:
        raise UnresolvedInventory("Booking eligibility could not be confirmed")
    return rows[0][0]


def lookup_stock(conn, inventory, item_key):
    city = (
        sql.Identifier("l", inventory.location_city)
        if inventory.location_city else sql.SQL("NULL")
    )
    query = sql.SQL("""
        SELECT {id}, {name}, {city}, {qty}
        FROM {stock} s JOIN {locations} l ON {id} = {store_ref}
        WHERE {item_ref} = %s
        LIMIT 101
    """).format(
        id=sql.Identifier("l", inventory.location.target_column),
        name=sql.Identifier("l", inventory.location_name),
        city=city,
        qty=sql.Identifier("s", inventory.quantity),
        stock=inventory.stock.identifier(),
        locations=inventory.location.target.identifier(),
        store_ref=sql.Identifier("s", inventory.location.column),
        item_ref=sql.Identifier("s", inventory.item.column),
    )
    rows = conn.execute(query, (item_key,)).fetchall()
    if len(rows) > 100 or len({row[0] for row in rows}) != len(rows):
        raise UnresolvedInventory("Location inventory is ambiguous")
    return rows


def quantity_label(row):
    return f"{row[1]} ({row[3]})"


def answer_inventory(conn, inventory, product_question, location_question, *, other_locations=False,
                     require_bookable=False):
    product_key = lookup_product(conn, inventory, product_question)
    item_key = lookup_item(conn, inventory, product_key, product_question, require_bookable)
    rows = lookup_stock(conn, inventory, item_key)
    location_key = find_label(((key, name) for key, name, _, _ in rows), location_question)
    if location_key is None:
        location_key = find_label(((key, city) for key, _, city, _ in rows if city), location_question)
    if location_key is None:
        raise UnresolvedInventory("Store or location could not be resolved")
    _, location, city, quantity = next(row for row in rows if row[0] == location_key)
    if not isinstance(quantity, int) or quantity < 0:
        raise UnresolvedInventory("Stock quantity is missing or unclear")

    available = sorted(
        (row for row in rows if row[0] != location_key and isinstance(row[3], int) and row[3] > 0),
        key=lambda row: (-row[3], row[1]),
    )
    if other_locations:
        confirmed_zero = sorted(row[1] for row in rows if row[3] == 0)
        if not available and not all(isinstance(row[3], int) and row[3] >= 0 for row in rows):
            raise UnresolvedInventory("Other locations have unconfirmed stock")
        answer = (
            "In stock at " + ", ".join(map(quantity_label, available)) + "."
            if available else "No other location with recorded stock has it in stock."
        )
        if confirmed_zero:
            answer += " Out of stock at " + ", ".join(confirmed_zero) + "."
        if len(answer) > 1000:
            raise UnresolvedInventory("The full list is too long for this reply")
        return answer
    if quantity > 0:
        return f"Yes. {location} has {quantity} in stock."
    answer = f"{location} is out of stock (0 available)."
    nearby = [row for row in available if city and row[2] == city]
    if nearby:
        answer += f" {nearby[0][1]} also serves {city} and has {nearby[0][3]} in stock."
    return answer
