"""Headless tests for storage, audit, insurer detection and sheet checks.

Needs mongomock (dev only):  pip install mongomock
Run from the repo root:      python -m unittest discover -s tests -v
"""
import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import mongomock
except ImportError:  # pragma: no cover
    mongomock = None

import pandas as pd

from capitup import audit, storage, tabular
from capitup.pipeline import insurers
from capitup.pipeline.splitter import CardMetadata, CardUnit, confidence_for


class FakeR2:
    """Just enough of the S3 API for storage.py. Set fail_puts to simulate an outage."""

    def __init__(self):
        self.objects, self.fail_puts = {}, 0

    def put_object(self, Bucket, Key, Body, ContentType=None):
        if self.fail_puts:
            self.fail_puts -= 1
            raise ConnectionError("R2 down")
        self.objects[Key] = bytes(Body)

    def get_object(self, Bucket, Key):
        import io
        if Key not in self.objects:
            raise KeyError(Key)
        return {"Body": io.BytesIO(self.objects[Key])}

    def copy_object(self, Bucket, Key, CopySource):
        self.objects[Key] = self.objects[CopySource["Key"]]

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)

    def generate_presigned_url(self, op, Params, ExpiresIn):
        return f"https://r2.example/{Params['Key']}?expires={ExpiresIn}"


@unittest.skipIf(mongomock is None, "mongomock not installed")
class StorageTests(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient().db
        self.r2 = FakeR2()
        self._orig = (storage.get_db, storage._r2_client, audit.get_db, storage.time.sleep)
        storage.get_db = lambda: self.db
        audit.get_db = lambda: self.db
        storage._r2_client = lambda: self.r2
        storage.time.sleep = lambda s: None

    def tearDown(self):
        storage.get_db, storage._r2_client, audit.get_db, storage.time.sleep = self._orig

    def test_card_saved_to_r2_with_members(self):
        st = storage.save_card("E1", b"%PDF-1", "u", [CardMetadata(name="A", card_no="C1")], "P1", "BASE", "Acme",
                               insurer="IndusInd General", content_hash="h1")
        self.assertEqual(st, "R2")
        self.assertIn("ecards/ACME/P1/BASE/E1.pdf", self.r2.objects)
        cards, errors = storage.get_cards("e1")
        self.assertEqual((len(cards), errors), (1, []))
        self.assertEqual(cards[0]["pdf_data"], b"%PDF-1")
        self.assertEqual(self.db.card_members.count_documents({"emp_id": "E1"}), 1)

    def test_failed_upload_is_kept_and_retried(self):
        self.r2.fail_puts = 3
        st = storage.save_card("E2", b"%PDF-2", "u", [], "P1", "BASE", "Acme")
        self.assertEqual(st, "PENDING")
        cards, _ = storage.get_cards("E2")
        self.assertEqual(cards[0]["pdf_data"], b"%PDF-2")  # still readable while waiting
        done, left = storage.retry_pending_uploads()
        self.assertEqual((done, left), (1, 0))
        self.assertEqual(self.db.ecards.find_one({"emp_id": "E2"})["storage_status"], "R2")

    def test_unchanged_card_is_not_uploaded_again(self):
        storage.save_card("E3", b"a", "u", [], "P1", "BASE", "Acme", content_hash="same")
        self.r2.fail_puts = 99  # any upload now would fail
        self.assertEqual(storage.save_card("E3", b"a", "u", [], "P1", "BASE", "Acme", content_hash="same"), "UNCHANGED")

    def test_replaced_card_keeps_versions(self):
        storage.save_card("E4", b"v1", "u", [], "P1", "BASE", "Acme", content_hash="1")
        storage.save_card("E4", b"v2", "u", [], "P1", "BASE", "Acme", content_hash="2")
        row = self.db.ecards.find_one({"emp_id": "E4"})
        self.assertEqual(len(row["versions"]), 1)
        self.assertEqual(self.r2.objects[row["versions"][0]["r2_key"]], b"v1")
        self.assertTrue(storage.restore_version("E4", "P1", "BASE", row["versions"][0]["r2_key"], "u"))
        self.assertEqual(storage.get_cards("E4")[0][0]["pdf_data"], b"v1")

    def test_unassigned_card_stored_then_filed_from_map(self):
        u = CardUnit(emp_id="UNKNOWN", policy_no="P9", company_name=None, members=[], is_topup=False,
                     source_name="bajaj.pdf", page_num=1, sliced=False, card_no="BA-11111-01", proposer="RAVI",
                     member_name="RAVI", insurer="Bajaj General")
        storage.save_unassigned("RAVI", b"pdf", [], [u], policy_no="P9", company_name="Acme", card_type="BASE",
                                username="u")
        self.assertEqual(self.db.unassigned_cards.count_documents({}), 1)
        n = storage.auto_assign_from_map({"BA1111101": "E9"}, "u")
        self.assertEqual(n, 1)
        self.assertEqual(self.db.unassigned_cards.count_documents({}), 0)
        self.assertEqual(storage.get_cards("E9")[0][0]["pdf_data"], b"pdf")

    def test_signed_link_expires(self):
        self.assertIn("expires=900", storage.signed_link("ecards/x.pdf", "x.pdf"))

    def test_audit_chain_detects_edits(self):
        for i in range(3):
            audit.log("TEST", str(i), n=i)
        rows = list(self.db.audit.find().sort("ts", 1))
        self.assertEqual(audit.verify_chain(rows), (True, -1))
        rows[1]["target"] = "tampered"
        self.assertFalse(audit.verify_chain(rows)[0])


class DetectionTests(unittest.TestCase):
    def test_indusind_and_old_reliance_name(self):
        self.assertEqual(insurers.detect_insurer("IndusInd General Insurance Company Limited"), "IndusInd General")
        self.assertEqual(insurers.detect_insurer("Reliance General Insurance"), "IndusInd General")

    def test_tpa(self):
        self.assertEqual(insurers.detect_tpa("Issued by Medi Assist Insurance TPA Pvt Ltd"), "Medi Assist")
        self.assertIsNone(insurers.detect_tpa("nothing here"))

    def test_confidence(self):
        self.assertEqual(confidence_for("label", True, True), "High")
        self.assertEqual(confidence_for("parser", False, False), "Medium")
        self.assertEqual(confidence_for("none", False, True), "Low")


class SheetTests(unittest.TestCase):
    def test_checks(self):
        df = pd.DataFrame({"Card": ["1", "1", None], "Email": ["a@b.co", "bad", ""]})
        issues = tabular.check_sheet(df, id_col="Card", email_col="Email")
        self.assertEqual(len(issues), 3)

    def test_cell(self):
        self.assertEqual(tabular.cell(123.0), "123")
        self.assertEqual(tabular.cell(float("nan")), "")


if __name__ == "__main__":
    unittest.main()
