"""Bounded relational planner. Only application code constructs SQL."""
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from difflib import SequenceMatcher
import re
from time import monotonic

from psycopg import sql

from .database import Table, identifier_words
from .display import date_label, time_label
from .language import NUMERALS
from .operations import words
from .retail_schema import TEXT_TYPES, TEMPORAL_TYPES, NUMBER_TYPES


class NoEvidence(ValueError):
    pass


PRIVATE = set("""
password passwd secret hash salt token credential credentials private auth keypair otp api ssn
phone mobile email mail contact dob birth card cvv bank account iban routing aadhaar passport
patient health diagnosis medical home ip addressline latitude longitude pin notes internal
""".split())
PERSON = set("customer client user guest resident member owner staff employee person subscriber buyer".split())
IDENTITY = set("name first last full address id number reference ref code identifier".split())
LABELS = set("title label name city district town area region location brand model type category code".split())
FOLLOW = re.compile(
    r"^(?:and|also|then|what about|how about)\b|\b(?:it|its|there|that|this|they|them|their|those|"
    r"my|i|we|still|remaining|left)\b", re.I)
CODE = re.compile(r"\b[a-z]{1,12}[-_]\d[\w-]*\b", re.I)
SUPPORTED = TEXT_TYPES | TEMPORAL_TYPES | NUMBER_TYPES | {"boolean"}
DATE = re.compile(r"\b(?:\d{4}-\d\d?-\d\d?|\d{1,2}\s+[a-z]{3,9}\s+\d{4})\b", re.I)
OP_NAMES = ("get", "true_list", "sum", "max", "min", "add", "count", "latest", "compare", "max_difference", "difference", "multiply", "divide",
            "percent", "scale", "scale_add", "remaining", "none")


@dataclass(frozen=True)
class Field:
    table: Table
    column: str
    kind: str

    @property
    def label(self):
        return " ".join(identifier_words(self.column))

    def sql(self):
        return sql.Identifier(self.table.schema, self.table.name, self.column)


def safe_field(table, name):
    tokens = set(identifier_words(name))
    context = set(identifier_words(table.name))
    if context <= (PERSON | {p + "s" for p in PERSON}) or (tokens | context) & PRIVATE:
        return False
    if tokens & PERSON and tokens & IDENTITY:
        return False
    if tokens & {"name", "address"} and (tokens & {"full", "first", "last", "personal"}
                                              or context & PERSON):
        return False
    return True


def normal(value):
    return " ".join(re.findall(r"\w+", value.casefold().replace("_", " ")))


def day_in(text):
    match = DATE.search(text)
    if match:
        for fmt in ("%Y-%m-%d", "%d %b %Y", "%d %B %Y"):
            try:
                return datetime.strptime(match[0], fmt).date()
            except ValueError:
                pass
        raise NoEvidence()
    return None


def quantity(question):
    text = CODE.sub("", DATE.sub("", question)).lower()
    quantities = [NUMERALS.get(x, int(x) if x.isdigit() else None)
                  for x in re.findall(r"\b\w+\b", text) if x in NUMERALS or x.isdigit()]
    if len(quantities) != 1 or not 0 < quantities[0] <= 100000:
        raise NoEvidence()
    return quantities[0]


def check_time(conn, end):
    left = int((end - monotonic()) * 1000)
    if left < 100:
        raise NoEvidence()
    conn.execute("SELECT set_config('statement_timeout', %s, true)", (str(min(2200, left)),))


def display(value):
    if isinstance(value, datetime):
        return f"{date_label(value)} at {time_label(value)}"
    if isinstance(value, date):
        return date_label(value)
    if isinstance(value, time):
        return time_label(value)
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, Decimal):
        return format(value.quantize(Decimal("0.01")), "f").rstrip("0").rstrip(".")
    if value is None or not str(value).strip() or re.search(r"@|https?://|\d{9,}|[*][*]|[\x60]", str(value)):
        raise NoEvidence()
    return " ".join(str(value).split())


