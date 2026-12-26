from ipaddress import ip_address
import socket

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo


class InvalidDatabaseTarget(ValueError):
    pass


CONNECTION_FIELDS = {
    "host", "port", "dbname", "user", "password", "sslmode", "sslrootcert",
    "gssencmode", "connect_timeout", "application_name", "channel_binding",
    "target_session_attrs",
}


def public_conninfo(db_url):
    try:
        settings = conninfo_to_dict(db_url)
    except psycopg.ProgrammingError:
        raise InvalidDatabaseTarget("Invalid PostgreSQL URL") from None

    host = settings.get("host", "")
    port = settings.get("port") or "5432"
    if (
        settings.keys() - CONNECTION_FIELDS or not host or "," in host or "%" in host
        or not port.isascii() or not port.isdecimal() or not 1 <= int(port) <= 65535
        or settings.get("sslrootcert", "system") != "system"
    ):
        raise InvalidDatabaseTarget("Unsupported PostgreSQL connection settings")

    try:
        targets = socket.getaddrinfo(host, int(port), type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    except OSError:
        raise InvalidDatabaseTarget("PostgreSQL host could not be resolved") from None
    addresses = {ip_address(entry[4][0]) for entry in targets}
    if not addresses or any(not address.is_global or address.is_multicast for address in addresses):
        raise InvalidDatabaseTarget("PostgreSQL must be reachable at a public address")
    # Connect only to a checked address while retaining the hostname for TLS verification.
    selected = min(addresses, key=lambda address: (address.version, int(address)))
    return make_conninfo(**settings, hostaddr=str(selected))
