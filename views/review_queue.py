"""Review queue: cards that printed no Employee ID, waiting to be filed under the right employee."""

import difflib
import re

import fitz
import pandas as pd
import streamlit as st

from capitup import audit, auth, storage, ui
from capitup.db import get_db
from capitup.tabular import cell, read_sheet, robust_guess_column


@st.cache_data(ttl=120, show_spinner=False)
def _directory_names(company: str, policy: str):
    q = {"company_name": company} if company else {}
    rows = list(get_db().directory.find(q, {"_id": 0, "emp_id": 1, "name": 1, "policy_no": 1}).limit(20000))
    rows += [{"emp_id": m["emp_id"], "name": m.get("name"), "policy_no": m.get("policy_no")}
             for m in get_db().card_members.find({**q, "relationship": {"$in": ["SELF", "EMPLOYEE", None]}},
                                                {"_id": 0, "emp_id": 1, "name": 1, "policy_no": 1}).limit(20000)]
    by_name = {}
    for r in rows:
        n = str(r.get("name") or "").strip().upper()
        if n and r.get("emp_id"):
            by_name.setdefault(n, set()).add(r["emp_id"])
    return {k: sorted(v) for k, v in by_name.items()}


def suggest(doc) -> list:
    """Likely Employee IDs, by matching the family head's and members' names against the directory."""
    names = _directory_names(doc.get("company_name", ""), doc.get("policy_no", ""))
    if not names:
        return []
    out = []
    for cand in [doc.get("proposer")] + list(doc.get("member_names", [])):
        if not cand:
            continue
        for hit in difflib.get_close_matches(str(cand).upper(), list(names), n=3, cutoff=0.82):
            score = difflib.SequenceMatcher(None, str(cand).upper(), hit).ratio()
            for eid in names[hit]:
                out.append((eid, hit, score))
    best = {}
    for eid, hit, score in out:
        if eid not in best or score > best[eid][1]:
            best[eid] = (hit, score)
    return sorted([(e, h, s) for e, (h, s) in best.items()], key=lambda x: -x[2])[:3]


def _preview(doc):
    data = storage.unassigned_pdf(doc)
    if not data:
        st.warning("The card file could not be read.")
        return
    with fitz.open(stream=data, filetype="pdf") as pdoc:
        st.image(pdoc[0].get_pixmap(dpi=70).tobytes("png"), width="stretch")


def _bulk_assign():
    st.markdown("**File many at once from a sheet**")
    up = st.file_uploader("Sheet with card numbers and Employee IDs", type=["xlsx", "xls", "csv"], key="rq_sheet")
    if not up:
        return
    df = read_sheet(up)
    cols = list(df.columns)
    g_u = robust_guess_column(cols, ["UHID", "CARD NO", "CARD NUMBER", "HEALTH CARD", "MEMBER ID"]) or cols[0]
    g_e = robust_guess_column(cols, ["EMPLOYEE ID", "EMP ID", "EMPLOYEE CODE", "EMP CODE"]) or cols[-1]
    c1, c2 = st.columns(2)
    ucol = c1.selectbox("Card number column", cols, index=cols.index(g_u), key="rq_u")
    ecol = c2.selectbox("Employee ID column", cols, index=cols.index(g_e), key="rq_e")
    mapping = {cell(r[ucol]): cell(r[ecol]) for _, r in df.iterrows() if cell(r[ucol]) and cell(r[ecol])}
    if st.button(f"File matching cards ({len(mapping):,} rows in sheet)", type="primary", icon=":material/done_all:"):
        n = storage.auto_assign_from_map(mapping, st.session_state.get("username", ""))
        audit.log("REVIEW_BULK_ASSIGNED", up.name, cards=n)
        st.toast(f"{n} card(s) filed", icon=":material/task_alt:")
        st.rerun()


