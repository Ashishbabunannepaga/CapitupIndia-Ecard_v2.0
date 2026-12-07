"""Welcome-kit e-mails: each employee gets their family e-cards, the claim form and the policy summary."""

import re
import time
import urllib.parse
from datetime import datetime, timedelta

import pandas as pd
import requests
import streamlit as st

from capitup import approvals, audit, auth, storage, ui
from capitup.config import CORRECTION_FORM_BASE, DEFAULT_GAS_URL
from capitup.db import get_db
from capitup.mailer import (WELCOME_KIT_TEMPLATE, delete_asset, get_asset, log_email_dispatch, render_welcome_body,
                            save_asset, send_multi_ecard_email)
from capitup.tabular import check_sheet, read_sheet, template_xlsx
from views._shared import save_directory_entry

ALL_C, NEW_C, ALL_P, NEW_P = "All companies", "Type a company…", "All policies", "Type a policy…"


# --- Google Form (correction form) controller -------------------------------------------------------
def _gas(url, action):
    if not url or not str(url).startswith("http"):
        return None
    try:
        return requests.get(url + action, timeout=5).text.strip().upper()
    except Exception:
        return None


def _deadline(policy):
    doc = get_db().settings.find_one({"key": f"deadline_{policy}"})
    return doc["value"] if doc else "Not set"


def _set_deadline(policy, value):
    get_db().settings.update_one({"key": f"deadline_{policy}"}, {"$set": {"value": str(value)}}, upsert=True)


def _corr_link(name, emp_id, policy):
    q = urllib.parse.quote
    return (f"{CORRECTION_FORM_BASE}&entry.877007954={q(str(name).strip())}"
            f"&entry.863990631={q(str(emp_id).strip())}&entry.1115400795={q(str(policy).strip())}")


def _scope():
    tenants = storage.live_tenants_and_policies()
    c1, c2 = st.columns(2)
    with c1:
        sel = st.selectbox("Client company", [ALL_C] + sorted(tenants) + [NEW_C], key="t6_camp_comp")
        comp = st.text_input("Company name in the e-mail", value="" if sel in (ALL_C, NEW_C) else sel,
                             key=f"t6_comp_{sel}")
    with c2:
        pols = sorted(set(tenants.get(sel, []) + (get_db().ecards.distinct("policy_no") if sel == ALL_C else [])))
        psel = st.selectbox("Policy", [ALL_P] + pols + [NEW_P], key="t6_camp_pol")
        pol = st.text_input("Policy number", value="" if psel in (ALL_P, NEW_P) else psel, key=f"t6_pol_{psel}")
    policy = pol.strip().upper() or None
    company = comp.strip().upper() or (sel if sel not in (ALL_C, NEW_C) else "Corporate Group Mediclaim")
    return company, policy


def _assets_and_form(policy):
    with st.container(border=True):
        st.markdown("**Attachments**")
        cols = st.columns(3)
        for col, (key, label, types) in zip(cols, [("claim_form", "Claim form", ["pdf"]),
                                                   ("poster", "Policy poster", ["png", "jpg"]),
                                                   ("logo", "Logo", ["png", "jpg"])]):
            with col:
                if get_asset(key):
                    st.success(f"{label} attached", icon=":material/check_circle:")
                    if st.button(f"Remove {label.lower()}", key=f"d_{key}"):
                        delete_asset(key)
                        audit.log("ASSET_REMOVED", key)
                        st.rerun()
                else:
                    up = st.file_uploader(label, type=types, key=f"up_{key}")
                    if up:
                        save_asset(key, up.getvalue())
                        audit.log("ASSET_UPLOADED", key)
                        st.rerun()
    with st.container(border=True):
        st.markdown("**Correction form**")
        doc = get_db().settings.find_one({"key": "gas_url"})
        gas = doc["value"] if doc else DEFAULT_GAS_URL
        stat = _gas(gas, "?action=status") or "DISCONNECTED"
        dline = _deadline(policy or "DEFAULT")
        st.html(ui.pills([f"Form {'open' if stat == 'OPEN' else 'closed'}"], "green" if stat == "OPEN" else "red")
                + ui.pills([f"Closes: {dline}"]))
        window = st.selectbox("Response window", ["1 day", "3 days"], key="t6_d_opt")
        c1, c2 = st.columns(2)
        if c1.button("Open form", type="primary", width="stretch", icon=":material/lock_open:"):
            hours = 24 if window == "1 day" else 72
            _gas(gas, f"?action=schedule&hours={hours}")
            _set_deadline(policy or "DEFAULT",
                          (datetime.utcnow() + timedelta(hours=5.5 + hours)).strftime("%d-%b-%Y at %I:%M %p (IST)"))
            audit.log("FORM_OPENED", policy or "DEFAULT", hours=hours)
            st.rerun()
        if c2.button("Close form", width="stretch", icon=":material/lock:"):
            _gas(gas, "?action=close")
            _set_deadline(policy or "DEFAULT", "Form Closed")
            audit.log("FORM_CLOSED", policy or "DEFAULT")
            st.rerun()
    return dline


