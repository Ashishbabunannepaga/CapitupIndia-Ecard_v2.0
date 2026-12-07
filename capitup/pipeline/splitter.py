"""Memory-bounded e-card splitting / familyfication pipeline.

Nothing in here imports Streamlit, so it can be tested and benchmarked headless.

Why this module exists: the old Universal Processing loop kept every card slice's
PDF bytes in a list for the whole batch, copied them again per family, built the
ZIP in a BytesIO, copied that with getvalue() and parked it in session_state.
With ~200 uploads that is several full copies of the batch in RAM at once, plus
PaddleOCR (~800 MB once it has run) loaded on every click. Here each card is
written to a temp folder on disk as soon as it is cut, only small metadata is
kept in memory, families are merged straight into a ZIP file on disk, and OCR
is only started for pages that have no digital text.
"""

from __future__ import annotations

import gc
import hashlib
import os
import re
import shutil
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Tuple

import fitz  # PyMuPDF

# --- GLOBAL BLACKLIST TO PREVENT LABEL CORRUPTION ---
INVALID_EIDS = {
    "NAME", "CODE", "ID", "RELATIONSHIP", "DOB", "GENDER", "SELF",
    "MEMBERSHIP", "POLICY", "COMPANY", "MPANY", "LTD", "LIMITED",
    "PVT", "PRIVATE", "INSURANCE", "HEALTH", "BIRLA", "CAPITAL",
    "CARE", "ALLIANZ", "LOMBARD", "UNKNOWN", "NONE", "NAN", "NULL",
    "CUSTOMER", "SERVICES", "TECHNICAL", "START", "DATE", "END",
    "AGE", "NO", "NUMBER", "TYPE", "CARD", "VALID", "UHID",
}

# A slice with less digital text than this is treated as a scanned image and is
# the only kind of slice that is sent to OCR.
OCR_MIN_TEXT_CHARS = 25


@dataclass
class CardMetadata:
    emp_id: Optional[str] = None
    name: Optional[str] = None
    policy_no: Optional[str] = None
    policy_type: str = "BASE"
    card_no: Optional[str] = None
    relationship: str = "SELF"
    age: Optional[int] = None
    valid_up_to: Optional[str] = None
    company_name: Optional[str] = None


def is_valid_eid(eid: Optional[str]) -> bool:
    return bool(eid) and eid not in INVALID_EIDS


# --- SPATIAL WORD-GRID RECONSTRUCTOR ---
def _words_to_lines(words, y_tolerance: float = 4.0) -> List[Tuple[float, str]]:
    """Group PyMuPDF words into (y, text) lines, top-to-bottom, left-to-right."""
    lines: List[Tuple[float, str]] = []
    current: List[Tuple[float, str]] = []
    current_y = None
    for w in sorted(words, key=lambda w: (w[1], w[0])):
        if current_y is None or abs(w[1] - current_y) <= y_tolerance:
            current.append((w[0], w[4]))
            if current_y is None:
                current_y = w[1]
        else:
            current.sort(key=lambda item: item[0])
            lines.append((current_y, " ".join(t for _, t in current)))
            current = [(w[0], w[4])]
            current_y = w[1]
    if current:
        current.sort(key=lambda item: item[0])
        lines.append((current_y, " ".join(t for _, t in current)))
    return lines


def get_spatial_text_from_rect(page, rect=None) -> str:
    """
    Extracts text geometrically (top-to-bottom, left-to-right).
    Merges side-by-side columns into single coherent lines (e.g. 'EMPLOYEE CODE: ABTS2023046').
    """
    try:
        words = page.get_text("words", clip=rect)
        if not words:
            return page.get_text("text", clip=rect)
        return "\n".join(text for _, text in _words_to_lines(words))
    except Exception:
        return page.get_text("text", clip=rect)


# --- CARD BOUNDARY DETECTION ---
# Labels that appear exactly once on every card. They are tried in order and the
# first one that repeats on the page decides how many cards the page holds.
_CARD_LABELS = [
    re.compile(r"^(?:EMP(?:LOYEE)?\.?\s*(?:ID|CODE|NO)\b|EMP_ID|EMPLOYEE_CODE)", re.I),
    re.compile(r"^(?:CARD\s*NO|UHID|MEMBER\s*ID|ID\s*CARD\s*NO)\b", re.I),
    re.compile(r"^(?:MASTER\s*)?POLICY\s*NO\b", re.I),
    re.compile(r"^NAME\b", re.I),
]
_ANCHOR_GAP = 60.0   # anchors closer than this belong to the same card
_EDGE_MARGIN = 12.0  # padding kept around the first / last card


