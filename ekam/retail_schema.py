from dataclasses import dataclass, field

from psycopg import sql
from psycopg.rows import dict_row

from .database import ForeignKey, Schema, Table, booking_permissions, identifier_words, rental_period
from .inventory import Inventory, discover_inventory, words


PRODUCT = {
    "id": ("product_id", "item_id", "id"),
    "name": ("product_name", "item_name", "name", "title"),
    "category": ("category", "product_type", "item_type"),
    "material": ("material", "composition"),
    "status": ("status", "product_status", "lifecycle_status"),
    "warranty": ("warranty_months", "warranty_period_months"),
}
VARIANT = {
    "id": ("variant_id", "sku_id", "id"),
    "size": ("size", "item_size"),
    "colour": ("colour", "color", "finish"),
    "price": ("sale_price", "unit_price", "price", "selling_price"),
    "list_price": ("mrp", "list_price", "regular_price", "retail_price"),
    "sellable": ("is_sellable", "sellable", "is_active"),
    "currency": ("currency", "currency_code"),
}
LOCATION = {
    "name": ("store_name", "branch_name", "location_name", "outlet_name",
             "terminal_name", "station_name", "stop_name", "port_name",
             "facility_name", "site_name", "depot_name", "name"),
    "city": ("city", "town", "municipality"),
    "opens": ("opens_at", "opening_time", "open_time"),
    "closes": ("closes_at", "closing_time", "close_time"),
    "weekly_off": ("weekly_off", "closed_day", "weekly_closed_day"),
}
ORDER = {
    "id": ("order_id", "order_number", "purchase_id", "id"),
    "status": ("status", "order_status", "fulfillment_status"),
    "promised": ("promised_delivery", "estimated_delivery", "expected_delivery"),
    "delivered": ("delivered_on", "delivered_at", "delivery_date"),
    "pickup": ("pickup_at", "collection_at", "scheduled_pickup"),
}
LINE = {
    "quantity": ("qty", "quantity", "units"),
    "unit_price": ("unit_price", "price_each", "price"),
}
POLICY = {
    "key": ("policy_key", "policy_name", "topic", "key"),
    "text": ("policy_text", "policy_description", "body", "description"),
}
TEXT_TYPES = {"text", "character", "character varying", "USER-DEFINED"}
NUMBER_TYPES = {"smallint", "integer", "bigint", "numeric", "decimal", "real", "double precision"}
TEMPORAL_TYPES = {
    "date", "time without time zone", "time with time zone",
    "timestamp without time zone", "timestamp with time zone",
}
BOOKING_WORDS = {"booking", "bookings", "reservation", "reservations", "rental", "rentals", "hire"}
ORDER_WORDS = {"order", "orders", "purchase", "purchases"}


@dataclass
class Relation:
    table: Table
    fields: dict[str, str]
    permissions: dict[str, bool] = field(default_factory=dict)
    price_period: str | None = None
    kind: str | None = None

    def rows(self, conn, *, where=None, mentioned=None, between=None, limit=501):
        query = sql.SQL("SELECT {} FROM {}").format(
            sql.SQL(", ").join(
                sql.SQL("{} AS {}").format(sql.Identifier(column), sql.Identifier(field))
                for field, column in self.fields.items()
            ),
            self.table.identifier(),
        )
        params = []
        if where:
            field, value = where
            query += sql.SQL(" WHERE {} = %s").format(sql.Identifier(self.fields[field]))
            params.append(value)
        if mentioned:
            field, message = mentioned
            query += sql.SQL(" AND " if where else " WHERE ")
            # Match complete normalized labels before LIMIT, even for large catalogues.
            query += sql.SQL("""
                strpos(%s::text, ' ' || nullif(trim(regexp_replace(
                    lower({}::text), '[^[:alnum:]]+', ' ', 'g')), '') || ' ') > 0
            """).format(sql.Identifier(self.fields[field]))
            params.append(" " + " ".join(words(message)) + " ")
        if between:
            field, start, end = between
            query += sql.SQL(" AND " if where or mentioned else " WHERE ")
            query += sql.SQL("{} BETWEEN %s AND %s").format(sql.Identifier(self.fields[field]))
            params.extend((start, end))
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(query + sql.SQL(" LIMIT %s"), (*params, limit))
            return cur.fetchall()


def relation(schema, aliases, required, table=None, infer=None):
    matches = []
    for candidate in (table,) if table else schema.columns:
        available = schema.columns.get(candidate, ())
        fields = {
            field: column
            for field, names in aliases.items()
            if (column := next((name for name in names if name in available), None))
        }
        if infer:
            fields = {**infer(schema, candidate), **fields}
        if not set(required) <= fields.keys():
            continue
        score = 0
        for field, name in fields.items():
            preferred = aliases.get(field, ())
            score += len(preferred) - preferred.index(name) if name in preferred else 1
        matches.append((score, Relation(candidate, fields)))
    if not matches:
        return None
    best = max(score for score, _ in matches)
    leaders = [candidate for score, candidate in matches if score == best]
    return leaders[0] if len(leaders) == 1 else None


def unique_column(schema, table, types, matches):
    columns = [
        column for column, data_type in schema.types[table].items()
        if data_type in types and matches(column, set(identifier_words(column)))
    ]
    return columns[0] if len(columns) == 1 else None


