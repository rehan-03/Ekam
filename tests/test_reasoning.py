import unittest
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

from ekam.customer_chat import store_answer
from ekam.inventory import UnresolvedInventory
from ekam.transit_chat import fare_answer, cancellation_deadline


class FareTests(unittest.TestCase):
    def setUp(self):
        self.fares = Mock()
        self.adult = dict(amount=Decimal("8.40"), currency="EUR", passenger="Adult", tier="Flex")
        self.child = dict(self.adult, amount=Decimal("3.15"), passenger="Child")
        self.fares.rows.return_value = [self.adult, self.child]

    def ask(self, question):
        return fare_answer(None, SimpleNamespace(fares=self.fares), {"fare_key": "Q"},
                           "Forest", "Lake", question)

    def test_group_totals_require_matching_categories_and_currency(self):
        self.assertIn("EUR 29.4", self.ask("Total Flex fare for 2 adults and four children?"))
        with self.assertRaises(UnresolvedInventory):
            self.ask("Total Flex fare for 2 adults and one senior?")
        self.child["currency"] = "CAD"
        with self.assertRaises(UnresolvedInventory):
            self.ask("Total Flex fare for 2 adults and four children?")

    def test_fare_difference_is_per_person(self):
        self.fares.rows.return_value.append(dict(self.adult, amount=Decimal("6.15"), tier="Saver"))
        self.assertIn("EUR 2.25", self.ask("What is the adult fare difference between Saver and Flex?"))

    def test_operator_defined_group_and_unknown_supplement(self):
        self.fares.rows.return_value = [dict(self.adult, passenger="Apprentice")]
        self.assertIn("EUR 25.2", self.ask("Total Flex fare for three apprentices?"))
        with self.assertRaises(UnresolvedInventory):
            self.ask("Total Flex fare for three apprentices and two bikes?")

    def test_deadline_rolls_back_to_previous_day(self):
        rules = Mock()
        rule = {"key": "cancellation", "text": "Cancel free of charge at least 90 minutes before departure."}
        rules.rows.return_value = [rule]
        departure = datetime(2028, 1, 1, 0, 20)
        answer = cancellation_deadline(None, rules, departure)
        self.assertIn("31 Dec 2027", answer)
        self.assertIn("10:50 PM", answer)
        rule["text"] += " Except group tickets."
        with self.assertRaises(UnresolvedInventory):
            cancellation_deadline(None, rules, departure)


class SiteTests(unittest.TestCase):
    def setUp(self):
        sites = Mock()
        sites.fields = {"feature:wheelchair access": "provides_wheelchair_access"}
        sites.rows.return_value = [
            {"name": "Harbour Station", "city": "Norwich", "feature:wheelchair access": False},
            {"name": "Green Station", "city": "Norwich", "feature:wheelchair access": True},
        ]
        self.schema = SimpleNamespace(locations=sites)

    def test_unrecorded_amenities_cannot_be_inferred_from_location(self):
        for message in ("Does Harbour Station have showers?", "Can I hire bicycles at Green Station?"):
            with self.assertRaises(UnresolvedInventory):
                store_answer(None, self.schema, message)

    def test_feature_is_scoped_to_requested_station(self):
        result = store_answer(None, self.schema, "Does Harbour Station have wheelchair access?")
        self.assertIn("does not have", result)
        self.assertNotIn("Green Station", result)
        self.assertIn("Green Station", store_answer(None, self.schema, "Which stations have wheelchair access?"))
