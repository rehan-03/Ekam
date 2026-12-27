import unittest

from ekam.database import ForeignKey, Schema, Table
from ekam.inventory import location_matches
from ekam.retail_schema import discover_retail
from ekam.transit_schema import discover_transit


class TransitSchemaTests(unittest.TestCase):
    def test_location_matching_requires_more_than_a_generic_label(self):
        locations = [{"name": "Parkway Station", "city": "North City"}]
        self.assertEqual(location_matches(locations, "Ghost Station"), [])
        self.assertEqual(location_matches(locations, "Parkway"), locations)

    def test_discovers_renamed_transport_relations_from_keys_and_types(self):
        platform = Table("rail", "platforms")
        leg = Table("rail", "segments")
        run = Table("rail", "timetable")
        tariff = Table("rail", "tariffs")
        types = {
            platform: {"platform_id": "integer", "station_name": "text", "town": "text"},
            leg: {"leg_id": "integer", "origin_id": "integer", "destination_id": "integer",
                  "journey_minutes": "integer"},
            run: {"run_id": "text", "segment_fk": "integer", "scheduled_departure": "timestamp without time zone",
                  "scheduled_arrival": "timestamp without time zone", "available_seats": "integer",
                  "total_seats": "integer"},
            tariff: {"tariff_id": "integer", "leg_ref": "integer", "ticket_type": "text",
                     "rider_category": "text", "ticket_price": "numeric", "currency": "text"},
        }
        links = {
            leg: [ForeignKey(leg, "origin_id", platform, "platform_id"),
                  ForeignKey(leg, "destination_id", platform, "platform_id")],
            run: [ForeignKey(run, "segment_fk", leg, "leg_id")],
            tariff: [ForeignKey(tariff, "leg_ref", leg, "leg_id")],
        }
        keys = {platform: "platform_id", leg: "leg_id", run: "run_id", tariff: "tariff_id"}
        schema = Schema({table: frozenset(columns) for table, columns in types.items()}, links, types, keys)
        transit = discover_transit(schema, discover_retail(schema).locations)
        self.assertIsNotNone(transit)
        self.assertEqual(transit.routes.fields["origin"], "origin_id")
        self.assertEqual(transit.routes.fields["destination"], "destination_id")
        self.assertEqual(transit.routes.fields["duration"], "journey_minutes")
        self.assertEqual(transit.trips.fields["seats"], "available_seats")
        self.assertEqual(transit.fares.fields["route"], "leg_ref")
        self.assertEqual(transit.fares.fields["passenger"], "rider_category")


if __name__ == "__main__":
    unittest.main()