def render():
    ui.page_header("Review queue", "Cards that print no Employee ID (for example Bajaj). File each under the right employee.")
    db = get_db()
    q = {**auth.scope_filter(), "status": "UNASSIGNED"}
    total = db.unassigned_cards.count_documents(q)
    companies = sorted(db.unassigned_cards.distinct("company_name", q))
    if not total:
        ui.empty_state("Nothing to review", "Cards without an Employee ID appear here after a batch.")
        return

    f1, f2, f3 = st.columns([1.2, 1.2, 1])
    comp = f1.selectbox("Company", ["All"] + companies, key="rq_comp")
    if comp != "All":
        q["company_name"] = comp
    pols = sorted(db.unassigned_cards.distinct("policy_no", q))
    pol = f2.selectbox("Policy", ["All"] + pols, key="rq_pol")
    if pol != "All":
        q["policy_no"] = pol
    search = f3.text_input("Search name or card no", key="rq_search")
    if search.strip():
        s = re.escape(search.strip().upper())
        c = re.escape(re.sub(r"[\s\-/]", "", search.strip().upper()))
        q["$or"] = [{"proposer": {"$regex": s}}, {"member_names": {"$regex": s}}, {"card_nos": {"$regex": c}}]

    n = db.unassigned_cards.count_documents(q)
    st.caption(f"{n:,} card(s) waiting" + (f" of {total:,}" if n != total else ""))
    page_size = 10
    pages = max(1, -(-n // page_size))
    page = st.columns([1, 5])[0].number_input(f"Page (of {pages})", 1, pages, 1, key="rq_page") if pages > 1 else 1
    docs = list(db.unassigned_cards.find(q, {"pdf_binary": 0}).sort("created_at", 1)
                .skip((page - 1) * page_size).limit(page_size))

    can_edit = auth.can("edit_cards")
    for doc in docs:
        with st.container(border=True):
            c1, c2, c3 = st.columns([1, 2.2, 1.6])
            with c1:
                _preview(doc)
            with c2:
                st.markdown(f"**{doc.get('proposer') or 'Unknown family head'}**")
                st.caption(f"{doc.get('company_name')} · Policy {doc.get('policy_no')} · {doc.get('card_type')}")
                ui.show_pills([x for x in [doc.get("insurer"), doc.get("tpa")] if x], "blue")
                st.write("Members: " + (", ".join(doc.get("member_names", [])) or "not read"))
                st.write("Card numbers: " + (", ".join(doc.get("card_nos", [])) or "not read"))
                if doc.get("source"):
                    where = f"From {doc['source']}"
                    if doc.get("pages"):
                        where += f", page(s) {', '.join(map(str, doc['pages']))}"
                    st.caption(where)
            with c3:
                sugg = suggest(doc)
                options = [s[0] for s in sugg]
                if sugg:
                    st.caption("Suggested: " + "; ".join(f"{e} ({h.title()}, {s:.0%})" for e, h, s in sugg))
                choice = st.selectbox("Employee ID", options + ["Type another…"], key=f"rq_sel_{doc['_id']}",
                                      disabled=not can_edit) if options else "Type another…"
                typed = st.text_input("Employee ID", key=f"rq_typed_{doc['_id']}", disabled=not can_edit,
                                      label_visibility="collapsed" if options else "visible",
                                      placeholder="Type the Employee ID") if choice == "Type another…" else ""
                eid = (typed if choice == "Type another…" else choice or "").strip().upper()
                if st.button("File under this employee", key=f"rq_go_{doc['_id']}", type="primary",
                             disabled=not (can_edit and eid), width="stretch", icon=":material/check:"):
                    if storage.assign_unassigned(doc["_id"], eid, st.session_state.get("username", "")):
                        audit.log("REVIEW_ASSIGNED", eid, card=doc.get("card_key"), policy=doc.get("policy_no"))
                        st.toast(f"Filed under {eid}", icon=":material/task_alt:")
                        st.rerun()
                    st.error("Could not file this card. Try again, or check System health.")
    if can_edit:
        st.divider()
        _bulk_assign()