def product_fields(schema, table):
    candidates = {
        "id": schema.primary_keys.get(table),
        "category": unique_column(schema, table, TEXT_TYPES,
                                  lambda _, words: bool(words & {"category", "class", "kind", "type", "family"})),
        "material": unique_column(schema, table, TEXT_TYPES,
                                  lambda _, words: bool(words & {"material", "materials", "composition", "construction"})),
        "status": unique_column(schema, table, TEXT_TYPES,
                                lambda _, words: bool(words & {"lifecycle", "availability", "listing"})
                                and bool(words & {"state", "status"})),
    }
    return {field: column for field, column in candidates.items() if column}


def variant_fields(schema, table):
    candidates = {
        "id": schema.primary_keys.get(table),
        "price": unique_column(schema, table, NUMBER_TYPES, lambda column, _: rental_period(column) is not None),
    }
    return {field: column for field, column in candidates.items() if column}


def order_kind(table):
    return "booking" if set(identifier_words(table.name)) & BOOKING_WORDS else "order"


def order_fields(schema, table):
    table_words = set(identifier_words(table.name))
    if not table_words & (BOOKING_WORDS | ORDER_WORDS):
        return {}
    candidates = {
        "id": schema.primary_keys.get(table),
        "status": unique_column(schema, table, TEXT_TYPES,
                                lambda _, words: bool(words & {"status", "state", "stage"})),
        "pickup": unique_column(schema, table, TEMPORAL_TYPES,
                                lambda _, words: bool(words & {"pickup", "collect", "collection"})),
        "party": unique_column(schema, table, {"integer", "smallint", "bigint"},
                               lambda _, w: bool(w & {"guest", "guests", "passenger", "passengers", "party",
                                                      "travellers", "travelers", "headcount"})
                               and bool(w & {"count", "size", "headcount", "passengers", "guests", "total"})
                               and not w & {"max", "maximum", "remaining", "limit"}),
    }
    return {field: column for field, column in candidates.items() if column}


def policy_fields(schema, table):
    if not set(identifier_words(table.name)) & {"policy", "policies", "terms", "conditions", "rules", "guidelines"}:
        return {}
    key = schema.primary_keys.get(table)
    if schema.types[table].get(key) not in TEXT_TYPES:
        key = None
    text = unique_column(schema, table, TEXT_TYPES, lambda column, _: column != key)
    if text is None:
        text = unique_column(schema, table, TEXT_TYPES, lambda column, words: column != key and bool(
            words & {"body", "text", "copy", "wording", "description", "content"}
        ))
    return {field: column for field, column in (("key", key), ("text", text)) if column}


def link_to(schema, source, target):
    if not source or not target:
        return None
    return next((key for key in schema.foreign_keys.get(source.table, ()) if key.target == target.table), None)


@dataclass
class RetailSchema:
    inventory: Inventory | None
    products: Relation | None
    variants: Relation | None
    locations: Relation | None
    orders: Relation | None
    lines: Relation | None
    policies: Relation | None
    order_location: ForeignKey | None


def discover_retail(schema: Schema):
    inventory = discover_inventory(schema)
    product_fk = inventory.product if inventory else None
    products = relation(
        schema, PRODUCT, ("id", "name", "category"), product_fk.target if product_fk else None, product_fields,
    )
    variants = None
    if products:
        candidates = []
        for table in schema.foreign_keys:
            variant = relation(schema, VARIANT, ("id", "price"), table, variant_fields)
            key = link_to(schema, variant, products)
            if key:
                variant.fields["product"] = key.column
                candidates.append((variant, key))
        if inventory:
            candidates = [(variant, key) for variant, key in candidates if variant.table == inventory.item.target]
        if len(candidates) == 1:
            variants, key = candidates[0]
            products.fields["id"] = key.target_column
            if inventory:
                variants.fields["id"] = inventory.item.target_column
            variants.price_period = rental_period(variants.fields["price"])
            variants.permissions = booking_permissions(schema.types[variants.table])
            variants.fields.update({column: column for column in variants.permissions})

    locations = relation(schema, LOCATION, ("name", "city"), inventory.location.target if inventory else None)
    if locations:
        if inventory:
            locations.fields["key"] = inventory.location.target_column
        for column, data_type in schema.types[locations.table].items():
            tokens = identifier_words(column)
            if data_type == "boolean" and len(tokens) > 1 and tokens[0] in {"has", "offers", "provides", "supports"}:
                locations.fields[f"feature:{' '.join(tokens[1:])}"] = column
    orders = relation(schema, ORDER, ("id", "status"), infer=order_fields)
    if orders:
        orders.kind = order_kind(orders.table)
    policies = relation(schema, POLICY, ("key", "text"), infer=policy_fields)
    order_location = link_to(schema, orders, locations)
    if order_location:
        orders.fields["location"] = order_location.column
        locations.fields["order_key"] = order_location.target_column
    lines = None
    if orders and variants:
        candidates = []
        for table in schema.foreign_keys:
            line = relation(schema, LINE, ("quantity", "unit_price"), table)
            order_key = link_to(schema, line, orders)
            item_key = link_to(schema, line, variants)
            if order_key and item_key:
                line.fields.update(order=order_key.column, variant=item_key.column)
                candidates.append(line)
        if len(candidates) == 1:
            lines = candidates[0]
    return RetailSchema(inventory, products, variants, locations, orders, lines, policies, order_location)
