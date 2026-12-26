import socket
import unittest
from unittest.mock import patch

from psycopg.conninfo import conninfo_to_dict

from ekam.postgres_target import InvalidDatabaseTarget, public_conninfo


def address(ip, family=socket.AF_INET):
    return family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 5432)


class PublicPostgresTargetTests(unittest.TestCase):
    @patch("ekam.postgres_target.socket.getaddrinfo")
    def test_pins_public_address_and_preserves_tls_hostname(self, resolve):
        resolve.return_value = [address("8.8.8.8")]
        conninfo = conninfo_to_dict(public_conninfo(
            "postgresql://reader@postgres.example/practice?sslmode=verify-full&sslrootcert=system"
        ))
        self.assertEqual(conninfo["host"], "postgres.example")
        self.assertEqual(conninfo["hostaddr"], "8.8.8.8")
        self.assertEqual(conninfo["sslmode"], "verify-full")

    @patch("ekam.postgres_target.socket.getaddrinfo")
    def test_refuses_destinations_with_private_addresses(self, resolve):
        resolve.return_value = [address("8.8.8.8"), address("127.0.0.1")]
        with self.assertRaises(InvalidDatabaseTarget):
            public_conninfo("postgresql://reader@postgres.example/practice")

    @patch("ekam.postgres_target.socket.getaddrinfo")
    def test_refuses_alternate_address_parameters(self, resolve):
        with self.assertRaises(InvalidDatabaseTarget):
            public_conninfo("postgresql://reader@postgres.example/practice?hostaddr=127.0.0.1")
        resolve.assert_not_called()