def _sync_directory(company, policy):
    with st.container(border=True):
        st.markdown("**Employee e-mail list**")
        c1, c2 = st.columns([3, 1])
        up = c1.file_uploader("Mapping sheet (CSV or Excel)", type=["csv", "xlsx"], key="t6_map_up")
        c2.download_button("Template", template_xlsx(["Employee ID", "Name", "E-mail", "Relationship"],
                                                     [["EMP001", "Asha Rao", "asha.rao@client.com", "Self"]]),
                           file_name="Email_List_Template.xlsx", icon=":material/table:", width="stretch")
        if not up:
            return
        df = read_sheet(up)
        cols = list(df.columns)
        a, b = st.columns(2)
        e_col = a.selectbox("Employee ID column", cols, key="t6_e")
        em_col = a.selectbox("E-mail column", cols, key="t6_em")
        n_col = b.selectbox("Name column", cols, key="t6_n")
        rel_col = b.selectbox("Relationship column (optional)", ["None (all primary)"] + cols, key="t6_rel")
        for issue in check_sheet(df, email_col=em_col):
            st.warning(issue, icon=":material/warning:")
        if st.button("Save e-mail list", type="primary", width="stretch", icon=":material/sync:"):
            n = 0
            for _, r in df.iterrows():
                em = str(r[em_col]).strip().lower()
                if em in ("nan", "none", "null", "undefined"):
                    em = ""
                rel = str(r[rel_col]).strip().upper() if rel_col != "None (all primary)" else "SELF"
                if rel in ("SELF", "PRIMARY", "EMPLOYEE", "PROPOSER"):
                    save_directory_entry(str(r[e_col]).strip().upper(), str(r[n_col]).strip(), em,
                                         policy or "DEFAULT", company)
                    n += 1
            audit.log("DIRECTORY_SYNCED", policy or "DEFAULT", employees=n)
            st.toast(f"{n} employees saved", icon=":material/task_alt:")
            time.sleep(0.6)
            st.rerun()


def _queue(policy):
    db = get_db()
    q = {"email_sent": {"$ne": True}}
    if policy:
        q["policy_no"] = policy
    pending = list(db.ecards.find(q, {"emp_id": 1, "policy_no": 1}))
    ready, missing = [], []
    if pending:
        ids = list({e["emp_id"] for e in pending})
        lookup = {d["emp_id"]: d for d in db.directory.find({"emp_id": {"$in": ids}})}
        seen = set()
        for e in pending:
            if (e["emp_id"], e["policy_no"]) in seen:
                continue
            seen.add((e["emp_id"], e["policy_no"]))
            d = lookup.get(e["emp_id"]) or {}
            em = d.get("email", "")
            em = "" if em in ("nan", "none", "null", "undefined") else em
            item = {"EMP ID": e["emp_id"], "Name": d.get("name", "Employee"), "Email": em or "Missing e-mail",
                    "Policy": e["policy_no"]}
            (ready if em and "@" in em else missing).append(item)
    return q, ready, missing


