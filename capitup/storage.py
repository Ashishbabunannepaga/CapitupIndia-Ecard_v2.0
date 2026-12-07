"""Card storage: Cloudflare R2 for PDFs, MongoDB for metadata.

Rules (free tier): PDFs go to R2. MongoDB only holds a PDF briefly when an R2 upload failed
(pending_uploads, retried automatically) or when R2 is not configured at all (legacy mode).
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from typing import Dict, Iterable, Iterator, List, Optional, Tuple

import streamlit as st
from bson.binary import Binary

from .config import SIGNED_LINK_SECONDS, r2_settings
from .db import get_db

_ILLEGAL = r'[\\/*?:"<>|]'
MAX_VERSIONS = 3


# --- R2 CLIENT ---------------------------------------------------------------------------------
@st.cache_resource(show_spinner=False)
def _r2_client():
    cfg = r2_settings()
    if not cfg:
        return None
    import boto3
    from botocore.client import Config
    return boto3.client(
        "s3",
        endpoint_url=f"https://{cfg['account_id']}.r2.cloudflarestorage.com",
        aws_access_key_id=cfg["access_key_id"],
        aws_secret_access_key=cfg["secret_access_key"],
        region_name="auto",
        config=Config(signature_version="s3v4", region_name="auto", retries={"max_attempts": 3, "mode": "standard"}),
    )


def r2_enabled() -> bool:
    return _r2_client() is not None


def bucket() -> str:
    return r2_settings().get("bucket_name", "")


def r2_put(key: str, data: bytes, content_type: str = "application/pdf", attempts: int = 3) -> bool:
    client = _r2_client()
    if client is None:
        return False
    for i in range(attempts):
        try:
            client.put_object(Bucket=bucket(), Key=key, Body=data, ContentType=content_type)
            return True
        except Exception as e:
            logging.warning("R2 upload %s failed (try %d/%d): %s", key, i + 1, attempts, e)
            time.sleep(0.5 * (2 ** i))
    return False


def r2_get(key: str) -> Optional[bytes]:
    client = _r2_client()
    if client is None:
        return None
    try:
        return client.get_object(Bucket=bucket(), Key=key)["Body"].read()
    except Exception as e:
        logging.warning("R2 read %s failed: %s", key, e)
        return None


def r2_delete(key: str) -> None:
    client = _r2_client()
    if client is not None and key:
        try:
            client.delete_object(Bucket=bucket(), Key=key)
        except Exception as e:
            logging.warning("R2 delete %s failed: %s", key, e)


def r2_copy(src: str, dst: str) -> bool:
    client = _r2_client()
    if client is None:
        return False
    try:
        client.copy_object(Bucket=bucket(), Key=dst, CopySource={"Bucket": bucket(), "Key": src})
        return True
    except Exception as e:
        logging.warning("R2 copy %s -> %s failed: %s", src, dst, e)
        return False


def signed_link(key: str, file_name: str, seconds: int = SIGNED_LINK_SECONDS) -> Optional[str]:
    """A download link straight from R2 that expires. The file never passes through the app."""
    client = _r2_client()
    if client is None or not key:
        return None
    try:
        return client.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket(), "Key": key,
                    "ResponseContentDisposition": f'attachment; filename="{file_name}"'},
            ExpiresIn=seconds,
        )
    except Exception as e:
        logging.warning("Signed link for %s failed: %s", key, e)
        return None


def upload_export(local_path: str, name: str) -> Optional[str]:
    """Put a generated ZIP/report in exports/ and return its R2 key. Old exports are cleared."""
    client = _r2_client()
    if client is None:
        return None
    key = f"exports/{datetime.utcnow():%Y%m%d%H%M%S}_{re.sub(r'[^A-Za-z0-9_.-]', '_', name)}"
    try:
        client.upload_file(local_path, bucket(), key)
    except Exception as e:
        logging.warning("Export upload failed: %s", e)
        return None
    _purge_old_exports(client)
    return key


def _purge_old_exports(client, max_age_hours: int = 24) -> None:
    try:
        cutoff = time.time() - max_age_hours * 3600
        resp = client.list_objects_v2(Bucket=bucket(), Prefix="exports/", MaxKeys=200)
        old = [{"Key": o["Key"]} for o in resp.get("Contents", []) if o["LastModified"].timestamp() < cutoff]
        if old:
            client.delete_objects(Bucket=bucket(), Delete={"Objects": old})
    except Exception as e:
        logging.warning("Export clean-up failed: %s", e)


# --- KEYS --------------------------------------------------------------------------------------
def _clean(value, fallback: str) -> str:
    v = re.sub(_ILLEGAL, "", str(value or "").strip().upper()).strip().replace(" ", "_")
    return v or fallback


def card_key(company: str, policy: str, card_type: str, emp_id: str) -> str:
    safe_emp = re.sub(_ILLEGAL, "_", str(emp_id).strip().upper())
    return f"ecards/{_clean(company, 'UNKNOWN_COMPANY')}/{_clean(policy, 'UNKNOWN_POLICY')}/{card_type}/{safe_emp}.pdf"


def unassigned_key(company: str, policy: str, card_type: str, card_key_: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9\-]", "_", card_key_)
    return f"ecards/{_clean(company, 'UNKNOWN_COMPANY')}/{_clean(policy, 'UNKNOWN_POLICY')}/{card_type}/_unassigned/{safe}.pdf"


# --- STORING ONE PDF ---------------------------------------------------------------------------
def _store_pdf(key: str, pdf_bytes: bytes) -> Tuple[str, dict]:
    """Returns (status, fields for the metadata record). status: R2, PENDING or DB."""
    if r2_enabled():
        if r2_put(key, pdf_bytes):
            get_db().pending_uploads.delete_one({"key": key})
            return "R2", {"r2_key": key, "storage_status": "R2"}
        # Keep the card instead of losing it: parked in MongoDB until an automatic retry succeeds.
        get_db().pending_uploads.update_one(
            {"key": key}, {"$set": {"key": key, "pdf": Binary(pdf_bytes), "created_at": datetime.utcnow()}}, upsert=True)
        return "PENDING", {"r2_key": key, "storage_status": "PENDING"}
    return "DB", {"pdf_binary": Binary(pdf_bytes), "storage_status": "DB"}


def _read_pdf(row: dict) -> Optional[bytes]:
    key = row.get("r2_key")
    if key and r2_enabled():
        if row.get("storage_status") != "PENDING":
            data = r2_get(key)
            if data:
                return data
        pend = get_db().pending_uploads.find_one({"key": key})
        if pend:
            return bytes(pend["pdf"])
        return None
    if row.get("pdf_binary") is not None:
        return bytes(row["pdf_binary"])
    return None


def retry_pending_uploads(limit: int = 200) -> Tuple[int, int]:
    """Push parked PDFs to R2. Returns (uploaded, still_pending)."""
    if not r2_enabled():
        return 0, get_db().pending_uploads.count_documents({})
    db = get_db()
    done = 0
    for p in db.pending_uploads.find().limit(limit):
        if r2_put(p["key"], bytes(p["pdf"]), attempts=2):
            db.pending_uploads.delete_one({"_id": p["_id"]})
            db.ecards.update_many({"r2_key": p["key"]}, {"$set": {"storage_status": "R2"}})
            db.unassigned_cards.update_many({"r2_key": p["key"]}, {"$set": {"storage_status": "R2"}})
            done += 1
    return done, db.pending_uploads.count_documents({})


# --- CARDS WITH AN EMPLOYEE ID -----------------------------------------------------------------
def save_card(emp_id, pdf_bytes, username, family_members, policy_no="UNKNOWN", card_type="BASE",
              company_name=None, *, insurer=None, tpa=None, card_no=None, content_hash="", batch_id=None) -> str:
    """Save (or replace) one employee's card. Returns R2 / PENDING / DB / UNCHANGED.

    A replaced card is kept as a version (the last 3) so it can be restored.
    """
    db = get_db()
    clean_emp = str(emp_id).strip().upper()
    clean_pol = str(policy_no).strip().upper()
    clean_comp = str(company_name).strip().upper() if company_name else "UNKNOWN_COMPANY"
    key = card_key(clean_comp, clean_pol, card_type, clean_emp)
    ident = {"emp_id": clean_emp, "policy_no": clean_pol, "card_type": card_type}
    existing = db.ecards.find_one(ident, {"pdf_binary": 0})

    if existing and content_hash and existing.get("content_hash") == content_hash and existing.get("r2_key") == key \
            and existing.get("storage_status") in ("R2", None):
        db.ecards.update_one(ident, {"$set": {"last_seen": datetime.utcnow(), "last_batch": batch_id}})
        return "UNCHANGED"

    versions = list((existing or {}).get("versions", []))
    if existing and existing.get("r2_key") and r2_enabled() and existing.get("storage_status", "R2") == "R2":
        vkey = f"versions/{existing['r2_key'][len('ecards/'):-4]}/{datetime.utcnow():%Y%m%d%H%M%S}.pdf"
        if r2_copy(existing["r2_key"], vkey):
            versions.insert(0, {"r2_key": vkey, "replaced_at": datetime.utcnow(), "replaced_by": username,
                                "content_hash": existing.get("content_hash", "")})
            for old in versions[MAX_VERSIONS:]:
                r2_delete(old.get("r2_key"))
            versions = versions[:MAX_VERSIONS]

    status, store_fields = _store_pdf(key, pdf_bytes)
    payload = dict(ident, company_name=clean_comp, uploaded_by=username, upload_date=datetime.utcnow(),
                   email_sent=False, insurer=insurer, tpa=tpa, card_no=card_no, content_hash=content_hash,
                   last_batch=batch_id, versions=versions, **store_fields)
    update = {"$set": payload}
    if "pdf_binary" not in store_fields:
        update["$unset"] = {"pdf_binary": ""}
    db.ecards.update_one(ident, update, upsert=True)

    db.card_members.delete_many({"emp_id": clean_emp, "policy_no": clean_pol, "policy_type": card_type})
    docs = [{"emp_id": clean_emp, "name": getattr(m, "name", None), "policy_no": clean_pol, "policy_type": card_type,
             "card_no": getattr(m, "card_no", None), "relationship": getattr(m, "relationship", None),
             "age": getattr(m, "age", None), "valid_up_to": getattr(m, "valid_up_to", None),
             "company_name": clean_comp} for m in (family_members or [])]
    if docs:
        db.card_members.insert_many(docs)
    return status


def get_cards(emp_id, policy_no=None, company_scope: Optional[List[str]] = None) -> Tuple[List[dict], List[str]]:
    """All cards of one employee. Returns (cards, errors); errors name cards that could not be read."""
    db = get_db()
    q = {"emp_id": str(emp_id).strip().upper()}
    if policy_no:
        q["policy_no"] = str(policy_no).strip().upper()
    if company_scope is not None:
        q["company_name"] = {"$in": company_scope}
    cards, errors = [], []
    for row in db.ecards.find(q):
        data = _read_pdf(row)
        label = f"{row['card_type']} {row['policy_no']}"
        if data:
            cards.append({"card_type": row["card_type"], "policy_no": row["policy_no"], "pdf_data": data,
                          "company_name": row.get("company_name", "UNKNOWN"), "r2_key": row.get("r2_key"),
                          "upload_date": row.get("upload_date", datetime.utcnow()), "insurer": row.get("insurer"),
                          "versions": row.get("versions", []), "emp_id": row["emp_id"]})
        else:
            errors.append(label)
    return cards, errors


def iter_bulk_cards(emp_ids: Iterable[str], policy_no=None, company_scope=None) -> Iterator[Tuple[dict, Optional[bytes]]]:
    """Yield (record, pdf) one card at a time, so a bulk ZIP never holds every PDF in memory."""
    q = {"emp_id": {"$in": list(emp_ids)}}
    if policy_no:
        q["policy_no"] = str(policy_no).strip().upper()
    if company_scope is not None:
        q["company_name"] = {"$in": company_scope}
    for row in get_db().ecards.find(q, {"pdf_binary": 0}):
        full = row if row.get("r2_key") else get_db().ecards.find_one({"_id": row["_id"]})
        yield row, _read_pdf(full)


def delete_card(emp_id: str, policy_no: str, card_type: str) -> bool:
    db = get_db()
    ident = {"emp_id": emp_id, "policy_no": policy_no, "card_type": card_type}
    row = db.ecards.find_one(ident, {"pdf_binary": 0})
    if not row:
        return False
    for v in row.get("versions", []):
        r2_delete(v.get("r2_key"))
    r2_delete(row.get("r2_key"))
    db.pending_uploads.delete_one({"key": row.get("r2_key")})
    db.ecards.delete_one(ident)
    db.card_members.delete_many({"emp_id": emp_id, "policy_no": policy_no, "policy_type": card_type})
    return True


def restore_version(emp_id: str, policy_no: str, card_type: str, version_key: str, username: str) -> bool:
    db = get_db()
    row = db.ecards.find_one({"emp_id": emp_id, "policy_no": policy_no, "card_type": card_type}, {"pdf_binary": 0})
    data = r2_get(version_key)
    if not row or not data:
        return False
    members = [_Member(m) for m in db.card_members.find(
        {"emp_id": emp_id, "policy_no": policy_no, "policy_type": card_type})]
    save_card(emp_id, data, username, members, policy_no, card_type, row.get("company_name"),
              insurer=row.get("insurer"), tpa=row.get("tpa"), card_no=row.get("card_no"))
    return True


class _Member:
    """A stored member row, in the shape save_card expects."""

    def __init__(self, doc: dict):
        for f in ("name", "card_no", "relationship", "age", "valid_up_to"):
            setattr(self, f, doc.get(f))


# --- CARDS WITHOUT AN EMPLOYEE ID ----------------------------------------------------------------
def _norm_card(value) -> str:
    return re.sub(r"[\s\-/]", "", str(value or "")).upper()


def save_unassigned(label: str, pdf_bytes: bytes, members_meta: list, units: list, *, policy_no, company_name,
                    card_type, username, batch_id=None) -> str:
    """Store a card that printed no Employee ID, keyed by policy + family head's card number."""
    first = units[0]
    card_nos = sorted({_norm_card(c) for c in
                       [u.card_no for u in units] + [getattr(m, "card_no", None) for m in members_meta] if c})
    key_id = _norm_card(first.card_no) or re.sub(r"[^A-Z0-9]", "_", str(label).upper())
    pol = str(policy_no or "UNKNOWN_POLICY").strip().upper()
    comp = str(company_name or "UNKNOWN_COMPANY").strip().upper()
    r2k = unassigned_key(comp, pol, card_type, key_id)
    status, fields = _store_pdf(r2k, pdf_bytes)
    names = sorted({n for n in [u.member_name for u in units] + [getattr(m, "name", None) for m in members_meta] if n})
    doc = {"policy_no": pol, "card_key": key_id, "card_type": card_type, "company_name": comp,
           "proposer": first.proposer or label, "member_names": names, "card_nos": card_nos,
           "insurer": first.insurer, "tpa": getattr(first, "tpa", None), "source": first.source_name,
           "pages": [u.page_num for u in units], "uploaded_by": username, "last_batch": batch_id,
           "status": "UNASSIGNED", "updated_at": datetime.utcnow(), **fields}
    get_db().unassigned_cards.update_one(
        {"policy_no": pol, "card_key": key_id, "card_type": card_type},
        {"$set": doc, "$setOnInsert": {"created_at": datetime.utcnow()}}, upsert=True)
    return status


