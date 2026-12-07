"""Users, roles and what each role may see or do."""

from __future__ import annotations

import secrets as _secrets
import time
from datetime import datetime, timedelta
from typing import List, Optional

import pymongo
import streamlit as st
from werkzeug.security import check_password_hash, generate_password_hash

from .config import ALLOWED_DOMAINS
from .db import get_db

OWNER, OPS, CLIENT_ADMIN, CLIENT_VIEWER, AUDITOR, EMPLOYEE = (
    "OWNER", "OPS", "CLIENT_HR_ADMIN", "CLIENT_HR_VIEWER", "AUDITOR", "EMPLOYEE")

ROLE_LABELS = {
    OWNER: "Owner",
    OPS: "CapitUp Ops",
    CLIENT_ADMIN: "Client HR Admin",
    CLIENT_VIEWER: "Client HR Viewer",
    AUDITOR: "Auditor",
    EMPLOYEE: "Employee",
}
STAFF_ROLES = [OWNER, OPS, CLIENT_ADMIN, CLIENT_VIEWER, AUDITOR]
CLIENT_ROLES = {CLIENT_ADMIN, CLIENT_VIEWER}

ALL_PAGES = ["overview", "ingest", "file_ingest", "family", "review", "retrieve", "directory", "welcome",
             "launch", "reports", "audit", "admin", "health", "employee"]
ROLE_PAGES = {
    OWNER: set(ALL_PAGES),
    OPS: set(ALL_PAGES),
    CLIENT_ADMIN: {"overview", "retrieve", "directory", "reports", "employee"},
    CLIENT_VIEWER: {"overview", "retrieve", "directory"},
    AUDITOR: {"overview", "reports", "audit"},
    EMPLOYEE: {"employee"},
}
ROLE_ACTIONS = {
    OWNER: {"download", "send_email", "edit_cards", "approve", "manage_users", "edit_settings", "view_contacts"},
    OPS: {"download", "send_email", "edit_cards", "approve", "edit_settings", "view_contacts"},
    CLIENT_ADMIN: {"download", "view_contacts"},
    CLIENT_VIEWER: {"download"},
    AUDITOR: set(),
    EMPLOYEE: {"download"},
}


def normalise_role(role: Optional[str]) -> str:
    # Accounts created before roles existed were all "ADMIN" with full access; keep that.
    if role in (None, "", "ADMIN"):
        return OWNER
    return role


def role() -> str:
    return st.session_state.get("role", "")


def can(action: str) -> bool:
    return action in ROLE_ACTIONS.get(role(), set())


def can_see(page: str) -> bool:
    return page in ROLE_PAGES.get(role(), set())


def company_scope() -> Optional[List[str]]:
    """None = every company. A list = only these (client HR users)."""
    if role() in CLIENT_ROLES:
        return [c.strip().upper() for c in st.session_state.get("companies", []) if c]
    return None


def scope_filter(field: str = "company_name") -> dict:
    scope = company_scope()
    return {} if scope is None else {field: {"$in": scope}}


# --- ACCOUNTS -----------------------------------------------------------------------------------
def is_corporate_email(email: str) -> bool:
    if not email or "@" not in email:
        return False
    return email.strip().split("@")[-1].lower() in ALLOWED_DOMAINS


def find_user(username_or_email: str) -> Optional[dict]:
    clean = (username_or_email or "").strip()
    return get_db().users.find_one({"$or": [{"username": clean}, {"email": clean.lower()}]})


def check_password(user: Optional[dict], password: str) -> bool:
    return bool(user) and user.get("active", True) and check_password_hash(user["password_hash"], password)


def create_user(username, email, password, role_=OPS, companies=None, created_by="SELF") -> bool:
    try:
        get_db().users.insert_one({
            "username": username.strip(), "email": email.strip().lower(),
            "password_hash": generate_password_hash(password), "role": role_, "companies": companies or [],
            "active": True, "is_verified": True, "created_at": datetime.utcnow(), "created_by": created_by,
        })
        return True
    except pymongo.errors.DuplicateKeyError:
        return False


def start_session(user: dict) -> None:
    st.session_state.logged_in = True
    st.session_state.username = user["username"]
    st.session_state.user_email = user.get("email", "")
    st.session_state.role = normalise_role(user.get("role"))
    st.session_state.companies = user.get("companies", [])
    get_db().users.update_one({"_id": user["_id"]}, {"$set": {"last_login": datetime.utcnow()}})


def start_employee_session(emp: dict) -> None:
    st.session_state.logged_in = True
    st.session_state.username = emp.get("name") or emp["emp_id"]
    st.session_state.role = EMPLOYEE
    st.session_state.employee_id = emp["emp_id"]
    st.session_state.companies = [emp.get("company_name", "")]


def end_session() -> None:
    for k in ("logged_in", "username", "user_email", "role", "companies", "employee_id", "mfa_pending"):
        st.session_state.pop(k, None)


# --- ONE-TIME CODES -----------------------------------------------------------------------------
OTP_TTL = 300
OTP_MAX_PER_HOUR = 5


def new_otp() -> str:
    return str(_secrets.randbelow(900000) + 100000)


def otp_allowed(subject: str) -> bool:
    """At most 5 codes an hour for one person, so the mailbox cannot be flooded."""
    db = get_db()
    since = datetime.utcnow() - timedelta(hours=1)
    if db.otp_requests.count_documents({"subject": subject, "ts": {"$gte": since}}) >= OTP_MAX_PER_HOUR:
        return False
    db.otp_requests.insert_one({"subject": subject, "ts": datetime.utcnow()})
    return True


def remember_otp(slot: str, code: str, **payload) -> None:
    st.session_state[slot] = dict(payload, otp=code, expires_at=time.time() + OTP_TTL, tries=0)


def check_otp(slot: str, entered: str) -> Optional[dict]:
    """Returns the stored payload when the code is right; None otherwise (max 5 tries)."""
    data = st.session_state.get(slot)
    if not data or time.time() > data["expires_at"] or data["tries"] >= 5:
        return None
    data["tries"] += 1
    if _secrets.compare_digest(entered.strip(), data["otp"]):
        st.session_state.pop(slot, None)
        return data
    return None


def get_setting(key: str, default=None):
    doc = get_db().settings.find_one({"key": key})
    return doc["value"] if doc else default


def set_setting(key: str, value) -> None:
    get_db().settings.update_one({"key": key}, {"$set": {"value": value}}, upsert=True)