def _cluster(values: Iterable[float], gap: float = _ANCHOR_GAP) -> List[float]:
    out: List[float] = []
    for v in sorted(values):
        if not out or v - out[-1] > gap:
            out.append(v)
    return out


def _card_anchor_ys(page) -> List[float]:
    lines = _words_to_lines(page.get_text("words"))
    for label in _CARD_LABELS:
        ys = _cluster(y for y, text in lines if label.match(text.strip()))
        if len(ys) >= 2:
            return ys
    # Legacy keyword anchors (kept for layouts the labels above do not cover)
    legacy = {"EMPLOYEE", "EMPLOYEE_CODE", "EMP_ID", "POLICY_NO", "MASTER_POLICY"}
    ys = _cluster(w[1] for w in page.get_text("words") if w[4].upper().strip(":-#.") in legacy)
    return ys


def _image_rects(page) -> List[fitz.Rect]:
    rects: List[fitz.Rect] = []
    try:
        for img in page.get_images(full=True):
            for r in page.get_image_rects(img[0]):
                if r.is_valid and not r.is_empty:
                    rects.append(r)
    except Exception:
        pass
    return rects


def detect_card_boundaries_adaptive(page) -> List[fitz.Rect]:
    """
    Auto-detects layout structure:
    1. Single-card page (e.g. Aditya Birla 1-card landscape, ICICI front+back on one page):
       returns the full page (no cutting).
    2. Multi-card stacked page (e.g. ICICI 2 or 3 family cards on portrait A4): one rect per card,
       cut halfway between the card artwork (or halfway between the card labels if the page
       has no card images).
    """
    page_rect = page.rect
    anchors = _card_anchor_ys(page)
    if len(anchors) <= 1:
        return [fitz.Rect(page_rect)]

    # Vertical extent of each card: the images (card artwork) that cover its anchor line.
    images = _image_rects(page)
    bands: List[Tuple[float, float]] = []
    for y in anchors:
        hits = [r for r in images if r.y0 - 2 <= y <= r.y1 + 2]
        if hits:
            bands.append((min(r.y0 for r in hits), max(r.y1 for r in hits)))
        else:
            bands.append((y, y))

    # Overlapping bands mean the "cards" share artwork (e.g. two labels on one card): don't cut.
    for (a0, a1), (b0, b1) in zip(bands, bands[1:]):
        if b0 < a1 - 1:
            return [fitz.Rect(page_rect)]

    cuts = [page_rect.y0]
    for (a0, a1), (b0, b1) in zip(bands, bands[1:]):
        cuts.append((a1 + b0) / 2.0)
    cuts.append(page_rect.y1)

    # Trim empty page margin above the first card and below the last card when artwork is known.
    if bands[0][1] > bands[0][0]:
        cuts[0] = max(page_rect.y0, bands[0][0] - _EDGE_MARGIN)
    if bands[-1][1] > bands[-1][0]:
        cuts[-1] = min(page_rect.y1, bands[-1][1] + _EDGE_MARGIN)

    return [fitz.Rect(page_rect.x0, cuts[i], page_rect.x1, cuts[i + 1]) for i in range(len(cuts) - 1)]


# --- ENHANCED CARD PARSER (STRICT EMP ID EXTRACTION) ---
_EID_TOKEN = r"([A-Za-z0-9][A-Za-z0-9\/_\-]*)"
_EMP_PATTERNS = [
    re.compile(r"\b(?:EMPLOYEE\s*CODE|EMP\.?\s*CODE)\.?(?![A-Za-z0-9])\s*[:\-\#]?\s*" + _EID_TOKEN, re.I),
    re.compile(r"\b(?:EMPLOYEE\s*ID|EMP\.?\s*ID|STAFF\s*ID|EMPLOYEE\s*NO|EMP\.?\s*NO)\.?(?![A-Za-z0-9])\s*[:\-\#]?\s*" + _EID_TOKEN, re.I),
    re.compile(r"\b(?:EMPLOYEE\s*NUMBER|EMP\.?\s*NUM|MEMBER\s*CODE)\.?(?![A-Za-z0-9])\s*[:\-\#]?\s*" + _EID_TOKEN, re.I),
    re.compile(r"\b(?:CO\s*CODE|HAT\s*CODE|CO\s*ID|HAT\s*ID)\.?(?![A-Za-z0-9])\s*[:\-\#]?\s*" + _EID_TOKEN, re.I),
]


