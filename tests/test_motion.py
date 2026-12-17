"""Tests for the motion layer (motion.py + motion.css). Synthetic data only, no network.

Run from the repo root:  python -m pytest tests/  (or python -m unittest discover -s tests -v)
The app smoke tests need the app's own dependencies plus mongomock (test-only) and are skipped
without them, so a CI box without the heavy stack still passes the static checks.
"""
import importlib.util
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import motion  # noqa: E402

CSS = open(os.path.join(ROOT, "motion.css"), encoding="utf-8").read()


class MotionCss(unittest.TestCase):
    def test_no_less_than_sign(self):
        # Streamlit's HTML sanitiser drops a <style> block whose text contains "<".
        self.assertNotIn("<", CSS)

    def test_style_block_is_one_tagged_style_element(self):
        block = motion.motion_style_block()
        self.assertTrue(block.startswith('<style id="cu-motion">'))
        self.assertTrue(block.rstrip().endswith("</style>"))
        self.assertEqual(block.count("<style"), 1)

    def test_reduced_motion_branch_covers_every_animated_hook(self):
        self.assertIn("@media (prefers-reduced-motion: reduce)", CSS)
        reduced = CSS.split("@media (prefers-reduced-motion: reduce)", 1)[1]
        for hook in ('[data-testid="stTabPanel"]', '[data-testid="stMainBlockContainer"]',
                     '[data-testid="stExpanderDetails"]', '[data-testid="stSelectboxVirtualDropdown"]',
                     '[data-testid="stMultiSelectDropdown"]', '[data-testid="stPopoverBody"]',
                     '.react-aria-SelectionIndicator', 'input[role="switch"]',
                     '[class*="st-key-cu_ecard_preview"]'):
            self.assertIn(hook, reduced, hook)

    def test_no_hashed_emotion_classes(self):
        rules = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
        self.assertIsNone(re.search(r"st-emotion-cache|\.e[0-9a-z]{6,}\b", rules))

    def test_only_compositor_friendly_properties_are_animated(self):
        for frames in re.findall(r"@keyframes[^{]+\{(.*?)\n\}", CSS, flags=re.S):
            props = set(re.findall(r"([a-z-]+)\s*:", frames))
            self.assertTrue(props <= {"opacity", "translate", "transform", "clip-path"}, props)

    def test_hover_tilt_only_for_fine_pointers(self):
        hover_rule = CSS.index("img:hover")
        media = CSS.rfind("@media (hover: hover) and (pointer: fine)", 0, hover_rule)
        self.assertGreater(media, -1)


_HEAVY = ("streamlit", "fitz", "pymongo", "mongomock", "boto3", "pillow_heif", "werkzeug", "cv2")


def _missing():
    return [m for m in _HEAVY if importlib.util.find_spec(m) is None]


def _app_script(root):
    return f"""
import sys, runpy
sys.path.insert(0, {root!r})
import pymongo, mongomock
if not hasattr(pymongo, "_cu_test_client"):
    import fitz
    c = mongomock.MongoClient()
    db = c["t"]
    doc = fitz.open(); page = doc.new_page(width=300, height=190)
    page.insert_text((20, 40), "SAMPLE E-CARD Asha Rao DEMO1001"); pdf = doc.tobytes(); doc.close()
    db.directory.insert_one({{"emp_id": "DEMO1001", "name": "Asha Rao", "email": "asha@demo.example",
                             "policy_no": "DEMO-P1", "company_name": "DEMO INDUSTRIES", "role": "EMPLOYEE"}})
    db.ecards.insert_one({{"emp_id": "DEMO1001", "policy_no": "DEMO-P1", "card_type": "BASE",
                          "company_name": "DEMO INDUSTRIES", "pdf_binary": pdf}})
    pymongo._cu_test_client = c
pymongo.MongoClient = lambda *a, **k: pymongo._cu_test_client
import requests  # the admin hub polls a Google Apps Script URL; no network in tests
def _offline(*a, **k):
    raise requests.exceptions.ConnectionError("network disabled in tests")
requests.get = _offline
runpy.run_path({os.path.join(root, "app.py")!r}, run_name="__main__")
"""


@unittest.skipIf(_missing(), f"app dependencies not installed: {_missing()}")
class AppSmoke(unittest.TestCase):
    def _app(self):
        from streamlit.testing.v1 import AppTest
        at = AppTest.from_string(_app_script(ROOT), default_timeout=60)
        at.secrets["mongo"] = {"uri": "mongodb://unused.invalid", "dbname": "t"}
        return at

    @staticmethod
    def _motion_blocks(at):
        return [m for m in at.markdown if 'id="cu-motion"' in str(m.value)]

    def test_login_page_renders_with_one_motion_block(self):
        at = self._app().run()
        self.assertFalse(at.exception)
        self.assertEqual(len(self._motion_blocks(at)), 1)
        at.run()  # a rerun must not add a second block
        self.assertEqual(len(self._motion_blocks(at)), 1)

    def test_admin_hub_and_wallet_render(self):
        at = self._app()
        at.session_state["logged_in"] = True
        at.session_state["username"] = "demo.hr"
        at.run()
        self.assertFalse(at.exception)
        self.assertEqual(len(self._motion_blocks(at)), 1)
        at.sidebar.radio[0].set_value("👤 User (Employee) Self-Service").run()
        at.text_input(key="u_emp_search_key").set_value("DEMO1001").run()
        self.assertFalse(at.exception)
        self.assertEqual(len(self._motion_blocks(at)), 1)
        self.assertTrue(any("Asha Rao" in str(s.value) for s in at.success))


if __name__ == "__main__":
    unittest.main()
