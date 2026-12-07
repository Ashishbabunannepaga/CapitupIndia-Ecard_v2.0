"""Tamper-evident audit trail.

Every entry stores a SHA-256 of the previous entry's hash plus its own content, so an edited or
deleted entry breaks the chain, which the Audit page checks.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime

import streamlit as st

from .db import get_db


def _digest(prev: str, entry: dict) -> str:
    body = json.dumps({k: entry[k] for k in ("ts", "user", "role", "action", "target", "details")},
                      sort_keys=True, default=str)
    return hashlib.sha256(f"{prev}|{body}".encode()).hexdigest()


def log(action: str, target: str = "", /, **details) -> None:
    """Record who did what. Never raises: an audit failure must not block HR's work."""
    try:
        db = get_db()
        last = db.audit.find_one(sort=[("ts", -1), ("_id", -1)], projection={"hash": 1})
        prev = (last or {}).get("hash", "GENESIS")
        now = datetime.utcnow()
        entry = {
            "ts": now.replace(microsecond=(now.microsecond // 1000) * 1000),  # Mongo keeps milliseconds
            "user": st.session_state.get("username", "SYSTEM"),
            "role": st.session_state.get("role", ""),
            "action": action,
            "target": str(target or ""),
            "details": {k: (v if isinstance(v, (int, float, bool, type(None))) else str(v)) for k, v in details.items()},
            "prev": prev,
        }
        entry["hash"] = _digest(prev, entry)
        db.audit.insert_one(entry)
    except Exception as e:
        logging.error("Audit log failed: %s", e)


def verify_chain(entries_oldest_first) -> tuple:
    """Return (ok, first_bad_index). Entries must be consecutive and oldest first."""
    prev = None
    for i, e in enumerate(entries_oldest_first):
        if prev is not None and e.get("prev") != prev:
            return False, i
        if _digest(e.get("prev", ""), e) != e.get("hash"):
            return False, i
        prev = e.get("hash")
    return True, -1