def _clean_eid(cand: str) -> str:
    return cand.strip().strip("-_/").upper()


def extract_enhanced_ecard_metadata(spatial_text, raw_text=""):
    """
    Extracts Employee Code, Policy No, Company Name, and Member details.
    Guarantees Employee ID is NEVER corrupted by 'Company Name' or Card/UHID tokens.
    """
    combined_text = f"{spatial_text}\n{raw_text}"
    emp_id = None
    policy_no = None
    company_name = None
    members = []
    card_numbers_found = []

    # 1. STRICT Employee Code / ID extraction (labelled value). Prefer values that contain a digit.
    fallback_alpha = None
    for pat in _EMP_PATTERNS:
        for m in pat.finditer(combined_text):
            cand = _clean_eid(m.group(1))
            if not cand or cand in INVALID_EIDS or cand.startswith("MPANY") or cand.startswith("OMPANY"):
                continue
            if any(ch.isdigit() for ch in cand):
                emp_id = cand
                break
            fallback_alpha = fallback_alpha or cand
        if emp_id:
            break
    if not emp_id and fallback_alpha:
        emp_id = fallback_alpha

    # Fallback: Standalone Code Search (e.g. ABTS2023046, CON112)
    if not emp_id:
        standalone_m = re.search(r"\b([A-Z]{2,6}\d{4,10})\b", combined_text)
        if standalone_m and standalone_m.group(1).upper() not in INVALID_EIDS:
            emp_id = standalone_m.group(1).upper()

    # 2. Policy Number extraction (GHI / Master policy formats)
    pol_patterns = [
        r"\bPOLICY\s*(?:NO|NUMBER)\b\.?\s*[:\-]?\s*([A-Za-z0-9\/\-_]*\d[A-Za-z0-9\/\-_]*)",
        r"MASTER\s*POLICY\s*NO\.?\s*[:\-]?\s*([A-Za-z0-9\/\-_]*\d[A-Za-z0-9\/\-_]*)",
        r"\b(?:GHI|OG|POL)[\w\/\-_]+\b",
        r"\b\d{1,4}\-\d{1,4}\-\d{1,4}\-\d{4,10}\-\d{1,4}\b",
    ]
    for pat in pol_patterns:
        m = re.search(pat, combined_text, re.IGNORECASE)
        if m:
            policy_no = m.group(1).strip().upper() if m.groups() else m.group(0).strip().upper()
            break

    # 3. Company Name extraction
    comp_m = re.search(r"Company\s*Name\s*:\s*([^\n\r]+)", combined_text, re.IGNORECASE)
    if comp_m:
        company_name = comp_m.group(1).strip().upper()
    elif "ASA BHANU TECHNICAL SERVICES LIMITED" in combined_text.upper():
        company_name = "ASA BHANU TECHNICAL SERVICES LIMITED"

    # 4. Member Table Extraction (Name, Membership No, Relationship, DOB)
    member_row_pattern = r"([A-Za-z\s\.\_]+?)\s+(PT\d+|IL\d+|\d{6,16})\s+(Self|Spouse|Husband|Wife|Son|Daughter|Father|Mother|Child)\s+(\d{2}[\/\-]\d{2}[\/\-]\d{4})"
    for match in re.finditer(member_row_pattern, combined_text, re.IGNORECASE):
        m_name, m_uhid, m_rel, m_dob = match.groups()
        clean_name = m_name.strip(" \t\n\r._")
        clean_uhid = m_uhid.strip()
        card_numbers_found.append(clean_uhid)
        if clean_name and len(clean_name) > 2 and clean_name.upper() not in INVALID_EIDS:
            members.append(CardMetadata(
                emp_id=emp_id or "UNKNOWN",
                name=clean_name,
                policy_no=policy_no or "UNKNOWN",
                policy_type="BASE",
                card_no=clean_uhid,
                relationship=m_rel.strip().upper(),
                age=None,
                valid_up_to=None,
            ))

    # Also extract standalone UHID/Card numbers for mapping assistance
    uhid_standalone = re.findall(r"\b(IL\d{9,15}|PT\d{7,12}|\d{10,16})\b", combined_text)
    card_numbers_found.extend(uhid_standalone)

    return emp_id, policy_no, company_name, members, list(set(card_numbers_found))


