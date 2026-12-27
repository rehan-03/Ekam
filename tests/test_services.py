import unittest
from datetime import date, time
from unittest.mock import Mock

from ekam.app import Conversation
from ekam.customer_chat import answer_customer
from ekam.database import ForeignKey, Schema, Table
from ekam.inventory import UnresolvedInventory, location_matches
from ekam.retail_schema import discover_retail
from ekam.service_schema import discover_services


def alternative_schema():
    site, item, price, zone, roster, job = (
        Table("operations", name) for name in ("yards", "goods", "tariffs", "zones", "runs", "jobs")
    )
    types = {
        site: {"uid": "integer", "site_name": "text", "municipality": "text"},
        item: {"sku": "text", "title": "text", "kerbsideAllowed": "boolean",
               "container": "text", "guidance": "text", "destination": "integer"},
        price: {"goods": "text", "yard": "integer", "price": "numeric", "ccy": "text", "unit": "text"},
        zone: {"uid": "integer", "label": "text"},
        roster: {"zone": "integer", "category": "text", "day": "text", "startsAt": "time without time zone",
                 "intervalWeeks": "integer", "upcomingDate": "date"},
        job: {"tracking": "text", "jobStage": "text", "returnDate": "date", "contact": "text"},
    }
    links = {
        item: [ForeignKey(item, "destination", site, "uid")],
        price: [ForeignKey(price, "goods", item, "sku"), ForeignKey(price, "yard", site, "uid")],
        roster: [ForeignKey(roster, "zone", zone, "uid")],
    }
    keys = {site: "uid", item: "sku", zone: "uid", job: "tracking"}
    return Schema({t: frozenset(cols) for t, cols in types.items()}, links, types, keys)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        schema = alternative_schema()
        self.retail = discover_retail(schema)
        self.services = discover_services(schema, self.retail.locations)
        self.session = Conversation()
        self.sites = [
            {"rate_key": 4, "name": "Park Recycling Yard", "city": "Coast"},
            {"rate_key": 8, "name": "Island Yard", "city": "Hilltop"},
        ]

    def ask(self, message):
        return answer_customer(None, self.retail, self.session, message, services=self.services)

    def test_recognizes_independent_keys_and_renamed_columns(self):
        s = self.services
        self.assertEqual(s.schedules.fields["weeks"], "intervalWeeks")
        self.assertEqual(s.schedules.fields["start"], "startsAt")
        self.assertEqual(s.areas.fields["key"], "uid")
        self.assertEqual(s.materials.fields["site"], "destination")
        self.assertEqual(s.materials.fields["accepted"], "kerbsideAllowed")
        self.assertEqual(s.sites.fields["destination"], "uid")
        self.assertEqual(s.charges.fields["material"], "goods")
        self.assertEqual(s.charges.fields["site"], "yard")
        self.assertEqual(s.requests.fields, {"key": "tracking", "status": "jobStage", "revisit": "returnDate"})

    def test_ambiguous_site_links_disable_rates(self):
        schema = alternative_schema()
        table = next(t for t in schema.types if t.name == "tariffs")
        site = self.retail.locations.table
        schema.foreign_keys[table].append(ForeignKey(table, "alternate", site, "uid"))
        self.assertIsNone(discover_services(schema, self.retail.locations).charges)

    def test_town_overrides_partial_name_but_not_conflicting_full_name(self):
        self.assertEqual(location_matches(self.sites, "Recycling yard in Hilltop?"), self.sites[1:])
        self.assertEqual(location_matches(self.sites, "Park Recycling Yard in Hilltop?"), [])
        self.assertEqual(location_matches(self.sites, "Recycling yard in Unknown?"), [])

    def test_comparison_requires_same_units_and_currency_and_keeps_ties(self):
        self.services.materials.rows = Mock(return_value=[{"name": "Timber", "rate_key": "T"}])
        self.services.sites.rows = Mock(return_value=self.sites)
        rate = {"currency": "EUR", "unit": "kg", "amount": 9}
        other = dict(rate, site=8)
        self.services.charges.rows = Mock(return_value=[dict(rate, site=4), other])
        question = "Which depot has the lowest fee for timber?"
        answer = self.ask(question)
        self.assertIn("Island Yard", answer)
        self.assertIn("Park Recycling Yard", answer)
        self.assertIn("EUR 9 per kg", answer)
        self.services.charges.rows.assert_called_once_with(None, where=("material", "T"), limit=501)
        for change in ({"unit": "load"}, {"currency": "CAD"}, {"amount": None}):
            other.update(rate, **change)
            with self.assertRaises(UnresolvedInventory):
                self.ask(question)

    def test_collection_context_does_not_cross_sessions_or_unknown_areas(self):
        self.services.areas.rows = Mock(return_value=[{"key": 42, "name": "Upper West"}])
        self.services.schedules.rows = Mock(return_value=[
            {"service": "Paper", "weeks": 3, "start": time(9, 15)},
            {"service": "Metal", "weeks": 2, "start": time(10, 15)},
        ])
        self.assertIn("every 3 weeks", self.ask("How often is paper collected in Upper West?"))
        self.assertIn("9:15 AM", self.ask("What time does it start?"))
        with self.assertRaises(UnresolvedInventory):
            self.ask("When is paper collected in the East?")
        self.session = Conversation()
        with self.assertRaises(UnresolvedInventory):
            self.ask("What time does pickup start?")

    def test_request_follow_up_reloads_record_and_requires_revisit_date(self):
        record = {"key": "ZX-90", "status": "Pending", "revisit": date(2028, 3, 21)}
        self.services.requests.rows = Mock(return_value=[record])
        self.assertIn("pending", self.ask("Status of job ZX-90?"))
        self.assertIn("21 Mar 2028", self.ask("When is the visit?"))
        record["revisit"] = None
        with self.assertRaises(UnresolvedInventory):
            self.ask("When will they return?")

    def test_eligibility_needs_explicit_boolean(self):
        material = {"name": "Batteries", "accepted": None, "instructions": "Keep dry."}
        self.services.materials.rows = Mock(return_value=[material])
        question = "Can batteries go in kerbside bins?"
        with self.assertRaises(UnresolvedInventory):
            self.ask(question)
        for flag, expected in ((False, "No."), (True, "Yes.")):
            material["accepted"] = flag
            self.assertTrue(self.ask(question).startswith(expected))


if __name__ == "__main__":
    unittest.main()
