"""Directory: employees and insured members, with filters, paging and Excel export."""

import re

import pandas as pd
import streamlit as st

from capitup import approvals, auth, ui
from capitup.db import get_db
from capitup.tabular import to_xlsx

PAGE = 50


def _filters(coll, prefix):
    db = get_db()
    base = auth.scope_filter()
    c1, c2, c3 = st.columns([1.3, 1.3, 1.4])
    comps = sorted(x for x in db[coll].distinct("company_name", base) if x)
    comp = c1.selectbox("Company", ["All"] + comps, key=f"{prefix}_c")
    q = dict(base)
    if comp != "All":
        q["company_name"] = comp
    pols = sorted(x for x in db[coll].distinct("policy_no", q) if x)
    pol = c2.selectbox("Policy", ["All"] + pols, key=f"{prefix}_p")
    if pol != "All":
        q["policy_no"] = pol
    term = c3.text_input("Search name or ID", key=f"{prefix}_s")
    if term.strip():
        rx = {"$regex": re.escape(term.strip()), "$options": "i"}
        q["$or"] = [{"name": rx}, {"emp_id": rx}]
    return q


def _pager(total, key):
    pages = max(1, -(-total // PAGE))
    c1, c2 = st.columns([1, 4])
    page = c1.number_input(f"Page (of {pages})", 1, pages, 1, key=key) if pages > 1 else 1
    c2.caption(f"{total:,} record(s) · page {page} of {pages}")
    return (page - 1) * PAGE


def _employees():
    db = get_db()
    q = _filters("directory", "dir")
    total = db.directory.count_documents(q)
    if not total:
        ui.empty_state("No employees yet", "Sync a mapping sheet on the Welcome kit page to build the directory.")
        return
    skip = _pager(total, "dir_page")
    rows = list(db.directory.find(q, {"_id": 0, "emp_id": 1, "name": 1, "email": 1, "company_name": 1, "policy_no": 1})
                .sort("emp_id", 1).skip(skip).limit(PAGE))
    ids = [r["emp_id"] for r in rows]
    counts = {}
    for r in db.ecards.aggregate([{"$match": {"emp_id": {"$in": ids}}}, {"$group": {"_id": "$emp_id", "n": {"$sum": 1}}}]):
        counts[r["_id"]] = r["n"]
    show = auth.can("view_contacts") and st.toggle("Show full e-mail addresses", key="dir_show_mail")
    df = pd.DataFrame(rows, columns=["emp_id", "name", "email", "company_name", "policy_no"])
    df["cards"] = df["emp_id"].map(counts).fillna(0).astype(int)
    if not show:
        df["email"] = df["email"].map(ui.mask_email)
    st.dataframe(df.rename(columns={"emp_id": "Employee ID", "name": "Name", "email": "E-mail", "company_name": "Company",
                                    "policy_no": "Policy", "cards": "Cards"}), hide_index=True, width="stretch")
    if auth.can("download"):
        if st.button("Prepare Excel of all matching employees", icon=":material/table:", key="dir_x"):
            allrows = list(db.directory.find(q, {"_id": 0, "emp_id": 1, "name": 1, "email": 1, "company_name": 1,
                                                 "policy_no": 1}).limit(50000))
            out = pd.DataFrame(allrows)
            if not show and "email" in out:
                out["email"] = out["email"].map(ui.mask_email)
            st.download_button("Download directory.xlsx", to_xlsx(out, "Directory"), file_name="Directory.xlsx",
                               type="primary", icon=":material/download:")
    if auth.can("edit_cards"):
        with st.expander("Remove an employee (on exit or by request)", icon=":material/person_remove:"):
            st.caption("Deletes the employee's cards, family members and directory entry once a second person approves.")
            c1, c2, c3 = st.columns(3)
            e = c1.text_input("Employee ID", key="rm_e").strip().upper()
            p = c2.text_input("Policy", key="rm_p").strip().upper()
            reason = c3.text_input("Reason", key="rm_r")
            if st.button("Request removal", disabled=not (e and p and reason.strip()), icon=":material/delete:"):
                approvals.request("REMOVE_EMPLOYEE", f"{e} {p}", st.session_state.get("username", ""), reason,
                                  emp_id=e, policy_no=p)
                st.success("Removal requested. Another Owner or Ops user must approve it.")


def _members():
    db = get_db()
    q = _filters("card_members", "mem")
    total = db.card_members.count_documents(q)
    if not total:
        ui.empty_state("No insured members yet", "Members are read from the cards during ingestion.")
        return
    skip = _pager(total, "mem_page")
    rows = list(db.card_members.find(q, {"_id": 0, "emp_id": 1, "name": 1, "relationship": 1, "card_no": 1, "age": 1,
                                         "valid_up_to": 1, "policy_no": 1, "policy_type": 1})
                .sort("emp_id", 1).skip(skip).limit(PAGE))
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")


def render():
    ui.page_header("Directory", "Everyone on file, by company and policy.")
    t1, t2 = st.tabs(["Employees", "Insured members"])
    with t1:
        _employees()
    with t2:
        _members()
