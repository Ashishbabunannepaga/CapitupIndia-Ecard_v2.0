"""MongoDB access. The database holds metadata only; card PDFs live in R2 (free cluster = 512 MB)."""

from __future__ import annotations

import logging
import os

import pymongo
import streamlit as st
from pymongo import MongoClient

from .config import mongo_settings


@st.cache_resource(show_spinner=False)
def get_mongo_client():
    uri, _ = mongo_settings()
    if os.environ.get("CAPITUP_MONGOMOCK") == "1":  # local end-to-end tests only
        import mongomock
        return mongomock.MongoClient()
    return MongoClient(uri, tls=True, tlsAllowInvalidCertificates=True, serverSelectionTimeoutMS=15000)


def get_db():
    _, name = mongo_settings()
    return get_mongo_client()[name or "capitup"]


def _index(coll, keys, **kw):
    try:
        coll.create_index(keys, **kw)
    except Exception as e:  # an old index with other options must never stop the app
        logging.warning("Index %s on %s not created: %s", kw.get("name", keys), coll.name, e)


@st.cache_resource(show_spinner=False)
def init_db():
    """Create indexes once per process. Every call is safe to repeat."""
    db = get_db()
    A = pymongo.ASCENDING
    _index(db.users, "username", unique=True)
    _index(db.users, "email", unique=True, sparse=True)
    _index(db.ecards, [("policy_no", A), ("emp_id", A), ("card_type", A)], unique=True, name="unique_emp_card_type")
    _index(db.ecards, [("company_name", A), ("upload_date", A)])
    _index(db.ecards, "content_hash", sparse=True)
    _index(db.ecards, "insurer", sparse=True)
    _index(db.card_members, "emp_id")
    _index(db.card_members, "card_no")
    _index(db.directory, [("emp_id", A), ("policy_no", A)], unique=True)
    _index(db.directory, "company_name")
    _index(db.assets, "name", unique=True)
    _index(db.email_logs, "timestamp", expireAfterSeconds=604800)
    _index(db.email_logs, [("policy_no", A), ("status", A)])
    _index(db.campaign_stats, [("campaign_type", A), ("policy_no", A), ("month", A)], unique=True)
    _index(db.unassigned_cards, [("policy_no", A), ("card_key", A), ("card_type", A)], unique=True,
           name="unique_unassigned")
    _index(db.unassigned_cards, "card_nos")
    _index(db.unassigned_cards, "company_name")
    _index(db.batches, "started_at")
    _index(db.audit, "ts")
    _index(db.audit, [("action", A), ("ts", A)])
    _index(db.approvals, [("status", A), ("requested_at", A)])
    _index(db.pending_uploads, "created_at")
    _index(db.otp_requests, "ts", expireAfterSeconds=3600)
    return True
