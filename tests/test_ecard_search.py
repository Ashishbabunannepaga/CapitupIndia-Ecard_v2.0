"""Tests for the Find E-Cards tab (fake R2 + in-memory Mongo, no real data).

Run from the repo root:  python -m unittest discover -s tests -v
The UI test needs mongomock (test-only, not a deploy dependency) and is skipped without it.
"""
import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ecard_search as es  # noqa: E402


class Helpers(unittest.TestCase):
    def test_folder_for_matches_app_save_path(self):
        self.assertEqual(es.folder_for("Acme Tech Pvt Ltd"), "ACME_TECH_PVT_LTD")
        self.assertEqual(es.folder_for("OG-27/1801 8403"), "OG-271801_8403")

    def test_parse_card_key(self):
        self.assertEqual(es.parse_card_key("ecards/ACME/P1/BASE/E1.pdf", "ACME", "P1"), ("BASE", "E1"))
        self.assertIsNone(es.parse_card_key("ecards/ACME/P1/E1.pdf", "ACME", "P1"))
        self.assertIsNone(es.parse_card_key("ecards/ACME/P2/BASE/E1.pdf", "ACME", "P1"))

    def test_table_and_filter(self):
        files = [
            {"key": "ecards/A/P/BASE/TIPL_EIN_1.pdf", "card_type": "BASE", "stem": "TIPL_EIN_1", "modified": datetime(2026, 1, 2)},
            {"key": "ecards/A/P/TOPUP/TIPL_EIN_1.pdf", "card_type": "TOPUP", "stem": "TIPL_EIN_1", "modified": datetime(2026, 3, 1)},
            {"key": "ecards/A/P/BASE/E2.pdf", "card_type": "BASE", "stem": "E2", "modified": None},
        ]
        docs = [{"r2_key": "ecards/A/P/BASE/TIPL_EIN_1.pdf", "emp_id": "TIPL/EIN/1", "policy_no": "P"},
                {"r2_key": "ecards/A/P/TOPUP/TIPL_EIN_1.pdf", "emp_id": "TIPL/EIN/1", "policy_no": "P"}]
        mems = [{"emp_id": "TIPL/EIN/1", "policy_no": "P", "name": "Asha Rao", "relationship": "SELF", "card_no": "IL-123 456"},
                {"emp_id": "TIPL/EIN/1", "policy_no": "P", "name": "Ravi Rao", "relationship": "SON", "card_no": "IL-123 457"}]
        rows = es.build_policy_table(files, docs, mems, [])
        self.assertEqual([r["Employee ID"] for r in rows], ["E2", "TIPL/EIN/1"])
        r = rows[1]
        self.assertEqual((r["Name"], r["Card types"], r["Family members"]), ("Asha Rao", "BASE, TOPUP", 2))
        self.assertEqual(r["Last upload"], datetime(2026, 3, 1))
        self.assertEqual(len(es.filter_rows(rows, "asha")), 1)
        self.assertEqual(len(es.filter_rows(rows, "IL123456")), 1)  # card number without spaces/hyphens
        self.assertEqual(len(es.filter_rows(rows, "tipl/ein")), 1)
        self.assertEqual(len(es.filter_rows(rows, "", ["TOPUP"])), 1)
        self.assertEqual(len(es.filter_rows(rows, "")), 2)


try:
    import mongomock
except ImportError:  # pragma: no cover
    mongomock = None


def _pdf(text):
    import fitz
    doc = fitz.open()
    doc.new_page(width=300, height=200).insert_text((20, 50), text)
    data = doc.tobytes()
    doc.close()
    return data


class FakeS3:
    """Enough of boto3's S3 client for list_objects_v2 (paginated, with Delimiter) and get_object."""

    def __init__(self, objects):
        self.objects = objects
        self.list_calls = 0

    def get_paginator(self, _name):
        outer = self

        class P:
            def paginate(self, Bucket, Prefix, Delimiter=None):
                outer.list_calls += 1
                keys = sorted(k for k in outer.objects if k.startswith(Prefix))
                if Delimiter:
                    cps = sorted({Prefix + k[len(Prefix):].split(Delimiter)[0] + Delimiter
                                  for k in keys if Delimiter in k[len(Prefix):]})
                    yield {"CommonPrefixes": [{"Prefix": c} for c in cps]}
                else:
                    yield {"Contents": [{"Key": k, "Size": len(outer.objects[k]),
                                         "LastModified": datetime(2026, 12, 1)} for k in keys]}
        return P()

    def get_object(self, Bucket, Key):
        import io
        return {"Body": io.BytesIO(self.objects[Key])}


