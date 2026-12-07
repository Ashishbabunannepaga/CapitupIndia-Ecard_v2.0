"""System health: is everything reachable, and how close are we to the free-tier limits?"""

import importlib.util
import os
import shutil
import smtplib

import streamlit as st

from capitup import __version__, audit, auth, storage, ui
from capitup.batches import BATCH_TMP_DIR
from capitup.config import MONGO_FREE_TIER_MB, smtp_settings
from capitup.db import get_db

STREAMLIT_RAM_MB = 2700  # Community Cloud's upper memory limit


def _rss_mb():
    try:
        with open("/proc/self/status") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    return None


@st.cache_data(ttl=3600, show_spinner=False)
def _r2_usage():
    """Total size in R2 (walks the bucket listing; cached for an hour to save list calls)."""
    client = storage._r2_client()
    if client is None:
        return None
    total, n = 0, 0
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=storage.bucket()):
        for o in page.get("Contents", []):
            total += o["Size"]
            n += 1
    return total, n


def _row(ok, title, detail):
    icon = ":material/check_circle:" if ok is True else (":material/warning:" if ok is None else ":material/error:")
    c1, c2 = st.columns([1.2, 3])
    c1.markdown(f"{icon} **{title}**")
    c2.write(detail)


def render():
    ui.page_header("System health", f"Connections and free-tier usage · app version {__version__}")
    db = get_db()
    with st.container(border=True):
        st.markdown("**Connections**")
        try:
            db.command("ping")
            reachable = True
        except Exception as e:
            reachable = False
            _row(False, "Database", f"Not reachable: {e}")
        if reachable:
            try:
                stats = db.command("dbStats")
                used = (stats.get("dataSize", 0) + stats.get("indexSize", 0)) / 1024 / 1024
                share = used / MONGO_FREE_TIER_MB
                state = True if share < 0.8 else (None if share < 0.95 else False)
                _row(state, "Database",
                     f"Reachable · {used:,.0f} MB of {MONGO_FREE_TIER_MB} MB free-tier storage used ({share:.0%})")
                st.progress(min(share, 1.0))
            except Exception:
                _row(True, "Database", "Reachable · storage size not available")

        if storage.r2_enabled():
            try:
                storage._r2_client().head_bucket(Bucket=storage.bucket())
                _row(True, "Cloud storage (R2)", f"Reachable · bucket {storage.bucket()}")
            except Exception as e:
                _row(False, "Cloud storage (R2)", f"Not reachable: {e}")
        else:
            _row(None, "Cloud storage (R2)", "Not configured: card PDFs are kept in the database, which fills the "
                                             "512 MB free tier quickly. Add an [r2] section to the secrets.")
        cfg = smtp_settings()
        _row(bool(cfg) or None, "E-mail (SMTP)", f"{cfg.get('server')}:{cfg.get('port')}" if cfg else "Not configured")
        if cfg and st.button("Test e-mail connection", icon=":material/outgoing_mail:"):
            try:
                port = int(cfg["port"])
                server = smtplib.SMTP_SSL(cfg["server"], port, timeout=15) if port == 465 else smtplib.SMTP(cfg["server"], port, timeout=15)
                with server:
                    if port != 465:
                        server.starttls()
                    server.login(cfg["username"], cfg["password"])
                st.success("Signed in to the mail server.")
            except Exception as e:
                st.error(f"Mail server sign-in failed: {e}")
        has_ocr = importlib.util.find_spec("paddleocr") is not None
        _row(has_ocr or None, "OCR for scanned pages", "Installed (loads only when a scanned page appears)" if has_ocr
             else "Not installed: scanned pages without text cannot be read")

    with st.container(border=True):
        st.markdown("**Free-tier usage**")
        rss = _rss_mb()
        if rss:
            _row(rss < STREAMLIT_RAM_MB * 0.7 or None, "App memory", f"{rss:,.0f} MB of about {STREAMLIT_RAM_MB:,} MB")
            st.progress(min(rss / STREAMLIT_RAM_MB, 1.0))
        usage = _r2_usage() if storage.r2_enabled() else None
        if usage:
            gb = usage[0] / 1024 ** 3
            _row(gb < 8 or None, "Cloud storage", f"{gb:,.2f} GB in {usage[1]:,} files of the 10 GB free tier")
            st.progress(min(gb / 10, 1.0))
        os.makedirs(BATCH_TMP_DIR, exist_ok=True)
        tmp = sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(BATCH_TMP_DIR) for f in fs) / 1024 / 1024
        free = shutil.disk_usage(BATCH_TMP_DIR).free / 1024 ** 3
        _row(True, "Temporary batch files", f"{tmp:,.0f} MB (cleared after 6 hours) · {free:,.1f} GB disk free")
        lock = db.locks.find_one({"_id": "heavy_job"})
        _row(True, "Large-batch lock", f"Held by {lock['owner']} ({lock['what']}) since {lock['since']:%H:%M} UTC"
             if lock else "Free")

    with st.container(border=True):
        st.markdown("**Cards waiting to upload**")
        n = db.pending_uploads.count_documents({})
        if not n:
            st.write("None. Every card is in cloud storage.")
        else:
            st.write(f"{n} card(s) are kept safe in the database until cloud storage accepts them.")
            if auth.can("edit_settings") and st.button("Retry now", type="primary", icon=":material/cloud_upload:"):
                done, left = storage.retry_pending_uploads()
                audit.log("PENDING_UPLOADS_RETRIED", "", uploaded=done, left=left)
                st.success(f"{done} uploaded, {left} still waiting.")
