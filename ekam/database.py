from contextlib import contextmanager
from dataclasses import dataclass
import re

import psycopg
from psycopg import sql

from .postgres_target import public_conninfo


@dataclass(frozen=True)
class Table:
    schema: str
    name: str

    def identifier(self):
        return sql.Identifier(self.schema, self.name)


@dataclass(frozen=True)
class ForeignKey:
    source: Table
    column: str
    target: Table
    target_column: str


@dataclass
class Schema:
    columns: dict[Table, frozenset[str]]
    foreign_keys: dict[Table, list[ForeignKey]]
    types: dict[Table, dict[str, str]]
    primary_keys: dict[Table, str]


def identifier_words(identifier):
    separated = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", identifier)
    return re.findall(r"[a-z0-9]+", separated.casefold())


def rental_period(column):
    words = set(identifier_words(column))
    periods = {
        "day": {"day", "daily"}, "hour": {"hour", "hourly"}, "week": {"week", "weekly"},
        "night": {"night", "nightly"}, "month": {"month", "monthly"},
    }
    if words & {"rate", "price", "fee", "cost", "charge"}:
        matches = [period for period, labels in periods.items() if words & labels]
        if len(matches) == 1:
            return matches[0]
    return None


def booking_permissions(columns):
    permissions = {}
    for column, data_type in columns.items():
        if data_type != "boolean":
            continue
        words = set(identifier_words(column))
        if words & {"unbookable", "unrentable", "unreservable", "unhireable"}:
            permissions[column] = False
        elif words & {"bookable", "rentable", "reservable", "hireable"}:
            permissions[column] = not bool(words & {"not", "non"})
        elif words & {"book", "booking", "rent", "rental", "reserve", "reservation", "hire"}:
            if words & {"blocked", "disabled", "prohibited", "denied"}:
                permissions[column] = False
            elif words & {"allow", "allowed", "enabled", "permitted", "can"}:
                permissions[column] = True
    return permissions


def booking_state(values, permissions):
    unknown = False
    for column, expected in permissions.items():
        value = values.get(column)
        if not isinstance(value, bool):
            unknown = True
        elif value != expected:
            return False
    return None if unknown or not permissions else True


@contextmanager
def read_database(db_url, *, public_only=False):
    conninfo = public_conninfo(db_url) if public_only else db_url
    with psycopg.connect(conninfo, connect_timeout=5, application_name="ekam") as conn:
        conn.read_only = True
        conn.execute("SET LOCAL statement_timeout = '6000ms'")
        yield conn


def discover_schema(conn):
    types = {}
    for schema, table, column, data_type in conn.execute("""
        SELECT c.table_schema, c.table_name, c.column_name, c.data_type
        FROM information_schema.columns c
        JOIN information_schema.tables t
          USING (table_catalog, table_schema, table_name)
        WHERE c.table_schema NOT IN ('pg_catalog', 'information_schema')
          AND t.table_type IN ('BASE TABLE', 'FOREIGN', 'VIEW')
          AND has_table_privilege(
              format('%I.%I', c.table_schema, c.table_name), 'SELECT'
          )
    """):
        types.setdefault(Table(schema, table), {})[column] = data_type

    foreign_keys = {}
    for source_schema, source_name, column, target_schema, target_name, target_column in conn.execute("""
        SELECT sn.nspname, st.relname, sc.attname, tn.nspname, tt.relname, tc.attname
        FROM pg_constraint fk
        JOIN pg_class st ON st.oid = fk.conrelid
        JOIN pg_namespace sn ON sn.oid = st.relnamespace
        JOIN pg_class tt ON tt.oid = fk.confrelid
        JOIN pg_namespace tn ON tn.oid = tt.relnamespace
        JOIN pg_attribute sc ON sc.attrelid = st.oid AND sc.attnum = fk.conkey[1]
        JOIN pg_attribute tc ON tc.attrelid = tt.oid AND tc.attnum = fk.confkey[1]
        WHERE fk.contype = 'f' AND cardinality(fk.conkey) = 1
        ORDER BY sn.nspname, st.relname, sc.attname
    """):
        source = Table(source_schema, source_name)
        target = Table(target_schema, target_name)
        if column in types.get(source, ()) and target_column in types.get(target, ()):
            foreign_keys.setdefault(source, []).append(
                ForeignKey(source, column, target, target_column)
            )
    primary_keys = {}
    for schema, name, column in conn.execute("""
        SELECT n.nspname, t.relname, a.attname
        FROM pg_constraint pk
        JOIN pg_class t ON t.oid = pk.conrelid
        JOIN pg_namespace n ON n.oid = t.relnamespace
        JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = pk.conkey[1]
        WHERE pk.contype = 'p' AND cardinality(pk.conkey) = 1
    """):
        table = Table(schema, name)
        if column in types.get(table, ()):
            primary_keys[table] = column
    return Schema({table: frozenset(names) for table, names in types.items()}, foreign_keys, types, primary_keys)