@st.dialog("Send welcome-kit e-mails")
def _confirm_send(jobs, subj, html_in, company, dline, period, tpa, policy):
    st.write(f"This sends **{len(jobs)}** e-mail(s) with e-cards attached to employees of **{company}**.")
    st.caption("Each employee gets their own family cards only. Sent e-mails cannot be recalled.")
    if st.button(f"Send {len(jobs)} e-mails", type="primary", width="stretch", icon=":material/send:"):
        db = get_db()
        sent, failed = 0, 0
        bar = st.progress(0.0)
        for i, j in enumerate(jobs):
            cards, _ = storage.get_cards(j["EMP ID"], policy_no=j["Policy"])
            if cards:
                body = render_welcome_body(html_in, j["Name"], j["EMP ID"], company, j["Policy"], dline,
                                           _corr_link(j["Name"], j["EMP ID"], j["Policy"]), period, tpa)
                ok, err = send_multi_ecard_email(j["Email"], subj, body, cards)
                if ok:
                    db.ecards.update_many({"emp_id": j["EMP ID"], "policy_no": j["Policy"]}, {"$set": {"email_sent": True}})
                    log_email_dispatch(j["EMP ID"], j["Name"], j["Email"], j["Policy"], "DELIVERED")
                    sent += 1
                else:
                    log_email_dispatch(j["EMP ID"], j["Name"], j["Email"], j["Policy"], "FAILED", err)
                    failed += 1
            bar.progress((i + 1) / len(jobs), text=f"{sent} sent, {failed} failed")
        if len(jobs) > approvals.BULK_EMAIL_THRESHOLD:
            approvals.consume_bulk_email(st.session_state.get("username", ""), policy)
        audit.log("WELCOME_KIT_SENT", policy or "ALL", sent=sent, failed=failed)
        st.session_state["t6_last"] = (sent, failed)
        st.rerun()


@st.dialog("Clear the pending queue")
def _confirm_clear(q, n):
    st.write(f"Marks **{n}** card(s) as handled without e-mailing them (for leavers or incomplete records).")
    if st.button("Clear queue", type="primary", width="stretch"):
        get_db().ecards.update_many(q, {"$set": {"email_sent": True}})
        audit.log("WELCOME_QUEUE_CLEARED", str(q.get("policy_no", "ALL")), cards=n)
        st.rerun()


