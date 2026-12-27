import os
import unittest
from uuid import uuid4
from datetime import date
from decimal import Decimal

import psycopg

from ekam.app import Conversation
from ekam.calculation_schema import Measure, discover_calculations
from ekam.calculations import aggregate, date_range, number, select_measure
from ekam.customer_chat import answer_customer
from ekam.database import discover_schema
from ekam.inventory import UnresolvedInventory
from ekam.retail_schema import discover_retail


class CalculationTests(unittest.TestCase):
    def test_identifiers_are_not_dates(self):
        self.assertIsNone(date_range("How much can BX-2028 carry?"))
        self.assertIsNone(date_range("How much can depot #2100 carry?"))
        expected = date(2028, 2, 28), date(2028, 2, 29)
        self.assertEqual(date_range("BX-2028 from 28 through 29 Feb 2028"), expected)
        self.assertEqual(date_range("between 2028-02-28 and 2028-02-29"), expected)

    def test_rejects_invalid_or_ambiguous_intervals(self):
        for question in ("29 February 2027", "9 to 3 June 2026", "2026-01-01 through 2028-01-01",
                         "1 May 2026 or 3 May 2026", "yesterday"):
            with self.subTest(question=question), self.assertRaises(UnresolvedInventory):
                date_range(question)

    def test_aggregation_uses_decimal_values(self):
        values = [number(v) for v in (0.1, 0.2, 0.6)]
        for operation, expected in (("sum", "0.9"), ("average", "0.3"), ("min", "0.1"), ("highest", "0.6")):
            self.assertEqual(aggregate(values, operation)[0], Decimal(expected))
        for invalid in (None, -10, float("nan"), float("inf")):
            with self.assertRaises(UnresolvedInventory):
                number(invalid)

    def test_ambiguous_or_incompatible_units(self):
        fields = [Measure("a", "payload", "kg"), Measure("b", "payload", "tonnes")]
        self.assertEqual(select_measure(fields, "payload in kg"), fields[0])
        self.assertIsNone(select_measure(fields, "payload in km"))
        with self.assertRaises(UnresolvedInventory):
            select_measure(fields, "payload")