# --- INSURER / CARD IDENTITY (for cards that carry no Employee ID, e.g. Bajaj, some ICICI GMC cards) ---
from .insurers import detect_insurer, detect_tpa  # noqa: E402  (insurer profiles live in insurers.py)


_CARD_NO_RE = re.compile(
    r"\b(?:HEALTH\s*CARD\s*(?:NUMBER|NO)|E?-?\s*CARD\s*(?:NUMBER|NO)|ID\s*CARD\s*(?:NUMBER|NO)|UHID(?:\s*NO)?|"
    r"MEMBERSHIP\s*(?:NUMBER|NO)|MEMBER\s*(?:ID|CODE|NO)|TPA\s*ID)\b\.?\s*[:\-#]?\s*"
    r"([A-Za-z0-9][A-Za-z0-9\-/]{4,})",
    re.I,
)
# The employee / main insured whose family the card belongs to, on cards without an Employee ID.
_PROPOSER_RE = re.compile(
    r"\b(?:PROPOSER|PRIMARY\s*(?:INSURED|MEMBER)|MAIN\s*MEMBER|EMPLOYEE)\s*NAME\b\s*[:\-]?\s*([^\n\r]+)",
    re.I,
)
_NAME_STOP_RE = re.compile(
    r"\s+(?:POLICY|CARD|HEALTH|AGE|GENDER|SEX|DOB|DATE|VALID|MEMBER|EMP|EMPLOYEE|RELATION|UHID|ID|NO\b|NUMBER|SUM|CORPORATE|COMPANY)\b.*$",
    re.I,
)
_MEMBER_NAME_RE = re.compile(r"\b(?:MEMBER|INSURED|PATIENT|BENEFICIARY)?\s*NAME\b\s*:\s*([^\n\r]+)", re.I)


def norm_card_no(value) -> str:
    """Card numbers are written with or without hyphens / spaces; compare them without."""
    return re.sub(r"[\s\-/]", "", str(value or "")).upper()


