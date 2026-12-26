from dataclasses import dataclass
from decimal import Decimal
from difflib import get_close_matches
import re

from .database import booking_state
from .inventory import words, UnresolvedInventory


BASE_COLOURS = {
    "white", "black", "blue", "red", "green", "brown", "grey", "gray", "yellow",
    "orange", "pink", "purple", "beige",
}
SIZE_REQUEST = re.compile(
    r"\b(?:\d+\s+(?:seaters?|doors?|tiers?)|(?:king|queen|single|double|twin)\s+size"
    r"|\d+\s*[x×]\s*\d+)\b",
    re.I,
)


def singular(token):
    if token.endswith(("ches", "shes", "sses")):
        return token[:-2]
    if token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    return token


def terms(text):
    return [singular(token) for token in words(text)] if text is not None else []


def phrase_in(value, message):
    phrase = " ".join(terms(value))
    return bool(phrase) and f" {phrase} " in f" {' '.join(terms(message))} "


def size_in(size, message):
    if phrase_in(size, message):
        return True
    tokens = terms(size)
    return bool(tokens and tokens[-1] in {"ft", "cm", "inch"} and
                phrase_in(" ".join(tokens[:-1]), message))


def active(product):
    return str(product.get("status", "")).casefold() not in {
        "discontinued", "inactive", "archived", "retired", "unlisted", "suspended",
    }


def sellable(row):
    return (
        row.get("sellable", True) is not False
        and row.get("booking_allowed") is not False
        and isinstance(row.get("price"), (int, float, Decimal))
    )


def find_category(products, message):
    categories = {row["category"] for row in products if row.get("category")}
    matches = [name for name in categories if phrase_in(name, message)]
    if not matches:
        single_word = {" ".join(terms(name)): name for name in categories if len(terms(name)) == 1}
        for token in terms(message):
            if len(token) >= 6:
                similar = get_close_matches(token, single_word, n=1, cutoff=0.84)
                if similar:
                    matches.append(single_word[similar[0]])
    return max(matches, key=lambda value: (len(terms(value)), len(value)), default=None)


def find_product(products, message, category):
    candidates = []
    for row in products:
        if category and row["category"] != category:
            continue
        category_words = set(terms(row["category"]))
        distinctive = " ".join(token for token in terms(row["name"]) if token not in category_words)
        if distinctive and phrase_in(distinctive, message):
            candidates.append((len(terms(distinctive)), row))
        elif phrase_in(row["name"], message):
            candidates.append((len(terms(row["name"])), row))
    if candidates:
        size = max(length for length, _ in candidates)
        matches = [row for length, row in candidates if size == length]
        if len(matches) == 1:
            return matches[0]
        raise UnresolvedInventory("Ambiguous product")
    return None


@dataclass
class CatalogSelection:
    products: list[dict]
    named: dict | None
    category: str | None
    variants: list[dict]
    alternatives: list[dict]
    requested_colour: bool

    def sellable(self):
        return [row for row in self.variants if sellable(row)]


def select_catalog(conn, schema, message, *, size_message=None):
    if not schema.products:
        raise UnresolvedInventory("Product catalog not recognized")
    products = schema.products.rows(conn)
    if len(products) >= 501:
        raise UnresolvedInventory("Product catalog selection is too broad")
    category = find_category(products, message)
    named = find_product(products, message, category)
    if not category and not named:
        raise UnresolvedInventory("No product or category found")
    selected = [named] if named else [
        row for row in products if row["category"] == category and active(row)
    ]
    materials = {
        row["material"] for row in selected if row.get("material") and phrase_in(row["material"], message)
    }
    if materials and not named:
        selected = [row for row in selected if row.get("material") in materials]
    if not schema.variants:
        return CatalogSelection(selected, named, category, [], [], False)

    product_index = {row["id"]: row for row in selected}
    if named:
        all_variants = schema.variants.rows(conn, where=("product", named["id"]))
    else:
        all_variants = schema.variants.rows(conn)
    if len(all_variants) >= 501:
        raise UnresolvedInventory("Variant selection is too broad")
    variants = [
        {
            **row, "product_row": product_index[row["product"]],
            "booking_allowed": booking_state(row, schema.variants.permissions),
            "price_period": schema.variants.price_period,
        }
        for row in all_variants if row["product"] in product_index
    ]
    size_query = size_message or message
    sizes = {row["size"] for row in variants if row.get("size") and size_in(row["size"], size_query)}
    if not sizes and (SIZE_REQUEST.search(size_query) or (size_message and size_message != message)):
        raise UnresolvedInventory("Requested size could not be resolved")
    base_colours = BASE_COLOURS.intersection(terms(message))
    colours = {row["colour"] for row in variants if row.get("colour") and phrase_in(row["colour"], message)}
    if not colours and base_colours:
        colours = {
            row["colour"] for row in variants
            if row.get("colour") and base_colours.intersection(terms(row["colour"]))
        }
    requested_colour = bool(colours or base_colours)
    sized = [row for row in variants if not sizes or row.get("size") in sizes]
    matched = [row for row in sized if not requested_colour or row.get("colour") in colours]
    return CatalogSelection(products if named else selected, named, category, matched, sized, requested_colour)


