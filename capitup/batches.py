"""Batch runs: temp workspaces on disk, the one-heavy-job lock, batch history and reports."""

from __future__ import annotations

import functools
import os
import shutil
import tempfile
import uuid
from datetime import datetime, timedelta
from typing import Optional

import pandas as pd
import streamlit as st
from pymongo import ReturnDocument

from .config import HEAVY_JOB_LOCK_MINUTES
from .db import get_db
from .pipeline.splitter import BatchWorkspace

BATCH_TMP_DIR = os.path.join(tempfile.gettempdir(), "capitup_ecard_batches")


# --- WORKSPACES (ZIPs live on disk; only their path is kept in the session) -----------------------
def _read_file_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


def new_batch_workspace():
    keep = [r.get("root") for k, r in st.session_state.items()
            if str(k).startswith("batch_result_") and isinstance(r, dict)]
    BatchWorkspace.purge_stale(BATCH_TMP_DIR, keep=keep)
    return BatchWorkspace(BATCH_TMP_DIR)


def drop_batch_result(name):
    res = st.session_state.pop(f"batch_result_{name}", None)
    if isinstance(res, dict) and res.get("root"):
        shutil.rmtree(res["root"], ignore_errors=True)


def store_batch_result(name, workspace, zip_path, zip_name, **summary):
    st.session_state[f"batch_result_{name}"] = dict(root=workspace.root, zip_path=zip_path, zip_name=zip_name, **summary)


def batch_file(name, label, path_key="zip_path", name_key="zip_name", mime="application/zip", on_click="ignore",
               type_="primary"):
    """Download button for a file of the last batch. The file is read only when clicked."""
    res = st.session_state.get(f"batch_result_{name}")
    if not res or not res.get(path_key):
        return None
    if not os.path.exists(res[path_key]):
        st.warning("The previous batch files have expired. Please process the files again.")
        st.session_state.pop(f"batch_result_{name}", None)
        return None
    size_mb = os.path.getsize(res[path_key]) / (1024 * 1024)
    st.download_button(f"{label} ({size_mb:.1f} MB)", data=functools.partial(_read_file_bytes, res[path_key]),
                       file_name=res[name_key], mime=mime, type=type_, width="stretch",
                       on_click=on_click, key=f"dl_{name}_{path_key}", icon=":material/download:")
    return res


def uploader_key(name):
    """Uploader keys are rotated after a batch so Streamlit drops the uploaded files from memory."""
    return f"{name}_{st.session_state.get(f'uploader_nonce_{name}', 0)}"


def reset_uploader(name):
    st.session_state[f"uploader_nonce_{name}"] = st.session_state.get(f"uploader_nonce_{name}", 0) + 1


# --- ONE HEAVY JOB AT A TIME ------------------------------------------------------------------------
def acquire_heavy_lock(owner: str, what: str) -> Optional[dict]:
    """Returns None when the lock is ours, else the running job's lock record.

    Two large batches at once can exceed the free container's memory, so they queue instead.
    """
    db = get_db()
    now = datetime.utcnow()
    try:
        db.locks.find_one_and_update(
            {"_id": "heavy_job", "$or": [{"expires_at": {"$lt": now}}, {"owner": owner}]},
            {"$set": {"owner": owner, "what": what, "since": now,
                      "expires_at": now + timedelta(minutes=HEAVY_JOB_LOCK_MINUTES)}},
            upsert=True, return_document=ReturnDocument.AFTER)
        return None
    except Exception:  # duplicate key on upsert = someone else holds a live lock
        return db.locks.find_one({"_id": "heavy_job"})


def release_heavy_lock(owner: str) -> None:
    get_db().locks.delete_one({"_id": "heavy_job", "owner": owner})


# --- BATCH HISTORY ----------------------------------------------------------------------------------
def new_batch_id() -> str:
    return datetime.utcnow().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]


def save_batch_record(batch_id: str, **fields) -> None:
    get_db().batches.update_one({"_id": batch_id}, {"$set": fields}, upsert=True)


def report_frame(rows: list) -> pd.DataFrame:
    cols = ["Output file", "Employee ID", "Insured / family head", "Card no", "Insurer", "TPA", "Card type",
            "Source file", "Pages", "Found by", "Confidence", "Saved to", "Note"]
    return pd.DataFrame(rows, columns=cols)
