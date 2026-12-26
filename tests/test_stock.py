import os
import unittest

from ekam.app import create_app


QUESTION = "Is the OrthoPlus mattress queen size available at Whitefield?"
FOLLOW_UP = "Which other stores have it?"


@unittest.skipUnless(os.getenv("EKAM_TEST_DB_URL"), "Set EKAM_TEST_DB_URL to the loaded practice database")
class StockIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.client = create_app().test_client()
        self.db_url = os.environ["EKAM_TEST_DB_URL"]
        self.source = self.connect()

    def connect(self):
        response = self.client.post("/connect", json={"db_url": self.db_url})
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()["source_id"]

    def chat(self, message, session="s04", source=None):
        response = self.client.post("/chat", json={
            "source_id": source or self.source,
            "session_id": session,
            "message": message,
        })
        self.assertEqual(response.status_code, 200, response.get_json())
        data = response.get_json()
        self.assertEqual(set(data), {"answer", "handoff"})
        self.assertIsInstance(data["handoff"], bool)
        self.assertIsInstance(data["answer"], str)
        self.assertLessEqual(len(data["answer"]), 1000)
        return data

    def test_stock_and_follow_up(self):
        response = self.chat(QUESTION)
        self.assertFalse(response["handoff"])
        self.assertIn("Whitefield is out of stock (0 available)", response["answer"])
        self.assertIn("Koramangala", response["answer"])
        self.assertIn("14 in stock", response["answer"])

        response = self.chat(FOLLOW_UP)
        self.assertFalse(response["handoff"])
        for detail in (
            "Andheri West (18)", "Koramangala (14)", "Anna Nagar (10)", "Jubilee Hills (8)",
            "Saket (8)", "Sector 29 (7)",
        ):
            self.assertIn(detail, response["answer"])
        self.assertIn("Out of stock at Grihasta Baner, Grihasta Whitefield", response["answer"])

    def test_follow_up_context_stays_with_source_and_session(self):
        self.assertFalse(self.chat(QUESTION)["handoff"])
        self.assertTrue(self.chat(FOLLOW_UP, session="different")["handoff"])
        self.assertTrue(self.chat(FOLLOW_UP, source=self.connect())["handoff"])

    def test_unresolved_product_hands_off(self):
        self.assertTrue(self.chat("Is the Quasar Soundbar available at Whitefield?")["handoff"])

    def test_rental_request_hands_off_when_only_stock_is_known(self):
        response = self.chat("Can I rent the OrthoPlus mattress queen size at Koramangala?")
        self.assertTrue(response["handoff"])


if __name__ == "__main__":
    unittest.main()
