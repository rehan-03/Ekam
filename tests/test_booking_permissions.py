import unittest

from ekam.database import booking_permissions, booking_state


class BookingPermissionTests(unittest.TestCase):
    def setUp(self):
        self.permissions = booking_permissions({
            "can_reserve": "boolean",
            "reservationDisabled": "boolean",
            "quantity_in_stock": "integer",
            "reservation_status": "text",
        })

    def test_requires_booking_flags_with_their_correct_polarity(self):
        self.assertEqual(self.permissions, {"can_reserve": True, "reservationDisabled": False})
        self.assertIs(booking_state({"can_reserve": True, "reservationDisabled": False}, self.permissions), True)

    def test_a_denying_flag_overrides_other_values(self):
        self.assertIs(booking_state({"can_reserve": True, "reservationDisabled": True}, self.permissions), False)
        self.assertIs(booking_state({"can_reserve": False, "reservationDisabled": None}, self.permissions), False)

    def test_inventory_does_not_establish_booking_permission(self):
        self.assertIsNone(booking_state({"quantity_in_stock": 9}, {}))
        self.assertIsNone(booking_state({"can_reserve": True, "reservationDisabled": None}, self.permissions))


if __name__ == "__main__":
    unittest.main()