def render():
    ui.page_header("Welcome kit e-mails", "Send each employee their family e-cards, the claim form and the policy summary.")
    if not auth.can("send_email"):
        st.info("Your role cannot send e-mails.")
        return
    company, policy = _scope()
    left, right = st.columns([1.15, 1])
    with left:
        dline = _assets_and_form(policy)
        with st.container(border=True):
            st.markdown("**E-mail content**")
            subj = st.text_input("Subject", value="Your Health Insurance E-Card & Welcome Kit | IndusInd General Insurance",
                                 key="t6_subj")
            a, b = st.columns(2)
            period = a.text_input("Policy period (required)", placeholder="e.g. 01-Dec-2026 to 30-Nov-2027",
                                  key="t6_policy_period")
            tpa = b.text_input("Claims desk / TPA (optional)", key="t6_tpa")
            if not period.strip():
                st.warning("Enter the policy period. Sending stays off until it is filled in.")
            logo_tag = ('<div style="text-align: center; margin-bottom: 15px;"><img src="cid:logo_image" alt="CapitUp India Logo" '
                        'style="height: 60px; width: auto; display: inline-block;" /></div>') if get_asset("logo") else ""
            html_in = st.text_area("HTML template", value=WELCOME_KIT_TEMPLATE.replace("<!-- LOGO -->", logo_tag),
                                   height=180, key="t6_html_tmpl")
            if st.toggle("Live preview", key="prev_t6"):
                st.components.v1.html(render_welcome_body(
                    html_in, st.session_state.get("username", ""), "MOCK-101", company, policy or "POLICY-NO", dline,
                    _corr_link("Employee", "MOCK101", "POLICY-NO"), period or "[policy period]", tpa),
                    height=460, scrolling=True)
    with right:
        _sync_directory(company, policy)
        q, ready, missing = _queue(policy)
        with st.container(border=True):
            st.markdown("**Queue**")
            m1, m2 = st.columns(2)
            m1.metric("Ready to send", len(ready))
            m2.metric("Missing e-mail", len(missing))
            if ready or missing:
                st.dataframe(pd.DataFrame(ready + missing), hide_index=True, width="stretch", height=220)
            last = st.session_state.pop("t6_last", None)
            if last:
                st.success(f"{last[0]} e-mail(s) sent, {last[1]} failed.")

            st.markdown("**Send a test first**")
            c1, c2 = st.columns([2, 1])
            test_to = c1.text_input("Test recipient", placeholder="you@capitupindia.com", key="t6_test_to")
            attach = c2.checkbox("Attach a sample card", key="t6_test_attach")
            if st.button("Send test e-mail", width="stretch", key="t6_test_send", icon=":material/science:",
                         disabled=not (test_to.strip() and period.strip())):
                addr = test_to.strip().lower()
                if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", addr):
                    st.error("That doesn't look like a valid e-mail address.")
                else:
                    sample = ready[0] if ready else {"EMP ID": "SAMPLE-001", "Name": "Sample Employee", "Policy": policy or "POLICY-NO"}
                    cards = storage.get_cards(sample["EMP ID"], policy_no=sample["Policy"])[0] if (attach and ready) else []
                    body = render_welcome_body(html_in, sample["Name"], sample["EMP ID"], company, sample["Policy"], dline,
                                               _corr_link(sample["Name"], sample["EMP ID"], sample["Policy"]), period, tpa)
                    ok, err = send_multi_ecard_email(addr, "[TEST] " + subj, body, cards)
                    log_email_dispatch(sample["EMP ID"], sample["Name"], addr, sample["Policy"],
                                       "DELIVERED" if ok else "FAILED", err, campaign_type="WELCOME_KIT_TEST")
                    (st.success if ok else st.error)(f"Test e-mail {'sent to ' + addr if ok else 'failed: ' + str(err)}")

            st.markdown("**Send to employees**")
            limit = st.number_input("How many now", 1, 500, min(20, max(1, len(ready))), key="t6_batch_lim")
            jobs = ready[:limit]
            user = st.session_state.get("username", "")
            needs_ok = len(jobs) > approvals.BULK_EMAIL_THRESHOLD and \
                not approvals.bulk_email_approved(user, policy or "ALL", len(jobs))
            if needs_ok:
                st.info(f"Batches over {approvals.BULK_EMAIL_THRESHOLD} e-mails need a second person's approval.",
                        icon=":material/verified_user:")
                if st.button(f"Request approval to send {len(jobs)}", width="stretch", icon=":material/how_to_reg:"):
                    approvals.request("BULK_EMAIL", f"{policy or 'ALL'}: {len(jobs)} e-mails", user,
                                      f"Welcome kit for {company}", policy_no=policy or "ALL", count=len(jobs))
                    st.success("Approval requested. You can send once an Owner or Ops colleague approves.")
            s1, s2 = st.columns([1.5, 1])
            if s1.button(f"Send {len(jobs)} e-mails", type="primary", width="stretch", icon=":material/send:",
                         disabled=not jobs or not period.strip() or needs_ok):
                _confirm_send(jobs, subj, html_in, company, dline, period, tpa, policy)
            if s2.button("Clear queue", width="stretch", disabled=not (ready or missing)):
                _confirm_clear(q, len(ready) + len(missing))

        with st.container(border=True):
            st.markdown("**Last 7 days**")
            logs = list(get_db().email_logs.find({"campaign_type": "WELCOME_KIT"}).sort("timestamp", -1).limit(50))
            failed = [x for x in logs if x["status"] == "FAILED"]
            if failed and st.button(f"Re-queue {len(failed)} failed e-mail(s)", key="t6_retry_fail",
                                    icon=":material/replay:"):
                ids = list({d["emp_id"] for d in failed})
                get_db().ecards.update_many({"emp_id": {"$in": ids}}, {"$set": {"email_sent": False}})
                get_db().email_logs.delete_many({"status": "FAILED", "campaign_type": "WELCOME_KIT"})
                audit.log("WELCOME_REQUEUED", "FAILED", employees=len(ids))
                st.rerun()
            if logs:
                st.dataframe(pd.DataFrame([{
                    "Time (IST)": (x["timestamp"] + timedelta(hours=5, minutes=30)).strftime("%d-%b %I:%M %p"),
                    "Employee": x["emp_id"], "E-mail": x["recipient_email"],
                    "Status": "Delivered" if x["status"] == "DELIVERED" else "Failed",
                    "Error": x.get("error_reason") or ""} for x in logs]), hide_index=True, width="stretch")
            else:
                st.caption("No e-mails in the last 7 days. Monthly totals are on the Overview and Reports pages.")
