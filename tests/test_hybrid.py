import os
from time import monotonic
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import psycopg
from psycopg import sql

from ekam.app import Conversation, respond
from ekam.database import Table, discover_schema
from ekam.hybrid import ACTION, model_plan
from ekam.operations import refine
from ekam.query_plan import Catalogue, Field, NoEvidence, safe_field


class HybridTests(unittest.TestCase):
    def test_personal_fields(self):
        for field in ["password", "contact_email", "mobile", "customerName", "access_token"]:
            self.assertFalse(safe_field(Table("public", "orders"), field))
        self.assertFalse(safe_field(Table("public", "customers"), "name"))

    def test_actions_and_disputes(self):
        for request in ["Please move my booking", "I was billed twice", "Refund this", "Please cancel it"]:
            self.assertTrue(ACTION.search(request))

    @patch("ekam.hybrid.generate", return_value={"fields":["arbitrary SQL"]})
    def test_model_must_use_menu(self, generate):
        with self.assertRaises(NoEvidence):
            model_plan("local","question",None,{},["unit.name"],{},monotonic()+2)

    @patch("ekam.app.read_database")
    @patch("ekam.app.answer_customer",return_value="Existing answer")
    @patch("ekam.hybrid.read_database")
    @patch("ekam.hybrid.model_plan",side_effect=TimeoutError)
    def test_model_outage_uses_legacy(self, model, db, previous, legacy_db):
        source = Mock()
        source.model = 'qwen2.5:3b'
        source.schema.inventory = source.transit = source.services.schedules = None
        source.records.quantities = source.calculations.subjects = None
        source.planner.plan_inputs.return_value = {},None,{},[]
        self.assertEqual(respond(source,Conversation(),"What is the rate?"), "Existing answer")
        model.assert_called_once()
        previous.assert_called_once()

    def test_cross_currency_arithmetic_rejected(self):
        t=Table("test","rates")
        with self.assertRaises(NoEvidence):
            Catalogue.arithmetic("difference",[Field(t,"x_usd","numeric"),Field(t,"x_eur","numeric")],"difference")

    def test_model_cannot_set_amounts(self):
        t=Table("test","packs")
        field=Field(t,"unit_price","numeric")
        with self.assertRaises(NoEvidence):
            Catalogue.arithmetic("scale",[field],"How much for those?")


@unittest.skipUnless(os.getenv("EKAM_CALC_TEST_DB_URL"),"Needs scratch database")
class QueryIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        conn=cls.conn=psycopg.connect(os.environ["EKAM_CALC_TEST_DB_URL"])
        cls.addClassCleanup(conn.close)
        cls.addClassCleanup(conn.rollback)
        namespace=sql.Identifier("test_"+uuid4().hex)
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(namespace))
        conn.execute(sql.SQL("SET LOCAL search_path TO {}").format(namespace))
        conn.execute("""
            CREATE TABLE hubs(id int PRIMARY KEY, hub_name text, open_time time);
            INSERT INTO hubs VALUES (1,'Ridge Center','12:15'), (2,'Shore Center','11:15');
            CREATE TABLE dispatches(tracking_code text PRIMARY KEY, origin int REFERENCES hubs,
                                    amount_due_usd numeric, paid_usd numeric, private_notes text);
            INSERT INTO dispatches VALUES ('DX-115',1,128.5,91.25,'hidden');
            CREATE TABLE paths(id int PRIMARY KEY, start_ref int REFERENCES hubs, end_ref int REFERENCES hubs);
        """)
        cls.cat=Catalogue(discover_schema(conn))

    def query(self, question, names, previous=None):
        end=monotonic()+6
        where, _, docs, menu=self.cat.plan_inputs(self.conn,question,previous,end)
        plan=refine(question,{n:self.cat.fields[n] for n in menu},dict(fields=names,op='get'),where)
        return self.cat.execute(self.conn,question,where,docs,plan,end)

    def test_link(self):
        self.assertIn("Ridge Center",self.query("Which hub for DX-115?",["hubs.hub_name"]))

    def test_last_reference_and_math(self):
        self.assertIn("37.25",self.query("How much is left to pay?",[
            "dispatches.amount_due_usd","dispatches.paid_usd"],"Please look up DX-115"))

    def test_unknown_code(self):
        with self.assertRaises(NoEvidence):
            self.query("Look up XY-666",["dispatches.paid_usd"])

    def test_reject_ambiguous_link(self):
        byname={t.name:t for t in self.cat.schema.types}
        with self.assertRaises(NoEvidence):
            self.cat.joins(byname["paths"],[byname["hubs"]])

    def test_no_sensitive_projections(self):
        self.assertNotIn("dispatches.private_notes",self.cat.fields)

    def test_no_implicit_full_table_listing(self):
        with self.assertRaises(NoEvidence):
            self.query("List everything",["hubs.hub_name"])