def money(value, currency=""):
    number = f"{value:,.2f}".rstrip("0").rstrip(".") if value % 1 else f"{int(value):,}"
    if currency in {"Rs", "INR", "₹"} and abs(value) >= 100_000:
        integer, point, fraction = number.partition(".")
        digits = integer.replace(",", "")
        head, tail = digits[:-3], digits[-3:]
        number = re.sub(r"(?<=\d)(?=(?:\d{2})+$)", ",", head) + "," + tail + point + fraction
    return f"{currency} {number}".strip()


def variant_name(row):
    name = row["product_row"]["name"]
    attributes = [row.get(key) for key in ("size", "colour")]
    return " ".join([name, *(str(value) for value in attributes if value)])


def variant_price(row, currency):
    amount = money(row["price"], currency)
    return f"{amount} per {row['price_period']}" if row.get("price_period") else amount


def catalogue_answer(selection, message, currency):
    named = selection.named
    if named and not active(named):
        similar = [
            row["name"] for row in selection.products
            if active(row) and row["category"] == named["category"]
            and named.get("material") and row.get("material") == named["material"]
        ]
        answer = f"{named['name']} has been discontinued."
        return answer + (" Similar options: " + ", ".join(sorted(similar)[:5]) + "." if similar else "")

    rows = sorted(selection.sellable(), key=lambda row: (row["price"], variant_name(row)))
    alternatives = sorted(
        (row for row in selection.alternatives if sellable(row)),
        key=lambda row: (row["price"], variant_name(row)),
    )
    if not rows:
        if selection.requested_colour and alternatives:
            options = "; ".join(f"{variant_name(row)} {variant_price(row, currency)}" for row in alternatives[:8])
            return f"No sellable match in the requested colour. Available options: {options}."
        raise UnresolvedInventory("No sellable match")

    budget = re.search(r"\b(under|below|less than|up to|at most)\s*(?:₹|rs\.?\s*|inr\s*)?([\d,]+(?:\.\d+)?)\s*(k\b)?", message, re.I)
    if budget:
        amount = Decimal(budget[2].replace(",", "")) * (1000 if budget[3] else 1)
        inclusive = budget[1].lower() in {"up to", "at most"}
        rows = [row for row in rows if row["price"] < amount or (inclusive and row["price"] == amount)]
        if not rows:
            return f"There are no matching sellable items within {money(amount, currency)}."
    if re.search(r"\b(cheapest|lowest.price|least expensive)\b", message, re.I):
        rows = rows[:1]

    count = re.search(r"\b(?:how much|price|total)\s+(?:for|of)\s+(\d+)\s+", message, re.I)
    if count:
        if len(rows) != 1 or int(count[1]) < 1:
            raise UnresolvedInventory("Quantity pricing needs one variant")
        price = rows[0]["price"]
        qty = int(count[1])
        return f"{qty} × {money(price, currency)} = {money(qty * price, currency)}."

    include_discounts = bool(named and re.search(r"\b(price|discount|cost)\b", message, re.I))
    formatted = []
    for row in rows[:8]:
        detail = f"{variant_name(row)} {variant_price(row, currency)}"
        if row["product_row"].get("material") and re.search(r"\boptions\b", message, re.I):
            detail += f" ({row['product_row']['material']})"
        if include_discounts:
            list_price = row.get("list_price")
            if list_price and list_price > row["price"]:
                difference = list_price - row["price"]
                percent = round(difference * 100 / list_price)
                detail += f" ({money(difference, currency)} off, {percent}% off MRP {money(list_price, currency)})"
            elif list_price == row["price"]:
                detail += " (no discount)"
        formatted.append(detail)
    summary = "; ".join(formatted)
    return summary + (f"; {len(rows) - len(formatted)} more matches." if len(rows) > len(formatted) else ".")