def _clean_person_name(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    name = _NAME_STOP_RE.sub("", raw.strip())
    name = re.sub(r"[^A-Za-z .']", " ", name)
    name = " ".join(name.split()).strip(" .")
    if len(name) < 3 or len(name) > 60 or name.upper() in INVALID_EIDS:
        return None
    return name.upper()


def extract_card_identity(text: str) -> Dict[str, Optional[str]]:
    """Everything (besides the Employee ID) that identifies whose card this is."""
    text = text or ""
    card_no = None
    for m in _CARD_NO_RE.finditer(text):
        cand = m.group(1).strip("-/").upper()
        if any(ch.isdigit() for ch in cand) and sum(ch.isdigit() for ch in cand) >= 5:
            card_no = cand
            break
    proposer = None
    for m in _PROPOSER_RE.finditer(text):
        proposer = _clean_person_name(m.group(1))
        if proposer:
            break
    member = None
    for m in _MEMBER_NAME_RE.finditer(text):
        member = _clean_person_name(m.group(1))
        if member:
            break
    return {"insurer": detect_insurer(text), "tpa": detect_tpa(text), "card_no": card_no,
            "proposer": proposer, "member_name": member}


def is_topup_text(text: str) -> bool:
    low = (text or "").lower()
    return any(kw in low for kw in ("topup", "top up", "top-up", "super top"))


def confidence_for(eid_source: str, has_card_no: bool, has_name: bool) -> str:
    """High / Medium / Low, from how the Employee ID was found and what else was read."""
    if eid_source in ("label", "tracker") and (has_card_no or has_name):
        return "High"
    if eid_source in ("label", "tracker", "ocr", "parser"):
        return "Medium"
    # No Employee ID: still fine to deliver when the card number and a name were read.
    return "Medium" if (has_card_no and has_name) else "Low"


def text_fingerprint(text: str) -> str:
    norm = re.sub(r"\s+", " ", (text or "")).strip().upper()
    return hashlib.sha1(norm.encode("utf-8", "ignore")).hexdigest()[:20] if norm else ""


# --- BATCH PIPELINE ---
@dataclass
class CardUnit:
    """One output piece: a whole page, or one card cut out of a multi-card page."""
    emp_id: str
    policy_no: Optional[str]
    company_name: Optional[str]
    members: list
    is_topup: bool
    source_name: str
    page_num: int          # 1-based
    sliced: bool
    path: str = ""         # temp PDF on disk
    card_no: Optional[str] = None      # labelled card / UHID / membership number
    proposer: Optional[str] = None     # main insured (family head) on cards without an Employee ID
    member_name: Optional[str] = None
    insurer: Optional[str] = None
    tpa: Optional[str] = None
    # How the Employee ID was found: label (printed on the card), tracker, parser (fallback text
    # parser), ocr, or none. Drives the per-card confidence shown in the batch report.
    eid_source: str = "none"
    content_hash: str = ""            # fingerprint of the card's text, to spot duplicates

    @property
    def confidence(self) -> str:
        return confidence_for(self.eid_source, bool(self.card_no), bool(self.member_name or self.proposer or self.members))


@dataclass
class BatchResult:
    zip_path: str = ""
    zip_name: str = ""
    cards_scanned: int = 0
    files_written: int = 0
    files_processed: int = 0
    unmapped: List[str] = field(default_factory=list)
    failed_files: List[str] = field(default_factory=list)
    ocr_pages: int = 0


class BatchWorkspace:
    """A temp folder for one batch run. Card slices and the output ZIP live on disk, not in RAM."""

    PREFIX = "ecard_batch_"

    def __init__(self, base_dir: Optional[str] = None):
        self.base_dir = base_dir or tempfile.gettempdir()
        os.makedirs(self.base_dir, exist_ok=True)
        self.root = tempfile.mkdtemp(prefix=self.PREFIX, dir=self.base_dir)
        self.cards_dir = os.path.join(self.root, "cards")
        os.makedirs(self.cards_dir, exist_ok=True)
        self._n = 0

    def next_card_path(self) -> str:
        self._n += 1
        return os.path.join(self.cards_dir, f"{self._n:06d}.pdf")

    def zip_path(self, name: str) -> str:
        return os.path.join(self.root, name)

    def drop_cards(self) -> None:
        shutil.rmtree(self.cards_dir, ignore_errors=True)

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    @classmethod
    def purge_stale(cls, base_dir: Optional[str] = None, max_age_hours: float = 6.0, keep: Iterable[str] = ()) -> None:
        """Delete old batch folders (left behind by sessions that ended) so disk does not fill up."""
        base_dir = base_dir or tempfile.gettempdir()
        keep = {os.path.normcase(os.path.abspath(k)) for k in keep if k}
        cutoff = time.time() - max_age_hours * 3600
        try:
            names = os.listdir(base_dir)
        except OSError:
            return
        for name in names:
            if not name.startswith(cls.PREFIX):
                continue
            path = os.path.join(base_dir, name)
            if os.path.normcase(os.path.abspath(path)) in keep:
                continue
            try:
                if os.path.isdir(path) and os.path.getmtime(path) < cutoff:
                    shutil.rmtree(path, ignore_errors=True)
            except OSError:
                pass


def _write_card_pdf(src_doc, page_index: int, rect: Optional[fitz.Rect], out_path: str) -> None:
    """Copy one page (or one card of it) into its own PDF on disk.

    For a card cut out of a multi-card page, the text of the other cards is removed with
    redactions (a cropbox alone only hides it: it would still be selectable / extractable,
    so employee B's PDF would carry employee A's details). Images are left untouched because
    the card artwork is shared between all cards on the page.
    """
    out = fitz.open()
    try:
        out.insert_pdf(src_doc, from_page=page_index, to_page=page_index)
        if rect is not None:
            page = out[-1]
            full = page.rect
            if abs(rect.y0 - full.y0) > 0.5 or abs(rect.y1 - full.y1) > 0.5:
                for r in (fitz.Rect(full.x0, full.y0, full.x1, rect.y0),
                          fitz.Rect(full.x0, rect.y1, full.x1, full.y1)):
                    if r.height > 0.5:
                        page.add_redact_annot(r)
                page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE,
                                      graphics=fitz.PDF_REDACT_LINE_ART_NONE)
                page.set_cropbox(rect & page.mediabox)
        out.save(out_path, garbage=4, deflate=True)
    finally:
        out.close()


