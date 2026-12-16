"""CapitUp motion layer for Streamlit: one stylesheet (motion.css), injected once per run.

Streamlit strips <script> from markdown, so all motion is CSS.

The block is sent with st.markdown as the first element of the page, not with st.html: st.html
puts a style-only block in Streamlit's event container, which the browser applies a few frames
after the page content has painted, so every entrance animation would start late and make the
content blink (measured: about 70 ms visible, then hidden, then faded back in). As the first
element in the main flow, the rules are in place before any content mounts. motion.css hides the
empty row this element would otherwise leave.
"""
from functools import lru_cache
from pathlib import Path

import streamlit as st

MOTION_CSS_PATH = Path(__file__).with_name("motion.css")
MOTION_STYLE_ID = "cu-motion"


@lru_cache(maxsize=1)
def motion_style_block() -> str:
    css = MOTION_CSS_PATH.read_text(encoding="utf-8")
    return f'<style id="{MOTION_STYLE_ID}">\n{css}\n</style>'


def inject_motion_css() -> None:
    """Call once per script run, right after st.set_page_config()."""
    st.markdown(motion_style_block(), unsafe_allow_html=True)
