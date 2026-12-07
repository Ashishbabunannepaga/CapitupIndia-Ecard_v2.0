"""Small helpers used by more than one page."""

from datetime import datetime

from capitup.db import get_db


def save_directory_entry(emp_id, name, email, policy_no, company_name=None, role="EMPLOYEE"):
    get_db().directory.update_one(
        {"emp_id": str(emp_id).strip().upper(), "policy_no": str(policy_no).strip().upper()},
        {"$set": {
            "emp_id": str(emp_id).strip().upper(), "name": str(name).strip(),
            "email": str(email).strip().lower(), "policy_no": str(policy_no).strip().upper(),
            "company_name": str(company_name).strip().upper() if company_name else "UNKNOWN_CORP",
            "role": role, "updated_at": datetime.utcnow(),
        }}, upsert=True)