def scan_document(
    doc,
    source_name: str,
    workspace: BatchWorkspace,
    *,
    slice_pages: bool = True,
    merge_families: bool = True,
    tracker_map: Optional[Dict[str, str]] = None,
    ocr_text_for: Optional[Callable[[object, fitz.Rect], Optional[str]]] = None,
    fallback_parser: Optional[Callable[[str], object]] = None,
    default_company: Optional[str] = None,
) -> Tuple[List[CardUnit], int]:
    """Cut one PDF into card units, write each to disk, return light metadata only.

    Returns (units, ocr_calls).
    """
    units: List[CardUnit] = []
    ocr_calls = 0
    tracker_map = tracker_map or {}
    # Tracker card numbers may be written with or without hyphens; match on both forms.
    tracker_norm = {norm_card_no(k): v for k, v in tracker_map.items()}

    def _tracker_lookup(card_nos):
        for cn in card_nos:
            key = str(cn).strip().upper()
            if key in tracker_map:
                return tracker_map[key]
            if norm_card_no(key) in tracker_norm:
                return tracker_norm[norm_card_no(key)]
        return None

    clean_fn = re.sub(r'(\.PDF|_ECARD|_CARD|_FAMILY).*$', '', source_name.upper()).strip()

    for page_index in range(len(doc)):
        page = doc[page_index]
        rects = detect_card_boundaries_adaptive(page) if slice_pages else [fitz.Rect(page.rect)]

        slices = []
        for rect in rects:
            spatial_text = get_spatial_text_from_rect(page, rect)
            raw_text = page.get_text("text", clip=rect)
            eid, pol, comp, members, card_nos = extract_enhanced_ecard_metadata(spatial_text, raw_text)
            ident = extract_card_identity(f"{spatial_text}\n{raw_text}")
            if ident["card_no"]:
                card_nos = [ident["card_no"]] + list(card_nos)
            source = "label" if is_valid_eid(eid) else "none"

            if tracker_map:
                mapped = _tracker_lookup(card_nos)
                if not mapped and clean_fn in tracker_map:
                    mapped = tracker_map[clean_fn]
                if mapped:
                    eid = mapped
                    source = "tracker"

            # OCR only for scanned slices (no usable digital text). Running it on text pages
            # cost ~4-5 s and ~800 MB per process and never found an ID the text layer lacked.
            if not is_valid_eid(eid) and ocr_text_for is not None and len(raw_text.strip()) < OCR_MIN_TEXT_CHARS:
                ocr_calls += 1
                try:
                    ocr_text = ocr_text_for(page, rect)
                except Exception:
                    ocr_text = None
                if ocr_text:
                    raw_text = f"{raw_text}\n{ocr_text}"
                    eid, pol, comp, members, card_nos = extract_enhanced_ecard_metadata(spatial_text, ocr_text)
                    ident = extract_card_identity(f"{spatial_text}\n{raw_text}")
                    if ident["card_no"]:
                        card_nos = [ident["card_no"]] + list(card_nos)
                    mapped = _tracker_lookup(card_nos) if tracker_map else None
                    if mapped:
                        eid, source = mapped, "tracker"
                    elif is_valid_eid(eid):
                        source = "ocr"

            text = f"{spatial_text}\n{raw_text}"
            if fallback_parser is not None:
                try:
                    parsed = fallback_parser(text)
                except Exception:
                    parsed = None
            else:
                parsed = None
            if not eid and is_valid_eid(getattr(parsed, "emp_id", None)):
                source = "parser"
            eid = eid or getattr(parsed, "emp_id", None) or "UNKNOWN"
            if not is_valid_eid(eid):
                source = "none"
            ident = dict(ident, eid_source=source, hash=text_fingerprint(f"{spatial_text}\n{raw_text}"))
            pol = pol or getattr(parsed, "policy_no", None)
            comp = comp or getattr(parsed, "company_name", None) or default_company
            if not members:
                members = [parsed] if parsed is not None else []
            slices.append((rect, eid, pol, comp, members, is_topup_text(text), ident))

        # When merging into family files, a page whose cards all belong to one employee stays
        # a single full page (same look as before). Pages that mix employees are always cut.
        # Cards without any Employee ID only count as "one employee" when they share a proposer.
        if merge_families and len(slices) > 1:
            eids = {s[1] for s in slices}
            proposers = {s[6]["proposer"] for s in slices}
            same_emp = len(eids) == 1 and is_valid_eid(next(iter(eids)))
            same_family = (not any(is_valid_eid(e) for e in eids) and len(proposers) == 1
                           and next(iter(proposers)) is not None)
            if same_emp or same_family:
                rect0, eid, pol, comp, _, _, ident0 = slices[0]
                members = [m for s in slices for m in s[4]]
                ident0 = dict(ident0, hash=text_fingerprint("|".join(s[6]["hash"] for s in slices)))
                slices = [(None, eid, pol, comp, members, any(s[5] for s in slices), ident0)]

        sliced = len(slices) > 1
        for rect, eid, pol, comp, members, topup, ident in slices:
            path = workspace.next_card_path()
            _write_card_pdf(doc, page_index, rect if sliced else None, path)
            units.append(CardUnit(emp_id=eid, policy_no=pol, company_name=comp, members=members,
                                  is_topup=topup, source_name=source_name, page_num=page_index + 1,
                                  sliced=sliced, path=path, card_no=ident["card_no"],
                                  proposer=ident["proposer"], member_name=ident["member_name"],
                                  insurer=ident["insurer"], tpa=ident.get("tpa"),
                                  eid_source=ident.get("eid_source", "none"),
                                  content_hash=ident.get("hash", "")))
    release_pdf_caches()
    return units, ocr_calls


