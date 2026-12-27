import unittest
from datetime import date, datetime
from unittest.mock import Mock

from ekam.app import Conversation
from ekam.customer_chat import answer_customer
from ekam.database import ForeignKey, Schema, Table
from ekam.inventory import UnresolvedInventory
from ekam.record_schema import discover_records
from ekam.retail_schema import discover_retail


def arts_schema():
    studio, art, stock, session, contract = [
        Table("arts", name) for name in ("venues", "pieces", "editions", "classes", "agreements")
    ]
    types = {
        studio: {"code": "integer", "site_name": "text", "city": "text"},
        art: {"uid": "integer", "pieceTitle": "text", "artist": "text", "format": "text",
              "displayOnly": "boolean", "lendable": "boolean", "artist_phone": "text"},
        stock: {"piece": "integer", "venue": "integer", "availableUnits": "integer",
                "totalUnits": "integer", "rack": "text"},
        session: {"uid": "integer", "classLabel": "text", "startsOn": "timestamp without time zone",
                  "seatLimit": "integer", "enrolled": "integer", "venue": "integer"},
        contract: {"code": "text", "expiry": "date", "extensionsTaken": "integer",
                   "maxExtensions": "integer", "hasReservation": "boolean"},
    }
    links = {
        session: [ForeignKey(session, "venue", studio, "code")],
        stock: [ForeignKey(stock, "venue", studio, "code"), ForeignKey(stock, "piece", art, "uid")],
    }
    keys = {art: "uid", studio: "code", session: "uid", contract: "code"}
    return Schema({t: frozenset(cols) for t, cols in types.items()}, links, types, keys)


class RecordTests(unittest.TestCase):
    def setUp(self):
        self.schema = arts_schema()
        self.retail = discover_retail(self.schema)
        self.records = discover_records(self.schema, self.retail.locations)
        self.session = Conversation()
        self.item = {"key": 1, "name": "Amber Lines", "creator": "R. Nash",
                     "restricted": False, "allowed": True, "quantity_key": 1}
        self.records.items.rows = Mock(return_value=[self.item])
        self.records.sites.rows = Mock(return_value=[
            {"name": "Port Gallery", "city": "Vale", "quantity_key": 5},
            {"name": "East Gallery", "city": "Milton", "quantity_key": 6},
        ])
        self.records.quantities.rows = Mock(return_value=[
            {"site": 5, "available": 0, "total": 15}, {"site": 6, "available": 7, "total": 9},
        ])
        self.records.events.rows = Mock(return_value=[])

    def ask(self, message):
        return answer_customer(None, self.retail, self.session, message, records=self.records)

    def test_renamed_typed_roles_and_only_public_fields(self):
        self.assertEqual(self.records.items.fields["creator"], "artist")
        self.assertNotIn("artist_phone", self.records.items.fields.values())
        self.assertEqual(self.records.quantities.fields["available"], "availableUnits")
        self.assertEqual(self.records.quantities.fields["item"], "piece")
        self.assertEqual(self.records.events.fields["start"], "startsOn")
        self.assertEqual(self.records.terms.fields["maximum"], "maxExtensions")
        self.assertIn("R. Nash", self.ask("Who is the artist of Amber Lines?"))

    def test_ambiguous_columns_and_links_are_unresolved(self):
        art, stock = self.records.items.table, self.records.quantities.table
        self.schema.foreign_keys[stock].append(ForeignKey(stock, "other", art, "uid"))
        self.assertIsNone(discover_records(self.schema, self.retail.locations).quantities)
        self.schema.types[art]["otherArtist"] = "text"
        self.assertIsNone(discover_records(self.schema, self.retail.locations).items)

    def test_inventory_context_refetches_and_is_session_scoped(self):
        self.assertIn("0 available", self.ask("Is Amber Lines available at Port Gallery?"))
        self.records.quantities.rows.return_value[1]["available"] = 3
        question = "Which other branches have it?"
        self.assertIn("East Gallery has 3 available", self.ask(question))
        self.session = Conversation()
        self.records.items.rows.return_value = []
        with self.assertRaises(UnresolvedInventory):
            self.ask(question)

    def test_stock_does_not_override_restrictions(self):
        self.item.update(restricted=True, allowed=False)
        self.assertIn("No.", self.ask("Can I borrow Amber Lines from East Gallery?"))
        self.item.update(allowed=True)
        with self.assertRaises(UnresolvedInventory):
            self.ask("Can I borrow Amber Lines from East Gallery?")
        self.item.update(restricted=None)
        with self.assertRaises(UnresolvedInventory):
            self.ask("Can I borrow Amber Lines from East Gallery?")

    def test_event_capacity_and_invalid_counts(self):
        event = {"key": 72, "name": "Clay Basics", "start": datetime(2028, 4, 8, 17),
                 "maximum": 8, "used": 8}
        self.records.events.rows.return_value = [event]
        self.assertIn("8 Apr 2028", self.ask("When is Clay Basics?"))
        self.records.events.rows.side_effect = [[], [event], [event]]
        self.assertIn("0 places", self.ask("Any spaces left for it?"))
        event["used"] = 12
        with self.assertRaises(UnresolvedInventory):
            self.ask("How many seats are left for Clay Basics?")

    def test_renewals_use_live_balances_and_documented_restrictions(self):
        record = {"key": "AR-35", "due": date(2029, 6, 19), "maximum": 5, "used": 2, "hold": False}
        self.records.terms.rows = Mock(return_value=[record])
        self.assertIn("19 Jun 2029", self.ask("When does contract AR-35 expire?"))
        self.assertIn("3 renewals", self.ask("How many extensions does it have?"))
        record["hold"] = True
        with self.assertRaises(UnresolvedInventory):
            self.ask("Can I renew contract AR-35?")
        self.retail.policies = Mock()
        self.retail.policies.rows.return_value = [{"key": "Renewal", "text": "A reservation prevents renewal."}]
        self.assertIn("No.", self.ask("Can I renew contract AR-35?"))

    def test_site_aggregation_rejects_duplicate_rows(self):
        question = "How many copies of Amber Lines are off the shelf across all sites?"
        self.assertIn("17 copies", self.ask(question))
        self.records.quantities.rows.return_value.append({"site": 6, "available": 7, "total": 9})
        with self.assertRaises(UnresolvedInventory):
            self.ask(question)

    def test_scenario_is_read_only_and_never_reports_negative_seats(self):
        event = {"key": 3, "name": "Sculpture", "maximum": 25, "used": 12}
        self.records.events.rows.return_value = [event]
        self.assertIn("8 places", self.ask("If five of us register for Sculpture, how many seats remain?"))
        self.assertIn("Only 13", self.ask("After 16 people register for Sculpture, how many seats remain?"))
        self.assertEqual(event["used"], 12)

    def test_event_difference_is_independent_of_row_order(self):
        first = {"key": 3, "name": "Sculpture", "maximum": 25, "used": 12}
        second = {"key": 4, "name": "Sketching", "maximum": 19, "used": 11}
        for rows in ([first, second], [second, first]):
            self.records.events.rows.return_value = rows
            self.assertIn("Sculpture has 5 more", self.ask("Compare seats for Sketching and Sculpture."))


if __name__ == "__main__":
    unittest.main()
