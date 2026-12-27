"""Reusable quantities and intent vocabulary, independent of entity names."""

import re

from .catalog import terms
from .inventory import UnresolvedInventory


NUMERALS = {name: n for n, name in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split()
)}
COUNT_WORD = r"(?:\d{1,5}|" + "|".join(NUMERALS) + ")"


def count_value(token):
    value = int(token) if token.isdecimal() else NUMERALS.get(token.casefold())
    if value is None or value <= 0:
        raise UnresolvedInventory("Invalid group size")
    return value


def feature_terms(text):
    aliases = {"demonstration": "demo", "space": "area", "room": "area", "place": "area"}
    return {aliases.get(word, word) for word in terms(text) if word not in {"to", "for", "a", "the", "of"}}


def asks_for_feature(label, message):
    features = feature_terms(label)
    return bool(features) and features <= feature_terms(message)


def asks_for_location(message):
    # A mention of a site does not establish an unrecorded amenity or service.
    return re.search(
        r"\b(?:is there|are there|do (?:you|u) have|have you got|which|what|where)\b"
        r".{0,45}\b(?:stores?|branch(?:es)?|depots?|outlets?|terminals?|stations?|"
        r"pickup (?:points?|locations?)|stops?|ports?|docks?)\b\s+(?:in|near|at|serve|serves|serving|for)\b"
        r"|\bwhere (?:is|are|can i find)\b.*\b(?:store|branch|depot|station|terminal|outlet)\b\s*[?.!]*$",
        message, re.I,
    )