def release_pdf_caches() -> None:
    """Empty MuPDF's object store (it otherwise grows to ~256 MB of decoded fonts/images) and collect."""
    try:
        fitz.TOOLS.store_shrink(100)
    except Exception:
        pass
    gc.collect()


def safe_name(value: str, repl: str = "_") -> str:
    return re.sub(r'[\\/*?:"<>|]', repl, value)


def merge_unit_files(paths: List[str]) -> bytes:
    merged = fitz.open()
    try:
        for p in paths:
            with fitz.open(p) as src:
                merged.insert_pdf(src)
        return merged.tobytes(garbage=4, deflate=True)
    finally:
        merged.close()


NO_EID_FOLDER = "No_Employee_ID"
_FAMILY_CARD_GAP = 10  # family members' card numbers are issued together (e.g. ...185117, 118, 119)


def _card_core(card_no: Optional[str]) -> Optional[Tuple[Tuple[str, ...], int]]:
    """Split a card number into (the other digit groups, the longest digit group as int)."""
    groups = re.findall(r"\d+", card_no or "")
    if not groups:
        return None
    i = max(range(len(groups)), key=lambda k: len(groups[k]))
    if len(groups[i]) < 5:
        return None
    rest = tuple(g for k, g in enumerate(groups) if k != i and k < i)  # prefix groups only
    return rest, int(groups[i])


def _source_stem(name: str) -> str:
    return re.sub(r"\.pdf$", "", os.path.basename(name or "file"), flags=re.I)