@unittest.skipUnless(os.getenv("EKAM_CALC_TEST_DB_URL"), "Requires a dedicated test database allowing CREATE SCHEMA")
class DistributionTests(unittest.TestCase):
    """Exercise real discovery in a scratch schema rolled back with the transaction."""

    @classmethod
    def setUpClass(cls):
        cls.conn = psycopg.connect(os.environ["EKAM_CALC_TEST_DB_URL"])
        cls.addClassCleanup(cls.conn.close)
        cls.addClassCleanup(cls.conn.rollback)
        namespace = psycopg.sql.Identifier("test_" + uuid4().hex)
        cls.conn.execute(psycopg.sql.SQL("CREATE SCHEMA {}").format(namespace))
        cls.conn.execute(psycopg.sql.SQL("SET LOCAL search_path TO {}").format(namespace))
        cls.conn.execute("""
            CREATE TABLE contracts (
                uid int PRIMARY KEY, title text, ccy text, dispatch_price_per_kg numeric
            );
            CREATE TABLE depots (
                tag text PRIMARY KEY, agreement int REFERENCES contracts, payload_kg int
            );
            CREATE TABLE vehicles (code int PRIMARY KEY, payload_kg int);
            INSERT INTO vehicles VALUES (2100, 875);
            CREATE TABLE batches (
                origin text REFERENCES depots, batch_date date, packed_kg numeric,
                dispatched_kg numeric, distance_km numeric
            );
            CREATE TABLE receivables (
                code text PRIMARY KEY, due_date date, gross_total numeric, settled numeric, currency text
            );
            CREATE TABLE rules (topic text PRIMARY KEY, body text);
            INSERT INTO contracts VALUES (1, 'Priority', 'EUR', 0.125), (2, 'Economy', 'EUR', 0.07);
            INSERT INTO depots VALUES ('BX-2028', 1, 240), ('BX-2044', 2, 180);
            INSERT INTO batches VALUES
              ('BX-2028', '2028-02-27', 900, 500, 12),
              ('BX-2028', '2028-02-28', 20, 10.2, 50),
              ('BX-2028', '2028-02-29', 22, 12.2, 40),
              ('BX-2028', '2028-03-01', 17, NULL, 2),
              ('BX-2044', '2028-02-28', 120, 110, 82),
              ('BX-2044', '2028-02-29', 10, 5, 7),
              ('BX-2044', '2028-02-29', 10, 5, 7);
            INSERT INTO receivables VALUES ('AC-88','2028-03-09',100,31.75,'EUR');
            INSERT INTO rules VALUES ('dispatch charge',
              'Daily dispatch charge equals dispatched kg times the unit price, rounded to the nearest cent.');
        """)
        schema = discover_schema(cls.conn)
        cls.retail = discover_retail(schema)
        cls.engine = discover_calculations(schema)

    def setUp(self):
        self.session = Conversation()

    def ask(self, text):
        return answer_customer(self.conn, self.retail, self.session, text, calculations=self.engine)

    def test_typed_attributes_and_scoped_aggregation(self):
        self.assertIn("240 kg", self.ask("What is the payload of BX-2028?"))
        self.assertIn("875 kg", self.ask("What is the payload of vehicle #2100?"))
        self.assertIn("42 kg", self.ask("Total packed by BX-2028 from 28 to 29 Feb 2028?"))
        self.assertIn("21 kg", self.ask("Average packed by BX-2028 from 2028-02-28 to 2028-02-29?"))
        self.assertIn("9.8 kg", self.ask("Packed minus dispatched by BX-2028 on 28 February 2028?"))

    def test_linked_rate_and_daily_rounding(self):
        self.assertIn("Priority", self.ask("Which plan and dispatch rate does BX-2028 have?"))
        self.assertIn("EUR 2.81", self.ask("What was its dispatch charge from 28 to 29 February 2028?"))

    def test_due_and_balance(self):
        self.assertIn("9 Mar 2028", self.ask("When is bill AC-88 due?"))
        self.assertIn("EUR 68.25", self.ask("What balance is left on it?"))

    def test_percentages_have_explicit_bases(self):
        self.assertIn("31.75%", self.ask("What percentage of bill AC-88 has been paid?"))
        self.assertIn("68.25%", self.ask("What percentage of it is unpaid?"))

    def test_compare_distinct_records_for_the_same_day(self):
        answer = self.ask("Compare packed kg for BX-2044 and BX-2028 on 28 Feb 2028.")
        self.assertIn("BX-2044 had 100 kg more than BX-2028", answer)
        with self.assertRaises(UnresolvedInventory):
            self.ask("Compare packed kg for BX-2044 and BX-2028 on 29 Feb 2028.")

    def test_repeated_letter_correction_requires_a_known_metric(self):
        self.assertIn("10.2 kg", self.ask("How much was dispatcched by BX-2028 on 2028-02-28?"))
        with self.assertRaises(UnresolvedInventory):
            self.ask("How much was recycled by BX-2028 on 2028-02-28?")

    def test_missing_duplicate_null_or_incompatible_data(self):
        for text in ("Packed by BX-2028 from 26 to 28 February 2028?",
                     "Packed by BX-2044 on 2028-02-29?",
                     "Dispatched by BX-2028 on 2028-03-01?",
                     "Packed minus distance by BX-2028 on 2028-02-28?",
                     "What dispatch credit did BX-2028 earn on 2028-02-28?"):
            with self.subTest(text=text), self.assertRaises(UnresolvedInventory):
                self.ask(text)

    def test_follow_up_isolation(self):
        self.ask("Packed by BX-2028 on 28 February 2028?")
        self.assertIn("10.2 kg", self.ask("How much of that was dispatched?"))
        self.session = Conversation()
        with self.assertRaises(UnresolvedInventory):
            self.ask("How much of that was dispatched?")