class Catalogue:
    def __init__(self, schema):
        self.schema = schema
        self.fields = {}
        self.ambiguous = len({t.name for t in schema.types}) != len(schema.types)
        self.edges = defaultdict(list)
        self.labels = defaultdict(list)
        self.docs = {}
        for table, columns in sorted(schema.types.items(), key=lambda pair: (pair[0].schema, pair[0].name)):
            if not re.fullmatch(r"[a-zA-Z][\w ]{0,62}", table.name):
                continue
            for fk in schema.foreign_keys.get(table, []):
                self.edges[table].append((fk.target, fk))
                self.edges[fk.target].append((table, fk))
            key = schema.primary_keys.get(table)
            text = [c for c,t in columns.items() if t in TEXT_TYPES]
            doc = (len(columns) == 2 and len(text) == 2 and key in text
                   and all(safe_field(table, c) for c in text))
            for col, kind in sorted(columns.items()):
                if (kind not in SUPPORTED or not safe_field(table, col)
                        or not re.fullmatch(r"[a-zA-Z][\w ]{0,62}", col)):
                    continue
                field = Field(table, col, kind)
                if any(fk.column == col for fk in schema.foreign_keys.get(table, [])):
                    continue
                if doc:
                    if col == key:
                        self.docs[field] = Field(table, next(c for c in text if c != key), kind)
                    continue
                if kind in TEXT_TYPES and (col == key or set(identifier_words(col)) & LABELS):
                    self.labels[table].append(field)
                if col == key:
                    continue
                self.fields[table.name+"."+col] = field

    def joins(self, start, required):
        """Only follow unambiguous shortest FK paths. Never guess a join key."""
        connected = {start}
        joins = sql.SQL("")
        for target in required:
            if target in connected:
                continue
            queue = deque((t, []) for t in connected)
            paths = []
            while queue:
                node, path = queue.popleft()
                if node == target:
                    paths.append(path)
                    continue
                if len(path) >= 4 or (paths and len(path) >= len(paths[0])):
                    continue
                for dest, fk in self.edges[node]:
                    if dest not in connected and all(t != dest for t, _ in path):
                        queue.append((dest, path+[(dest, fk)]))
                if len(queue) > 100:
                    raise NoEvidence()
            if len(paths) != 1:
                raise NoEvidence()
            for table, fk in paths[0]:
                joins += sql.SQL(" JOIN {} ON {} = {}").format(
                    table.identifier(), sql.Identifier(fk.source.schema, fk.source.name, fk.column),
                    sql.Identifier(fk.target.schema, fk.target.name, fk.target_column))
                connected.add(table)
        return joins

    def match(self, conn, question, end):
        """Bind actual labels, including codes, without giving the LLM access to table contents."""
        text = " " + normal(question) + " "
        hits = []
        for table, cols in self.labels.items():
            if len(cols) > 12:
                raise NoEvidence()
            projections = sql.SQL(",").join(c.sql() for c in cols)
            check_time(conn, end)
            rows = conn.execute(sql.SQL("SELECT {} FROM {} LIMIT 501").format(
                projections, table.identifier())).fetchall()
            if len(rows) > 500:
                # Find exact labels in larger relations before applying a result limit.
                predicates = [sql.SQL("lower({}::text) = ANY(%s)").format(c.sql()) for c in cols]
                words = question.lower().strip("?.! ").split()
                phrases = [" ".join(words[i:j]) for i in range(len(words)) for j in range(i+1,min(i+7,len(words))+1)]
                check_time(conn, end)
                rows = conn.execute(sql.SQL("SELECT DISTINCT {} FROM {} WHERE {} LIMIT 501").format(
                    projections, table.identifier(), sql.SQL(" OR ").join(predicates)), [phrases]*len(cols)).fetchall()
                if len(rows) > 500:
                    raise NoEvidence()
            for row in rows:
                for field, value in zip(cols, row):
                    if not isinstance(value, str) or not 2 <= len(value) <= 100:
                        continue
                    term = normal(value)
                    if len(term) < 2 or term in {"and","the","for","can","how","you","what","is","do","at","in"}:
                        continue
                    if " "+term+" " in text:
                        hits.append((term, field, value))
                    elif len(term) >= 8 and not any(c.isdigit() for c in term):
                        parts = text.split()
                        size = len(term.split())
                        if any(SequenceMatcher(None, term, " ".join(parts[i:i+size])).ratio() >= .94
                               for i in range(len(parts)-size+1)):
                            hits.append((term, field, value))
        found = defaultdict(set)
        for term, field, value in sorted(set(hits), key=lambda hit: (hit[0],hit[1].table.name,hit[1].column)):
            if any(term != other and " "+term+" " in " "+other+" " for other, _, _ in hits):
                continue
            found[field].add(value)
        if any(code.casefold() not in {str(v).casefold() for vals in found.values() for v in vals}
               for code in CODE.findall(question)):
            raise NoEvidence()
        return found


    def relationships(self, fields, filters):
        tables = {self.fields[name].table for name in fields} | {f.table for f in filters}
        return [
            [fk.source.name, fk.column, fk.target.name, fk.target_column]
            for table in sorted(tables, key=lambda t: (t.schema, t.name))
            for fk in self.schema.foreign_keys.get(table, [])
            if fk.target in tables
        ]

    def plan_inputs(self, conn, question, previous, end, *, hosted=False):
        if self.ambiguous or not self.fields or len(self.fields) > 120 or len(self.labels) > 22 or len(self.docs) > 5:
            raise NoEvidence()
        filters = self.match(conn, question, end)
        context = None
        if not filters and previous and (hosted or FOLLOW.search(question)):
            filters = self.match(conn, previous, end)
            context = previous
        docs = {}
        for key, body in self.docs.items():
            check_time(conn, end)
            for (topic,) in conn.execute(sql.SQL("SELECT {} FROM {} ORDER BY 1 LIMIT 41").format(
                    key.sql(), key.table.identifier())):
                if isinstance(topic, str) and re.fullmatch(r"[\w /-]{2,55}", topic):
                    if "policy."+topic in docs:
                        raise NoEvidence()
                    docs["policy."+topic] = (key, body, topic)
        fields = [name for name, f in self.fields.items() if f not in filters]
        if filters and not hosted:
            # A parent label must not select an arbitrary individual child record.
            reachable = {f.table for f in filters}
            for _ in range(4):
                reachable |= {fk.target for t in reachable for fk in self.schema.foreign_keys.get(t, [])}
            if day_in(question):
                dated = {t for t, cols in self.schema.types.items() if "date" in cols.values()
                         and any(fk.target in reachable for fk in self.schema.foreign_keys.get(t, []))}
                reachable |= dated
                if len(dated) == 1 and re.search(r"\b(available|availability|free|vacant|left|any|how many)\b",
                                                question, re.I):
                    reachable = dated
            fields = [n for n in fields if self.fields[n].table in reachable]
            if not fields:
                raise NoEvidence()
        return filters, context, docs, fields

    def execute(self, conn, question, filters, docs, plan, end):
        op = plan["op"]
        names = plan["fields"]
        if op in ("policy", "policy_extra", "deadline"):
            return self.policy_operation(conn, question, filters, docs, plan, end)
        if (op not in OP_NAMES or op == "none" or not isinstance(names, list)
                or not 1 <= len(names) <= 4 or not all(isinstance(x, str) for x in names)):
            raise NoEvidence()
        if names[0] in docs and op == "get" and len(names) == 1:
            key, body, topic = docs[names[0]]
            check_time(conn, end)
            row = conn.execute(sql.SQL("SELECT {} FROM {} WHERE {}=%s LIMIT 1").format(
                body.sql(), key.table.identifier(), key.sql()), (topic,)).fetchone()
            if not row:
                raise NoEvidence()
            raw = display(row[0])
            common = {"what","which","when","does","that","there","this","where","will","can","how",
                      "much","many","please","could","have","with","your","for","the","are","you","any"}
            if not (words(question) - common) & words(raw+" "+topic):
                raise NoEvidence()
            return raw
        fields = []
        for name in names:
            options = [f for label, f in self.fields.items() if label == name or f.column == name]
            if len(options) != 1 or options[0] in filters:
                raise NoEvidence()
            fields.append(options[0])
        if len(set(fields)) != len(fields):
            raise NoEvidence()
        if "date_field" not in plan and op == "get" and any(f.kind == "boolean" for f in fields):
            if not any(words(question) & words(f.label) for f in fields if f.kind == "boolean"):
                raise NoEvidence()
        if "date_field" in plan:
            self.validate_hosted_operation(op, fields, question, filters)
        target = fields[0].table
        anchors = set(f.table for f in filters)
        conditions, args = [], []
        comparison = None
        for f, values in filters.items():
            if len(values) != 1:
                measures = [v for v in fields if v.kind in NUMBER_TYPES]
                if (comparison or len(values) != 2 or op not in ("get", "compare") or len(measures) != 1
                        or not re.search(r"\b(cheaper|difference|more|less|longer|shorter|heavier|lighter|faster|slower|higher|lower)\b",question,re.I)):
                    raise NoEvidence()
                comparison = f
                fields = measures
                target = fields[0].table
                conditions.append(sql.SQL("{} = ANY(%s)").format(f.sql()))
                args.append(list(values))
                continue
            conditions.append(sql.SQL("{} = %s").format(f.sql()))
            args.append(next(iter(values)))
        if op == "compare" and not comparison:
            raise NoEvidence()
        day = day_in(question) if "date_field" not in plan or plan["date_field"] else None
        if day:
            if len(DATE.findall(question)) != 1:
                raise NoEvidence()
            candidates = [f for f in self.fields.values() if f.table in anchors | {x.table for x in fields}
                          and f.kind == "date"]
            if "date_field" in plan:
                field = self.fields.get(plan["date_field"])
                if not field or field.kind not in TEMPORAL_TYPES or field.kind.startswith("time "):
                    raise NoEvidence()
            elif len(candidates) == 1:
                field = candidates[0]
            else:
                raise NoEvidence()
            conditions.append(sql.SQL("{}::date = %s").format(field.sql()))
            args.append(day)
        elif plan.get("date_field"):
            raise NoEvidence()
        labels = [f for f in self.labels[target] if f.column != self.schema.primary_keys.get(target)
                  and f not in fields and f not in filters]
        labels.sort(key=lambda f: not (set(identifier_words(f.column)) & {"name", "title", "label"}))
        projections = [f.sql() for f in fields]
        headings = [f.label for f in fields]
        order = sql.SQL("")
        if op == "true_list":
            if len(fields) != 1 or fields[0].kind != "boolean" or not labels:
                raise NoEvidence()
            conditions.append(sql.SQL("{} IS TRUE").format(fields[0].sql()))
            projections, headings = [labels[0].sql()], [labels[0].label]
        elif op == "max_difference":
            if not labels or len(fields) != 2 or fields[0].table != fields[1].table:
                raise NoEvidence()
            amount, _ = self.arithmetic("difference", fields, question)
            projections = [labels[0].sql(), amount[0]]
            headings = [labels[0].label, "remaining"]
            order = sql.SQL(" ORDER BY 2 DESC NULLS LAST")
        elif op in ("min", "max"):
            if not labels or len(fields) != 1 or fields[0].kind not in NUMBER_TYPES:
                raise NoEvidence()
            projections.insert(0, labels[0].sql())
            headings.insert(0, labels[0].label)
            direction = sql.SQL("DESC") if op == "max" else sql.SQL("ASC")
            order = sql.SQL(" ORDER BY 2 {} NULLS LAST").format(direction)
        elif not filters:
            raise NoEvidence()
        elif op == "latest":
            order = sql.SQL(" ORDER BY 1 DESC NULLS LAST")
        elif op == "count":
            projections, headings = [sql.SQL("count(*)")], ["count"]
        elif op in ("get", "compare"):
            if "date_field" not in plan and len(fields) == 1 and fields[0].kind == "boolean" and labels and (
                    re.search(r"\b(which|where|list)\b", question, re.I)):
                conditions.append(sql.SQL("{} IS TRUE").format(fields[0].sql()))
                projections, headings, op = [labels[0].sql()], [labels[0].label], "true_list"
        elif op == "sum" and len(fields) == 1 and fields[0].kind in NUMBER_TYPES:
            projections = [sql.SQL("CASE WHEN count(*)=count({0}) THEN sum({0}) END").format(fields[0].sql())]
            headings = ["total "+headings[0]]
        else:
            projections, headings = self.arithmetic(op, fields, question)
        if not conditions and op not in ("min","max","max_difference"):
            raise NoEvidence()
        required = [f.table for f in fields] + list(f.table for f in filters)
        if day:
            required.append(field.table)
        joins = self.joins(target, required)
        where = sql.SQL(" WHERE ") + sql.SQL(" AND ").join(conditions) if conditions else sql.SQL("")
        query = sql.SQL("SELECT {} FROM {}{}{}{} LIMIT 11").format(
            sql.SQL(", ").join(projections), target.identifier(), joins, where, order)
        if comparison:
            query = sql.SQL("SELECT {}, {} FROM {}{}{} LIMIT 3").format(
                comparison.sql(), fields[0].sql(), target.identifier(), joins, where)
        check_time(conn, end)
        rows = conn.execute(query, args).fetchall()
        if comparison:
            if len(rows) != 2 or rows[0][0] == rows[1][0] or any(r[1] is None for r in rows):
                raise NoEvidence()
            return f"Difference in {fields[0].label}: {display(abs(rows[0][1]-rows[1][1]))}."
        if op == "latest" and rows:
            if rows[0][0] is None or len(rows) > 1 and rows[0][0] == rows[1][0]:
                raise NoEvidence()
            rows = rows[:1]
        if op in ("min","max","max_difference") and rows:
            rows = [r for r in rows if r[1] == rows[0][1]]
        if not rows or len(rows) > 10 or (len(rows) > 1 and op not in ("true_list","min","max","max_difference")):
            raise NoEvidence()
        if op == "percent":
            if rows[0][0] is None or not 0 <= rows[0][0] <= 100:
                raise NoEvidence()
            return f"{display(rows[0][0])}%."
        if op == "remaining" and rows[0][0] is not None and rows[0][0] < 0:
            raise NoEvidence()
        return ". ".join(", ".join(f"{h.capitalize()}: {display(v)}" for h, v in zip(headings, row))
                         for row in rows) + "."

    def policy_operation(self, conn, question, filters, docs, plan, end):
        op, names = plan["op"], plan["fields"]
        if len(names) != (3 if op == "deadline" else 1) or names[-1] not in docs or plan.get("date_field"):
            raise NoEvidence()
        key, body, topic = docs[names[-1]]
        check_time(conn, end)
        row = conn.execute(sql.SQL("SELECT {} FROM {} WHERE {} = %s LIMIT 1").format(
            body.sql(), key.table.identifier(), key.sql()), (topic,)).fetchone()
        if not row:
            raise NoEvidence()
        text = display(row[0])
        generic = set("what which will when does that there this where with can how much many "
                      "please could have your for the are you any need must get about".split())
        if not (words(question) - generic) & words(text + " " + topic):
            raise NoEvidence()
        if op == "policy":
            if re.search(r"\b(exact|date and time)\b", question, re.I):
                raise NoEvidence()
            return text
        if op == "policy_extra":
            included = re.search(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b"
                                 r"[^.!?]{0,50}\bincluded\b", text, re.I)
            price = re.search(r"\b(?:each|per)\s+(?:extra|additional)\b[^.!?]{0,45}"
                              r"\b([A-Z]{3})\s+(\d+(?:\.\d+)?)\b", text)
            if not included or not price or not re.search(r"\b(extra|additional|total)\b", question, re.I):
                raise NoEvidence()
            initial = NUMERALS.get(included[1].lower())
            if initial is None:
                initial = int(included[1])
            return f"{price[1]} {display(max(0, quantity(question) - initial) * Decimal(price[2]))}."
        notice = re.findall(r"\b(\d+)\s+(hours?|days?|minutes?)\s+before\b", text, re.I)
        if len(notice) != 1 or not filters or not re.search(r"\bdeadline\b", question, re.I):
            raise NoEvidence()
        day, clock = (self.fields.get(name) for name in names[:2])
        if not day or day.kind != "date" or not clock or not clock.kind.startswith("time "):
            raise NoEvidence()
        conditions, args = [], []
        for field, values in filters.items():
            if len(values) != 1:
                raise NoEvidence()
            conditions.append(sql.SQL("{} = %s").format(field.sql()))
            args.append(next(iter(values)))
        joins = self.joins(day.table, [clock.table] + [f.table for f in filters])
        check_time(conn, end)
        rows = conn.execute(sql.SQL("SELECT {}, {} FROM {}{} WHERE {} LIMIT 2").format(
            day.sql(), clock.sql(), day.table.identifier(), joins, sql.SQL(" AND ").join(conditions)), args).fetchall()
        if len(rows) != 1 or None in rows[0]:
            raise NoEvidence()
        amount, unit = notice[0]
        result = datetime.combine(*rows[0]) - timedelta(**{unit.casefold().rstrip("s") + "s": int(amount)})
        return f"Deadline: {display(result)}."

    @staticmethod
    def validate_hosted_operation(op, fields, question, filters):
        if op == "latest" and (not fields[0].kind.startswith("timestamp")
                               or len({f.table for f in fields}) != 1
                               or not re.search(r"\b(last|latest|most recent)\b", question, re.I)):
            raise NoEvidence()
        if op == "count" and (len(fields) != 1 or not filters
                              or not re.search(r"\b(how many|number of|count)\b", question, re.I)):
            raise NoEvidence()
        if op == "percent":
            if len(fields) != 2 or fields[0].table != fields[1].table:
                raise NoEvidence()
            numerator, denominator = (words(f.column) for f in fields)
            if (numerator & {"paid", "received", "deposit", "settled"}
                    and (denominator & {"base","flat","unit","rate","deposit","paid","per"}
                         or not denominator & {"amount","total","billed","charged","due","gross","invoice"})):
                raise NoEvidence()
        if op == "get" and re.search(r"\b(what time|to the minute|exact time)\b", question, re.I):
            if not any(f.kind.startswith(("time ", "timestamp")) for f in fields):
                raise NoEvidence()

    @staticmethod
    def arithmetic(op, fields, question):
        if len(fields) == 2 and all(f.kind == "date" for f in fields) and op == "difference":
            return [sql.SQL("abs({} - {})").format(*(f.sql() for f in fields))], ["days"]
        if not all(f.kind in NUMBER_TYPES for f in fields):
            raise NoEvidence()
        currencies = {word for f in fields for word in identifier_words(f.column)
                      if word in {"usd","inr","gbp","eur","cad","aud","jpy","aed","nzd","sgd"}}
        if len(currencies) > 1:
            raise NoEvidence()
        templates = {
            "add": ("{0} + {1}", 2),
            "difference": ("{0} - {1}", 2), "multiply": ("{0} * {1}", 2),
            "divide": ("{0} / nullif({1},0)", 2), "percent": ("100 * {0} / nullif({1},0)", 2),
            "scale": ("{0} * {q}", 1), "scale_add": ("{0} * {q} + {1}", 2),
            "remaining": ("{0} - {1} - {q}", 2),
        }
        template, count = templates[op]
        if len(fields) != count:
            raise NoEvidence()
        q = quantity(question) if "{q}" in template else 1
        expr = sql.SQL(template).format(*(sql.SQL("{}::numeric").format(f.sql()) for f in fields),
                                        q=sql.Literal(q))
        unit = "%" if op == "percent" else " ".join(currencies).upper()
        heading = {"difference":"difference", "percent":"percentage", "remaining":"remaining"}.get(op,"result")
        return [expr], [(heading+" "+unit).strip()]
