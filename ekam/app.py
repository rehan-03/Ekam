from dataclasses import dataclass, field
from hmac import compare_digest
import os
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from flask import Flask, jsonify, render_template, request

from .calculation_schema import Calculations, discover_calculations
from .calculations import CalculationContext
from .customer_chat import answer_customer
from .database import discover_schema, read_database
from .inventory import UnresolvedInventory
from .hybrid import ACTION, ask_model, configure
from .query_plan import Catalogue
from .postgres_target import InvalidDatabaseTarget
from .record_schema import Records, discover_records
from .retail_schema import RetailSchema, discover_retail
from .service_schema import ServiceSchema, discover_services
from .transit_schema import TransitSchema, discover_transit


HANDOFF = "A team member will help you with this."


@dataclass
class Conversation:
    last_subject: str | None = None
    stock_question: str | None = None
    stock_filters: str | None = None
    order_id: str | None = None
    trip_ref: str | None = None
    request_ref: str | None = None
    schedule: tuple[object, str] | None = None
    record: tuple[str, object, object] | None = None
    calculation: CalculationContext | None = None
    lock: Lock = field(default_factory=Lock)


@dataclass
class Source:
    db_url: str = field(repr=False)
    schema: RetailSchema
    public_only: bool
    transit: TransitSchema | None
    services: ServiceSchema
    records: Records
    calculations: Calculations
    conversations: dict[str, Conversation] = field(default_factory=dict)
    model: str = ""
    planner: Catalogue | None = None


def respond(source, conversation, message):
    deadline = monotonic() + (23 if source.model.startswith("gemini-") else 18)
    if source.planner and ACTION.search(message):
        return None
    # Preserve the richer deterministic answers for recognized specialist schemas.
    specialist = any((source.schema.inventory, source.transit, source.services.schedules,
                      source.records.quantities,
                      any(s.daily for s in source.calculations.subjects or ())))
    if source.planner and not specialist:
        answer = ask_model(source, conversation, message, deadline)
        if answer:
            return answer
    try:
        with read_database(source.db_url, public_only=source.public_only) as conn:
            answer = answer_customer(
                conn, source.schema, conversation, message,
                transit=source.transit, services=source.services, records=source.records,
                calculations=source.calculations,
            )
        if source.planner and len(message) <= 600:
            conversation.last_subject = message
        return answer
    except UnresolvedInventory:
        if source.planner and specialist:
            return ask_model(source, conversation, message, deadline, supplementary=True)
        return None


def create_app():
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 32_768
    public_only = os.environ.get("EKAM_PUBLIC_DATABASES_ONLY") == "1"
    fixture_url = os.environ.get("EKAM_PRIVATE_FIXTURE_URL")
    sources = {}
    registry_lock = Lock()

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/healthz")
    def health():
        return jsonify(status="ok")

    @app.post("/connect")
    def connect():
        body = request.get_json(silent=True)
        db_url = body.get("db_url") if isinstance(body, dict) else None
        if not isinstance(db_url, str):
            return jsonify(error="Provide a PostgreSQL db_url."), 400
        try:
            parsed = urlsplit(db_url)
            if parsed.scheme not in ("postgres", "postgresql") or not parsed.hostname:
                return jsonify(error="Provide a PostgreSQL db_url with a host."), 400
            # Only the exact credentialed fixture URL can target the private test database.
            trusted_fixture = fixture_url is not None and compare_digest(db_url.encode(), fixture_url.encode())
            source_public_only = public_only and not trusted_fixture
            with read_database(db_url, public_only=source_public_only) as conn:
                schema = discover_schema(conn)
        except ValueError:
            return jsonify(error="Provide a valid PostgreSQL db_url."), 400
        except psycopg.Error:
            return jsonify(error="Could not read the PostgreSQL schema."), 502
        source_id = uuid4().hex
        discovered = discover_retail(schema)
        transit = discover_transit(schema, discovered.locations)
        services = discover_services(schema, discovered.locations)
        records = discover_records(schema, discovered.locations)
        calculations = discover_calculations(schema)
        source = Source(db_url, discovered, source_public_only, transit, services, records, calculations)
        configure(source, schema)
        with registry_lock:
            sources[source_id] = source
        return jsonify(source_id=source_id)

    @app.post("/chat")
    def chat():
        body = request.get_json(silent=True)
        fields = ("source_id", "session_id", "message")
        if not isinstance(body, dict) or any(
            not isinstance(body.get(key), str) or not body[key].strip() for key in fields
        ):
            return jsonify(error="Provide source_id, session_id, and message strings."), 400
        with registry_lock:
            source = sources.get(body["source_id"])
            if source is None:
                return jsonify(error="Unknown source_id."), 404
            conversation = source.conversations.setdefault(body["session_id"], Conversation())
        with conversation.lock:
            try:
                answer = respond(source, conversation, body["message"])
            except (psycopg.Error, UnresolvedInventory, InvalidDatabaseTarget):
                return jsonify(answer=HANDOFF, handoff=True)
            if not answer or len(answer) > 1000:
                return jsonify(answer=HANDOFF, handoff=True)
            return jsonify(answer=answer, handoff=False)

    return app
