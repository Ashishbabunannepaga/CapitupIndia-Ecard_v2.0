"""Employee view: an employee's family e-cards and answers about their cover.

Employees reach it with an e-mailed code (when switched on in Settings); staff use it as a preview.
"""

import fitz
import pandas as pd
import streamlit as st

from capitup import audit, auth, storage, ui
from capitup.config import ESCALATION, SUPPORT
from capitup.db import get_db
from capitup.mailer import get_asset

TOPICS = [
    ("Room rent", ("room", "rent", "icu", "ward"), ["room_rent", "icu"]),
    ("Maternity", ("maternity", "baby", "delivery", "pregnan"), ["maternity"]),
    ("Claims", ("claim", "reimburse", "bill"), ["claims_email", "pre_post"]),
    ("Cashless", ("cashless", "hospital", "admission", "admit"), ["cashless"]),
    ("Pre-existing", ("pre-existing", "ped", "waiting", "existing"), ["ped"]),
    ("Sum insured", ("sum insured", "cover", "limit", "how much"), ["sum_insured", "co_pay"]),
]
LABELS = {"room_rent": "Room rent", "icu": "ICU", "maternity": "Maternity", "claims_email": "Send claims to",
          "pre_post": "Before and after hospital stay", "cashless": "Cashless", "ped": "Pre-existing diseases",
          "sum_insured": "Sum insured", "co_pay": "Co-payment", "notes": "Also"}


def _contacts():
    return (f"Call {SUPPORT['phone_label']} on {SUPPORT['phone']}, or e-mail {' or '.join(SUPPORT['emails'])}.")


def _answer(question: str, benefits: dict) -> str:
    if not benefits:
        return ("Your HR team has not published the benefit details for this policy here yet, so I can't quote limits. "
                + _contacts())
    q = question.lower()
    for _, keys, fields in TOPICS:
        if any(k in q for k in keys):
            parts = [f"**{LABELS[f]}:** {benefits[f]}" for f in fields if benefits.get(f)]
            if parts:
                return "\n\n".join(parts) + "\n\nThe policy wording is final; for a specific case, " + _contacts().lower()
    summary = [f"**{LABELS[k]}:** {v}" for k, v in benefits.items() if v and k in LABELS]
    return ("Here is a summary of your cover:\n\n" + "\n\n".join(summary) + "\n\nFor anything else, " + _contacts().lower()) \
        if summary else _contacts()


def _assistant(emp_id, policy):
    benefits = auth.get_setting(f"benefits_{policy}", {}) or {}
    hist_key = f"chat_{emp_id}"
    hist = st.session_state.setdefault(hist_key, [])
    cols = st.columns(len(TOPICS))
    for col, (label, keys, _) in zip(cols, TOPICS):
        if col.button(label, width="stretch", key=f"q_{label}"):
            hist += [{"role": "user", "content": f"Tell me about {label.lower()}"},
                     {"role": "assistant", "content": _answer(keys[0], benefits)}]
    for m in hist:
        with st.chat_message(m["role"]):
            st.markdown(m["content"])
    q = st.chat_input("Ask about your cover, claims or cashless treatment")
    if q:
        hist += [{"role": "user", "content": q}, {"role": "assistant", "content": _answer(q, benefits)}]
        st.rerun()


def _show(emp_id):
    db = get_db()
    d = db.directory.find_one({"emp_id": emp_id, **auth.scope_filter()}) or {}
    cards, errors = storage.get_cards(emp_id, company_scope=auth.company_scope())
    members = list(db.card_members.find({"emp_id": emp_id, **auth.scope_filter()},
                                        {"_id": 0, "name": 1, "relationship": 1, "age": 1, "card_no": 1, "valid_up_to": 1}))
    if not cards and not members:
        st.error("No e-card found for this employee yet.")
        return
    company = d.get("company_name") or (cards[0]["company_name"] if cards else "")
    logo = get_asset(f"logo_{company}")
    h1, h2 = st.columns([4, 1])
    h1.markdown(f"### Welcome, {d.get('name') or (members[0]['name'] if members else emp_id)}")
    h1.caption(f"{company} · Employee ID {emp_id}")
    if logo:
        h2.image(logo, width=120)

    t1, t2, t3 = st.tabs(["My e-cards", "Ask about my cover", "Help"])
    with t1:
        if members:
            st.dataframe(pd.DataFrame(members).rename(columns={"name": "Name", "relationship": "Relationship", "age": "Age",
                                                               "card_no": "Card no", "valid_up_to": "Valid up to"}),
                         hide_index=True, width="stretch")
        for e in errors:
            st.warning(f"Your {e} card could not be loaded just now. Please try again shortly.")
        for i, c in enumerate(cards):
            with st.container(border=True):
                a, b = st.columns([1.4, 3])
                a.markdown(f"**{c['card_type'].title()} card**")
                a.caption(f"Policy {c['policy_no']}")
                a.download_button("Download PDF", c["pdf_data"], file_name=f"CapitUp_{emp_id}_{c['card_type']}_ECard.pdf",
                                  mime="application/pdf", type="primary", key=f"e_dl_{i}", icon=":material/download:",
                                  on_click=audit.log, args=("EMPLOYEE_CARD_DOWNLOADED", emp_id))
                with b.expander("Preview", expanded=(i == 0)):
                    with fitz.open(stream=c["pdf_data"], filetype="pdf") as pdoc:
                        for p in pdoc:
                            st.image(p.get_pixmap(dpi=120).tobytes("png"), width="stretch")
    with t2:
        _assistant(emp_id, cards[0]["policy_no"] if cards else d.get("policy_no", ""))
    with t3:
        st.markdown(f"**CapitUp helpdesk**  \n{_contacts()}  \n{SUPPORT['address']}")
        st.markdown("**If your issue is not resolved**")
        st.dataframe([{"Level": l, "Contact": n, "Phone": p} for l, n, p in ESCALATION], hide_index=True)
        claim = get_asset("claim_form")
        if claim:
            st.download_button("Download the reimbursement claim form", claim, file_name="Reimbursement_Claim_Form.pdf",
                               mime="application/pdf", icon=":material/description:")


def render():
    if auth.role() == auth.EMPLOYEE:
        ui.page_header("My health e-cards", "Your family's group health cards and how to use them.")
        _show(st.session_state["employee_id"])
        return
    ui.page_header("Employee view", "See exactly what an employee sees. Staff preview: no code needed.")
    q = st.text_input("Employee ID or work e-mail", key="ev_q", placeholder="e.g. 771461 or name@client.com")
    if not q.strip():
        ui.empty_state("Look up an employee", "Their cards, family list, cover answers and help contacts appear here.")
        return
    clean = q.strip()
    d = get_db().directory.find_one({"$or": [{"emp_id": clean.upper()}, {"email": clean.lower()}], **auth.scope_filter()})
    _show(d["emp_id"] if d else clean.upper())