@unittest.skipIf(mongomock is None, "mongomock not installed")
class FindTabUI(unittest.TestCase):
    def setUp(self):
        from streamlit.testing.v1 import AppTest
        self.AppTest = AppTest

    def _app(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return self.AppTest.from_string(_script_source(root), default_timeout=60)

    def test_browse_company_then_policy(self):
        at = self._app().run()
        self.assertFalse(at.exception)
        comp = at.selectbox(key="fe_company")
        self.assertEqual(comp.options, ["ACME TECH", "BETA LABS"])
        comp.set_value("ACME_TECH").run()
        pol = at.selectbox(key="fe_policy_ACME_TECH")
        self.assertEqual(pol.options, ["P-100", "P-200"])
        pol.set_value("P-100").run()
        self.assertFalse(at.exception)
        df = at.dataframe[0].value
        self.assertEqual(list(df["Employee ID"]), ["E1", "E2"])
        self.assertEqual(list(df["Name"]), ["Asha Rao", "Vikram Shah"])
        # filter down to one employee: their card opens automatically
        at.text_input(key="fe_filter_ACME_TECH_P-100").set_value("vikram").run()
        self.assertFalse(at.exception)
        self.assertEqual(list(at.dataframe[0].value["Employee ID"]), ["E2"])
        self.assertTrue(any("E2" in e.label for e in at.expander))
        # listings are cached: reruns did not list the bucket again
        s3 = at.session_state.fx[1]
        calls = s3.list_calls
        at.run()
        self.assertEqual(s3.list_calls, calls)

    def test_quick_find(self):
        at = self._app().run()
        at.radio(key="fe_mode").set_value("🔎 By employee (ID, name, card no., e-mail)").run()
        at.text_input(key="fe_quick_term").set_value("E1").run()
        self.assertFalse(at.exception)
        df = at.dataframe[0].value
        self.assertEqual(sorted(df["Company"]), ["ACME TECH", "BETA LABS"])  # same ID in two companies
        at.selectbox(key="fe_quick_company").set_value("BETA_LABS").run()
        self.assertEqual(list(at.dataframe[0].value["Name"]), ["Other Person"])
        at.selectbox(key="fe_quick_company").set_value("All companies").run()
        at.text_input(key="fe_quick_term").set_value("meera").run()
        self.assertEqual(list(at.dataframe[0].value["Employee ID"]), ["E3"])
        at.text_input(key="fe_quick_term").set_value("il 222").run()
        self.assertEqual(list(at.dataframe[0].value["Employee ID"]), ["E2"])


def _script_source(root):
    return f"""
import sys
sys.path.insert(0, {root!r})
import mongomock
import streamlit as st
import ecard_search as es
from tests.test_ecard_search import FakeS3, _pdf
if "fx" not in st.session_state:
    db = mongomock.MongoClient().db
    objs = {{}}
    for comp, pol, emp, name, card in [("ACME_TECH", "P-100", "E1", "Asha Rao", "IL111"),
                                       ("ACME_TECH", "P-100", "E2", "Vikram Shah", "IL222"),
                                       ("ACME_TECH", "P-200", "E3", "Meera Iyer", "IL333"),
                                       ("BETA_LABS", "B-9", "E1", "Other Person", "BB1")]:
        key = f"ecards/{{comp}}/{{pol}}/BASE/{{emp}}.pdf"
        objs[key] = _pdf(emp + " " + name)
        db.ecards.insert_one({{"emp_id": emp, "policy_no": pol, "company_name": comp.replace("_", " "),
                              "card_type": "BASE", "r2_key": key}})
        db.card_members.insert_one({{"emp_id": emp, "policy_no": pol, "name": name,
                                    "relationship": "SELF", "card_no": card}})
    st.session_state.fx = (db, FakeS3(objs))
db, s3 = st.session_state.fx
noop = lambda *a, **k: None
es.render_find_ecards(db=db, s3=s3, bucket="b", new_batch_workspace=noop, store_batch_result=noop,
                      drop_batch_result=noop, render_batch_download=noop)
"""


if __name__ == "__main__":
    unittest.main()
