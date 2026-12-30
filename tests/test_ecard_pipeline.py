"""Headless tests for ecard_pipeline (synthetic PDFs only, no real employee data).

Run from the repo root:  python -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import unittest
import zipfile

import fitz

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ecard_pipeline as ep  # noqa: E402

CARD_H = 216  # ICICI-style: three cards stacked on an A4 page, artwork image on the left and right


def _card_art():
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 40, 30), 0)
    pix.set_rect(pix.irect, (200, 220, 240))
    return pix.tobytes("png")


def make_booklet(path, pages, *, with_art=True):
    """pages: list of pages, each a list of (name, emp_id, card_no) cards stacked top to bottom."""
    art = _card_art()
    doc = fitz.open()
    for cards in pages:
        page = doc.new_page(width=595, height=840)
        for i, (name, eid, card_no) in enumerate(cards):
            top = 37 + i * CARD_H
            if with_art:
                page.insert_image(fitz.Rect(27, top, 295, top + 195), stream=art)
                page.insert_image(fitz.Rect(300, top - 5, 568, top + 201), stream=art)
            y = top + 48
            for label, value in (("Name", name), ("Policy No", "100096398000"), ("Policy Type", "Base Policy"),
                                 ("Card No", card_no), ("Relationship", "Self" if i == 0 else "Son"),
                                 ("Emp. ID.", eid), ("Age", "40")):
                page.insert_text((33, y), label, fontsize=8)
                page.insert_text((100, y), ":", fontsize=8)
                page.insert_text((109, y), value, fontsize=8)
                y += 10
    doc.save(path)
    doc.close()


def make_bajaj_style(path, cards):
    """One card per page, no Employee ID. cards: list of (proposer, member, card_no)."""
    doc = fitz.open()
    for proposer, member, card_no in cards:
        page = doc.new_page(width=595, height=1021)
        y = 60
        rows = [("HEALTH & WELLNESS CARD", ""), ("Proposer Name", proposer), ("Policy Number", "12-8604-0000009999-00"),
                ("Health Card Number", ": " + card_no), ("Policy No", ": 12-8604-0000009999-00"),
                ("Member Name", ": " + member), ("Age", ": 30"), ("", "Bajaj General Insurance Limited")]
        for label, value in rows:
            page.insert_text((40, y), label, fontsize=8)
            page.insert_text((160, y), value, fontsize=8)
            y += 20
    doc.save(path)
    doc.close()


def _spaced(page, x, y, text, fontsize=6):
    """Draw text letter by letter, like the Dec 2026 ICICI e-cards ("F e m a l e")."""
    for word in text.split():
        for ch in word:
            page.insert_text((x, y), ch, fontsize=fontsize)
            x += fitz.get_text_length(ch, fontsize=fontsize) + 0.8
        x += 3.0


def make_icici_2026(path, pages):
    """Labels in a header row, values letter-spaced on the row below, 3 cards per A4 page.
    pages: list of pages, each a list of (name, emp_id, relationship, uhid)."""
    art = _card_art()
    doc = fitz.open()
    for cards in pages:
        page = doc.new_page(width=595, height=840)
        for i, (name, eid, rel, uhid) in enumerate(cards):
            top = 37 + i * 203
            page.insert_image(fitz.Rect(27, top, 295, top + 185), stream=art)
            page.insert_image(fitz.Rect(300, top, 568, top + 185), stream=art)
            y = top + 47
            rows = [
                ([(59, "Company Name")], [(59, "ACME WIDGETS PRIVATE LIMITED")]),
                ([(59, "Insured Name")], [(59, name)]),
                ([(59, "Policy Number"), (145, "Start Date"), (216, "End Date")],
                 [(59, "100011112222/0001"), (145, "06/Sep/2026"), (216, "05/Sep/2027")]),
                ([(59, "Employee ID"), (146, "Date of Birth"), (216, "Gender")],
                 [(59, eid), (146, "01/Jan/1990"), (216, "Male")]),
                ([(59, "Relationship"), (146, "Policy Type")], [(59, rel), (146, "Base Policy")]),
                ([(70, "Member ID/ UHID")], [(70, uhid)]),
            ]
            for labels, values in rows:
                for x, t in labels:
                    page.insert_text((x, y), t, fontsize=6)
                for x, t in values:
                    if any(ch.isdigit() for ch in t):
                        page.insert_text((x, y + 8), t, fontsize=6)
                    else:
                        _spaced(page, x, y + 8, t)
                y += 19
    doc.save(path)
    doc.close()


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.ws = ep.BatchWorkspace(base_dir=self.tmp)

    def tearDown(self):
        self.ws.cleanup()

    def _scan(self, pages, merge=True, ocr=None, with_art=True):
        path = os.path.join(self.tmp, "in.pdf")
        make_booklet(path, pages, with_art=with_art)
        with fitz.open(path) as doc:
            return ep.scan_document(doc, "in.pdf", self.ws, slice_pages=True, merge_families=merge, ocr_text_for=ocr)

    def test_emp_id_with_dotted_label(self):
        eid, *_ = ep.extract_enhanced_ecard_metadata("Emp. ID. : 50061\nAge : 26")
        self.assertEqual(eid, "50061")
        eid, *_ = ep.extract_enhanced_ecard_metadata("EMPLOYEE CODE: ABTS2023046")
        self.assertEqual(eid, "ABTS2023046")
        eid, *_ = ep.extract_enhanced_ecard_metadata("Emp ID : NAME\nEmployee No : CON112")
        self.assertEqual(eid, "CON112")

    def test_detects_three_stacked_cards(self):
        path = os.path.join(self.tmp, "b.pdf")
        make_booklet(path, [[("A ONE", "SIL0002", "100005418371"), ("A TWO", "SIL0002", "100005418370"),
                             ("A THREE", "SIL0002", "100005418369")]])
        with fitz.open(path) as doc:
            rects = ep.detect_card_boundaries_adaptive(doc[0])
        self.assertEqual(len(rects), 3)
        for a, b in zip(rects, rects[1:]):
            self.assertLessEqual(a.y1, b.y0 + 0.01)

    def test_same_family_page_kept_whole_when_merging(self):
        units, _ = self._scan([[("A ONE", "SIL0002", "1"), ("A TWO", "SIL0002", "2"), ("A THREE", "SIL0002", "3")]])
        self.assertEqual(len(units), 1)
        self.assertFalse(units[0].sliced)
        self.assertEqual(units[0].emp_id, "SIL0002")

    def test_mixed_employee_page_is_cut_and_redacted(self):
        units, _ = self._scan([[("ALPHA PERSON", "EMP0001", "11"), ("BETA PERSON", "EMP0002", "22"),
                                ("GAMMA PERSON", "EMP0003", "33")]])
        self.assertEqual([u.emp_id for u in units], ["EMP0001", "EMP0002", "EMP0003"])
        for u, others in zip(units, (("BETA", "GAMMA"), ("ALPHA", "GAMMA"), ("ALPHA", "BETA"))):
            with fitz.open(u.path) as d:
                page = d[0]
                # Text of the other employees must be gone, not just hidden by the cropbox.
                page.set_cropbox(page.mediabox)
                text = page.get_text()
            for other in others:
                self.assertNotIn(other, text)

    def test_split_mode_cuts_every_card(self):
        units, _ = self._scan([[("A ONE", "SIL0002", "1"), ("A TWO", "SIL0002", "2")]], merge=False)
        self.assertEqual(len(units), 2)
        self.assertTrue(all(u.sliced for u in units))

    def test_single_card_page_not_cut(self):
        units, _ = self._scan([[("SOLO", "RT091", "9")]])
        self.assertEqual(len(units), 1)
        self.assertFalse(units[0].sliced)

    def test_ocr_only_for_pages_without_text(self):
        calls = []

        def fake_ocr(page, rect):
            calls.append(1)
            return "Emp ID : SCAN001"

        # Text page with an ID: no OCR.
        self._scan([[("A ONE", "SIL0002", "1")]], ocr=fake_ocr)
        self.assertEqual(calls, [])
        # Image-only page: OCR is used and its ID is picked up.
        path = os.path.join(self.tmp, "scan.pdf")
        doc = fitz.open()
        doc.new_page().insert_image(fitz.Rect(20, 20, 300, 200), stream=_card_art())
        doc.save(path)
        doc.close()
        with fitz.open(path) as d:
            units, n = ep.scan_document(d, "scan.pdf", self.ws, ocr_text_for=fake_ocr)
        self.assertEqual(n, 1)
        self.assertEqual(units[0].emp_id, "SCAN001")

    def test_family_zip_written_to_disk(self):
        units, _ = self._scan([
            [("A ONE", "SIL0002", "1")],
            [("B ONE", "CON162", "2"), ("B TWO", "CON162", "3")],
            [("A TWO", "SIL0002", "4")],
        ])
        zp = self.ws.zip_path("out.zip")
        saved = []
        written, unmapped = ep.build_family_zip(
            units, zp, merge_families=True,
            file_name_for=lambda eid, md, u, t: f"{eid}.pdf",
            on_output=lambda eid, b, md, u, t: saved.append((eid, len(b))))
        self.assertEqual(written, 2)
        self.assertEqual(unmapped, [])
        with zipfile.ZipFile(zp) as z:
            self.assertEqual(sorted(z.namelist()), ["CON162.pdf", "SIL0002.pdf"])
            with fitz.open(stream=z.read("SIL0002.pdf"), filetype="pdf") as d:
                self.assertEqual(len(d), 2)
        self.assertEqual(sorted(e for e, _ in saved), ["CON162", "SIL0002"])

    def test_duplicate_zip_names_not_overwritten(self):
        units, _ = self._scan([[("A ONE", "SIL0002", "1"), ("A TWO", "SIL0002", "2")]], merge=False)
        zp = self.ws.zip_path("out.zip")
        written, _ = ep.build_family_zip(units, zp, merge_families=False, file_name_for=lambda *a: "SIL0002.pdf")
        with zipfile.ZipFile(zp) as z:
            self.assertEqual(sorted(z.namelist()), ["SIL0002.pdf", "SIL0002_2.pdf"])

    def _zip(self, units, merge=True):
        zp = self.ws.zip_path("out.zip")
        saved = []
        written, unmapped = ep.build_family_zip(
            units, zp, merge_families=merge,
            file_name_for=lambda eid, md, u, t: f"{eid}.pdf",
            on_output=lambda eid, b, md, u, t: saved.append(eid))
        with zipfile.ZipFile(zp) as z:
            pages = {n: fitz.open(stream=z.read(n), filetype="pdf").page_count for n in z.namelist()}
        return written, unmapped, pages, saved

    def test_policy_number_label_not_taken_as_value(self):
        _, pol, *_ = ep.extract_enhanced_ecard_metadata("Policy No : 100083441300\nPolicy Type : Base Policy")
        self.assertEqual(pol, "100083441300")
        _, pol, *_ = ep.extract_enhanced_ecard_metadata("Proposer Name X Policy Number 12-8604-0000003830-00")
        self.assertEqual(pol, "12-8604-0000003830-00")

    def test_card_identity_and_insurer(self):
        ident = ep.extract_card_identity(
            "Proposer Name RAVI KUMAR N Policy Number 12-1\nHealth Card Number : 31-8604-0168185104-0001\n"
            "Member Name : Shilpa N\nBajaj General Insurance Limited")
        self.assertEqual(ident["card_no"], "31-8604-0168185104-0001")
        self.assertEqual(ident["proposer"], "RAVI KUMAR N")
        self.assertEqual(ident["insurer"], "Bajaj General")
        self.assertEqual(ep.extract_card_identity("ID Card No : GMC-26180130270-20B")["card_no"], "GMC-26180130270-20B")

    def test_cards_without_employee_id_are_never_dropped(self):
        path = os.path.join(self.tmp, "bajaj.pdf")
        make_bajaj_style(path, [
            ("RAVI KUMAR N", "Shilpa N", "31-8604-0168185104-0001"),
            ("AMIT KUMAR", "Amit Kumar", "31-8604-0168185117-0001"),
            ("AMIT KUMAR", "Deepu Singh", "31-8604-0168185118-0001"),
            ("SANTOSH M", "Santosh M", "31-8604-0168185130-0001"),
            ("RAVI KUMAR N", "Ravi Kumar N", "31-8604-0168185102-0001"),     # same family, later in the file
            ("AMIT KUMAR", "Amit Kumar", "31-8604-0168185900-0001"),         # same name, a different employee
        ])
        with fitz.open(path) as doc:
            units, _ = ep.scan_document(doc, "bajaj.pdf", self.ws)
        self.assertEqual(len(units), 6)
        written, unmapped, pages, saved = self._zip(units)
        self.assertEqual(sum(pages.values()), 6)
        self.assertEqual(pages, {"No_Employee_ID/RAVI_KUMAR_N.pdf": 2, "No_Employee_ID/AMIT_KUMAR.pdf": 2,
                                 "No_Employee_ID/SANTOSH_M.pdf": 1, "No_Employee_ID/AMIT_KUMAR_2.pdf": 1})
        self.assertEqual(saved, [])          # names are never saved to the DB as Employee IDs
        self.assertEqual(len(unmapped), 4)

    def test_card_with_no_identifier_still_in_zip(self):
        path = os.path.join(self.tmp, "blank.pdf")
        doc = fitz.open(); doc.new_page().insert_text((50, 50), "Some health card with nothing to key on"); doc.save(path); doc.close()
        with fitz.open(path) as d:
            units, _ = ep.scan_document(d, "blank.pdf", self.ws)
        written, unmapped, pages, _ = self._zip(units)
        self.assertEqual(pages, {"No_Employee_ID/blank_page1.pdf": 1})

    def test_tracker_matches_card_numbers_without_hyphens(self):
        path = os.path.join(self.tmp, "bajaj.pdf")
        make_bajaj_style(path, [("RAVI KUMAR N", "Shilpa N", "31-8604-0168185104-0001")])
        with fitz.open(path) as doc:
            units, _ = ep.scan_document(doc, "bajaj.pdf", self.ws, tracker_map={"3186040168185104 0001": "EMP77"})
        self.assertEqual(units[0].emp_id, "EMP77")

    # --- layout-adaptive reader (ICICI Dec 2026 format and other designs) ---
    def test_icici_2026_labels_above_values(self):
        path = os.path.join(self.tmp, "icici26.pdf")
        make_icici_2026(path, [
            [("RAVI TEJA", "2336", "Daughter", "100000000084"),
             ("SITA DEVI", "3412", "Spouse", "100000000086"),
             ("ARJUN K", "3412", "Son", "100000000088")],
            [("KIRAN KUMAR", "3412", "Self", "100000000085")],
        ])
        with fitz.open(path) as doc:
            units, _ = ep.scan_document(doc, "icici26.pdf", self.ws)
        self.assertEqual([u.emp_id for u in units], ["2336", "3412", "3412", "3412"])
        self.assertTrue(all(u.policy_no == "100011112222/0001" for u in units))
        self.assertEqual(units[0].company_name, "ACME WIDGETS PRIVATE LIMITED")
        self.assertEqual(units[1].members[0].relationship, "SPOUSE")
        self.assertEqual(units[0].card_no, "100000000084")
        written, unmapped, pages, _ = self._zip(units)
        self.assertEqual(written, 2)
        self.assertEqual(unmapped, [])

    def test_layout_reader_letter_spaced_and_columns(self):
        doc = fitz.open(); page = doc.new_page(width=595, height=300)
        page.insert_text((59, 50), "Employee ID", fontsize=6); page.insert_text((146, 50), "Gender", fontsize=6)
        page.insert_text((59, 58), "EMP0042", fontsize=6); _spaced(page, 146, 58, "Female")
        f = ep.extract_layout_fields(page)
        self.assertEqual(f["emp_id"], "EMP0042")
        self.assertEqual(f["gender"], "Female")

    def test_layout_reader_inline_and_neighbour_cells(self):
        doc = fitz.open(); page = doc.new_page(width=595, height=300)
        page.insert_text((40, 50), "EMPLOYEE  CODE : AB12345", fontsize=8)   # inline, odd spacing
        page.insert_text((40, 70), "Relation ship", fontsize=8)               # split label
        page.insert_text((200, 70), "Spouse", fontsize=8)                     # value in the next cell
        page.insert_text((40, 90), "Polcy Numbr", fontsize=8)                 # misspelt label
        page.insert_text((200, 90), "OG-26-1234-5678", fontsize=8)
        f = ep.extract_layout_fields(page)
        self.assertEqual(f["emp_id"], "AB12345")
        self.assertEqual(f["relationship"], "Spouse")
        self.assertEqual(f["policy_no"], "OG-26-1234-5678")

    def test_word_policy_is_not_a_policy_number(self):
        _, pol, _, _, _ = ep.extract_enhanced_ecard_metadata("Policy Type Base Policy", "")
        self.assertIsNone(pol)

    def test_stale_workspaces_purged(self):
        old = ep.BatchWorkspace(base_dir=self.tmp)
        os.utime(old.root, (0, 0))
        ep.BatchWorkspace.purge_stale(self.tmp, max_age_hours=1, keep=[self.ws.root])
        self.assertFalse(os.path.exists(old.root))
        self.assertTrue(os.path.exists(self.ws.root))


if __name__ == "__main__":
    unittest.main()
