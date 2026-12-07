"""Maker-checker: risky actions need a second person's approval before they run.

Covered actions
- DELETE_CARD         an approver's click deletes the card (and its versions)
- REMOVE_EMPLOYEE     deletes the employee's cards, members and directory entry (privacy purge)
- BULK_EMAIL          lets the requester send one welcome-kit batch above the approval threshold
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from bson import ObjectId

from . import audit, storage
from .db import get_db

BULK_EMAIL_THRESHOLD = 25   # sends above this many e-mails in one go need approval
APPROVAL_VALID_HOURS = 24


def request(action: str, target: str, requested_by: str, reason: str = "", **params) -> str:
    doc = {"action": action, "target": target, "params": params, "reason": reason, "status": "PENDING",
           "requested_by": requested_by, "requested_at": datetime.utcnow()}
    _id = get_db().approvals.insert_one(doc).inserted_id
    audit.log("APPROVAL_REQUESTED", target, action=action, reason=reason)
    return str(_id)


def pending(exclude_requester: Optional[str] = None) -> list:
    q = {"status": "PENDING"}
    rows = list(get_db().approvals.find(q).sort("requested_at", -1).limit(200))
    return [r for r in rows if r["requested_by"] != exclude_requester] if exclude_requester else rows


def mine(requester: str) -> list:
    return list(get_db().approvals.find({"requested_by": requester}).sort("requested_at", -1).limit(50))


def decide(approval_id: str, approver: str, approve: bool) -> str:
    """Approve or reject. Approved deletions run immediately. Returns a short result message."""
    db = get_db()
    doc = db.approvals.find_one({"_id": ObjectId(approval_id), "status": "PENDING"})
    if not doc:
        return "This request was already decided."
    if doc["requested_by"] == approver:
        return "You cannot approve your own request."
    status = "APPROVED" if approve else "REJECTED"
    result = ""
    if approve and doc["action"] == "DELETE_CARD":
        p = doc["params"]
        ok = storage.delete_card(p["emp_id"], p["policy_no"], p["card_type"])
        result = "Card deleted." if ok else "The card was already gone."
    elif approve and doc["action"] == "REMOVE_EMPLOYEE":
        p = doc["params"]
        n = 0
        for row in list(db.ecards.find({"emp_id": p["emp_id"], "policy_no": p["policy_no"]}, {"card_type": 1})):
            n += storage.delete_card(p["emp_id"], p["policy_no"], row["card_type"])
        db.directory.delete_many({"emp_id": p["emp_id"], "policy_no": p["policy_no"]})
        db.card_members.delete_many({"emp_id": p["emp_id"], "policy_no": p["policy_no"]})
        result = f"Employee removed ({n} card(s))."
    elif approve and doc["action"] == "BULK_EMAIL":
        result = "The requester can now send this batch for the next 24 hours."
    db.approvals.update_one({"_id": doc["_id"]}, {"$set": {
        "status": status, "decided_by": approver, "decided_at": datetime.utcnow(), "result": result}})
    audit.log(f"APPROVAL_{status}", doc["target"], action=doc["action"], result=result)
    return result or f"Request {status.lower()}."


def bulk_email_approved(requester: str, policy_no: str, count: int) -> bool:
    since = datetime.utcnow() - timedelta(hours=APPROVAL_VALID_HOURS)
    doc = get_db().approvals.find_one({
        "action": "BULK_EMAIL", "requested_by": requester, "status": "APPROVED",
        "decided_at": {"$gte": since}, "params.policy_no": policy_no or "ALL", "params.count": {"$gte": count}})
    return doc is not None


def consume_bulk_email(requester: str, policy_no: str) -> None:
    get_db().approvals.update_many(
        {"action": "BULK_EMAIL", "requested_by": requester, "status": "APPROVED", "params.policy_no": policy_no or "ALL"},
        {"$set": {"status": "USED", "used_at": datetime.utcnow()}})
