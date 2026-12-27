"""Shared primitives for constrained, read-only record lookups."""

from .inventory import UnresolvedInventory
from .retail_schema import Relation, unique_column


DATES = {"date", "timestamp with time zone", "timestamp without time zone"}
LABEL = {"name", "label", "title"}


def unique(options):
    return options[0] if len(options) == 1 else None


def role(schema, table, types, *groups, avoid=()):
    """Require a token from every group. Never break ties by column order."""
    def matches(_, tokens):
        return not tokens.intersection(avoid) and all(tokens & group for group in groups)

    return unique_column(schema, table, types, matches)


def project(table, **fields):
    return Relation(table, {role: name for role, name in fields.items() if name})


def reference(schema, table, target):
    if target:
        return unique([fk for fk in schema.foreign_keys.get(table, ()) if fk.target == target.table])


def one(rows):
    if len(rows) != 1:
        raise UnresolvedInventory("Expected one matching record")
    return rows[0]


def bounded(relation, conn, where=None):
    if not relation:
        raise UnresolvedInventory("Missing relation")
    rows = relation.rows(conn, where=where, limit=501)
    if len(rows) > 500:
        raise UnresolvedInventory("Incomplete result set")
    return rows