def assign_output_groups(units: List[CardUnit], merge_families: bool) -> List[Tuple[str, bool, List[CardUnit]]]:
    """Decide which output file every card goes to. No card is ever left out.

    Returns [(label, has_employee_id, units)] in first-seen order.
    - Cards with an Employee ID (read, or mapped from the tracker) are grouped by it, as before.
    - Cards without one (e.g. Bajaj, ICICI GMC cards) are grouped by family head (proposer), but
      only within one file and one policy, and only with cards that are on the next page or whose
      card numbers were issued together. Two different employees who share a name therefore stay
      in separate files.
    - Anything else gets a file of its own, named by its card number, or by file + page.
    """
    out: List[Tuple[str, bool, List[CardUnit]]] = []
    by_eid: Dict[str, int] = {}
    # (source, policy, proposer) -> list of indexes into out
    fam_clusters: Dict[Tuple[str, str, str], List[int]] = {}

    for u in units:
        if is_valid_eid(u.emp_id):
            if merge_families and u.emp_id in by_eid:
                out[by_eid[u.emp_id]][2].append(u)
            else:
                by_eid[u.emp_id] = len(out)
                out.append((u.emp_id, True, [u]))
            continue

        if merge_families and u.proposer:
            key = (u.source_name, (u.policy_no or "").upper(), u.proposer)
            core = _card_core(u.card_no)
            target = None
            for idx in fam_clusters.get(key, []):
                members = out[idx][2]
                if any(m.page_num + 1 >= u.page_num >= m.page_num for m in members):
                    target = idx
                    break
                if core and any((c := _card_core(m.card_no)) and c[0] == core[0]
                                and abs(c[1] - core[1]) <= _FAMILY_CARD_GAP for m in members):
                    target = idx
                    break
            if target is not None:
                out[target][2].append(u)
            else:
                fam_clusters.setdefault(key, []).append(len(out))
                out.append((u.proposer, False, [u]))
            continue

        label = u.card_no or f"{_source_stem(u.source_name)}_page{u.page_num}"
        out.append((label, False, [u]))
    return out


def build_family_zip(
    units: List[CardUnit],
    zip_path: str,
    *,
    merge_families: bool,
    file_name_for: Callable[[str, list, CardUnit, bool], str],
    on_output: Optional[Callable[[str, bytes, list, CardUnit, bool], None]] = None,
    on_unassigned: Optional[Callable[[str, bytes, list, CardUnit, bool, List[CardUnit]], None]] = None,
    on_written: Optional[Callable[[str, str, bool, List[CardUnit]], None]] = None,
    progress: Optional[Callable[[float], None]] = None,
) -> Tuple[int, List[str]]:
    """Group units by employee, merge each family into one PDF and stream it into a ZIP on disk.

    Only one family's PDF is in memory at a time. Returns (files_written, unmapped_messages).

    on_output     called for every family file that has an Employee ID (save it by Employee ID)
    on_unassigned called for every file without one (save it by card number for the Review queue)
    on_written    called with (zip entry name, label, has_eid, units) for the batch report
    """
    unmapped: List[str] = []
    jobs = assign_output_groups(units, merge_families)
    written = 0
    used_names: Dict[str, int] = {}
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        for i, (eid, has_eid, members_units) in enumerate(jobs):
            if len(members_units) == 1:
                with open(members_units[0].path, "rb") as fh:
                    pdf_bytes = fh.read()
            else:
                pdf_bytes = merge_unit_files([u.path for u in members_units])
            metadata = [m for u in members_units for m in (u.members or [])]
            topup = any(u.is_topup for u in members_units)
            first = members_units[0]
            if has_eid:
                if on_output is not None:
                    on_output(eid, pdf_bytes, metadata, first, topup)
                name = file_name_for(eid, metadata, first, topup)
            else:
                # No Employee ID on the card: still delivered, in its own folder so a name is never
                # mistaken for an employee code. Stored separately (by card number) for the Review queue.
                if on_unassigned is not None:
                    on_unassigned(eid, pdf_bytes, metadata, first, topup, members_units)
                stem = re.sub(r"[^A-Za-z0-9\-]+", "_", eid).strip("_") or "card"
                name = f"{NO_EID_FOLDER}/{stem}{'_TOPUP' if topup else ''}.pdf"
            # Never silently overwrite an entry (e.g. per-card mode, or BASE and TOPUP of one employee)
            if name in used_names:
                used_names[name] += 1
                stem, ext = os.path.splitext(name)
                name = f"{stem}_{used_names[name]}{ext}"
            else:
                used_names[name] = 1
            zf.writestr(name, pdf_bytes)
            written += 1
            if on_written is not None:
                on_written(name, eid, has_eid, members_units)
            if not has_eid:
                pages = ", ".join(f"{_source_stem(m.source_name)} p{m.page_num}" for m in members_units[:6])
                more = f" +{len(members_units) - 6} more" if len(members_units) > 6 else ""
                unmapped.append(f"{name}: {len(members_units)} card(s) without an Employee ID ({pages}{more})")
            del pdf_bytes
            if i % 25 == 24:
                release_pdf_caches()
            if progress is not None and jobs:
                progress((i + 1) / len(jobs))
    return written, unmapped
