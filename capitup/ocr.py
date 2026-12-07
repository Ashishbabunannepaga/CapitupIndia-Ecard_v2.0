"""PaddleOCR, loaded only when a page has no digital text (it needs ~800 MB once it has run)."""

import logging

import numpy as np
import streamlit as st


# --- SAFE LAZY OCR LOADER (ZERO CLOUD CRASHES) ---
@st.cache_resource(show_spinner=False)
def load_ocr_engine():
    try:
        from paddleocr import PaddleOCR
        logging.getLogger('ppocr').setLevel(logging.ERROR)
        # paddleocr 2.7.x args. Angle classifier off (the .ocr() call uses cls=False anyway),
        # MKLDNN off and few threads to keep RAM inside Streamlit Community Cloud limits.
        return PaddleOCR(use_angle_cls=False, lang='en', show_log=False,
                         enable_mkldnn=False, cpu_threads=2, rec_batch_num=4)
    except Exception as e:
        logging.warning(f"PaddleOCR is unavailable in this environment (missing libGL or dependencies): {e}")
        return None

def make_lazy_ocr_reader():
    """OCR callback for scan_document. PaddleOCR (~800 MB once it has run) is only loaded the first
    time a page without any digital text turns up, never for ordinary text PDFs."""
    state = {"engine": None, "tried": False, "used": 0}

    def read(page, rect):
        if not state["tried"]:
            state["tried"] = True
            state["engine"] = load_ocr_engine()
        engine = state["engine"]
        if engine is None:
            return None
        pix = page.get_pixmap(clip=rect, dpi=150)
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, pix.n)
        if pix.n == 4: img = img[:, :, :3]
        img = np.ascontiguousarray(img[:, :, ::-1])  # RGB -> BGR for PaddleOCR
        del pix
        res = engine.ocr(img, cls=False)
        state["used"] += 1
        if res and res[0]:
            return " \n ".join([line[1][0] for line in res[0]])
        return None

    read.state = state
    return read