def unassigned_pdf(doc: dict) -> Optional[bytes]:
    return _read_pdf(doc)


def assign_unassigned(doc_id, emp_id: str, username: str) -> bool:
    """File an unassigned card under an Employee ID: saved to its normal place, then removed here."""
    db = get_db()
    doc = db.unassigned_cards.find_one({"_id": doc_id})
    if not doc:
        return False
    data = _read_pdf(doc)
    if not data:
        return False

    members = [_Member({"name": n}) for n in doc.get("member_names", [])]
    save_card(emp_id, data, username, members, doc["policy_no"], doc["card_type"], doc["company_name"],
              insurer=doc.get("insurer"), tpa=doc.get("tpa"), card_no=(doc.get("card_nos") or [None])[0])
    if doc.get("r2_key"):
        r2_delete(doc["r2_key"])
        db.pending_uploads.delete_one({"key": doc["r2_key"]})
    db.unassigned_cards.delete_one({"_id": doc_id})
    return True


def auto_assign_from_map(card_to_emp: Dict[str, str], username: str, policy_no: Optional[str] = None) -> int:
    """Assign every waiting card whose card number appears in a Card No -> Employee ID map."""
    if not card_to_emp:
        return 0
    norm = {_norm_card(k): str(v).strip().upper() for k, v in card_to_emp.items() if k and v}
    q = {"card_nos": {"$in": list(norm)}}
    if policy_no:
        q["policy_no"] = str(policy_no).strip().upper()
    n = 0
    for doc in list(get_db().unassigned_cards.find(q, {"pdf_binary": 0})):
        emp = next((norm[c] for c in doc.get("card_nos", []) if c in norm), None)
        if emp and assign_unassigned(doc["_id"], emp, username):
            n += 1
    return n


# --- DISCOVERY -----------------------------------------------------------------------------------
@st.cache_data(ttl=300, show_spinner=False)
def live_tenants_and_policies() -> Dict[str, List[str]]:
    """Companies and their policies, from the database (cheap; one aggregation)."""
    found: Dict[str, List[str]] = {}
    try:
        for rec in get_db().ecards.aggregate([{"$group": {"_id": {"c": "$company_name", "p": "$policy_no"}}}]):
            c, p = rec["_id"].get("c"), rec["_id"].get("p")
            if c and c not in ("UNKNOWN_COMPANY", "GENERAL_CORP"):
                c = c.replace("_", " ").strip().upper()
                found.setdefault(c, [])
                if p and p not in ("UNKNOWN_POLICY", "UNKNOWN") and p not in found[c]:
                    found[c].append(p.strip().upper())
    except Exception as e:
        logging.error("Tenant discovery failed: %s", e)
    return found
