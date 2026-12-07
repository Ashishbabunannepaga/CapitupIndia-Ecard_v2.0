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

    def test_stale_workspaces_purged(self):
        old = ep.BatchWorkspace(base_dir=self.tmp)
        os.utime(old.root, (0, 0))
        ep.BatchWorkspace.purge_stale(self.tmp, max_age_hours=1, keep=[self.ws.root])
        self.assertFalse(os.path.exists(old.root))
        self.assertTrue(os.path.exists(self.ws.root))


if __name__ == "__main__":
    unittest.main()
