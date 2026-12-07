"""Reports: batch history with downloadable reports, the coverage gap finder and e-mail totals."""

import os
import re
import zipfile

import pandas as pd
import streamlit as st

from capitup import analytics, auth, storage, ui
from capitup.db import get_db
from capitup.pipeline.splitter import NO_EID_FOLDER
from capitup.tabular import cell, read_sheet, robust_guess_column, to_xlsx

_SAFE = r'[\\/*?:"<>|]'


def _batches():
    db = get_db()
    q = {}
    scope = auth.company_scope()
    if scope is not None:
        q["company"] = {"$in": scope}
    rows = list(db.batches.find(q, {"rows": 0}).sort("started_at", -1).limit(100))
    if not rows:
        ui.empty_state("No batches yet", "Every ingestion run is listed here with its report.")
        return
    df = pd.DataFrame([{
        "Batch": r["_id"], "When (UTC)": r.get("started_at"), "By": r.get("user"), "Company": r.get("company"),
        "Files": r.get("files"), "Cards": r.get("cards"), "Family files": r.get("outputs"),
        "Review queue": r.get("unassigned"), "Low confidence": r.get("low_confidence"),
        "Unreadable files": r.get("failed_files"), "Seconds": r.get("seconds"),
        "Saved": "Yes" if r.get("saved_to_storage", True) else "ZIP only"} for r in rows])
    st.dataframe(df, hide_index=True, width="stretch",
                 column_config={"When (UTC)": st.column_config.DatetimeColumn(format="DD MMM YYYY, HH:mm")})
    pick = st.selectbox("Open a batch report", [r["_id"] for r in rows], key="rep_pick")
    doc = next(r for r in rows if r["_id"] == pick)
    ui.show_pills([f"{k}: {v}" for k, v in (doc.get("insurers") or {}).items()], "blue")
    if doc.get("report_key"):
        link = storage.signed_link(doc["report_key"], f"Batch_Report_{pick}.xlsx")
        if link:
            st.link_button("Download report (secure link, 15 min)", link, icon=":material/download:", type="primary")
        else:
            st.caption("The report link could not be created. Check System health.")
    else:
        full = db.batches.find_one({"_id": pick}, {"rows": 1})
        if full and full.get("rows"):
            from capitup.batches import report_frame
            st.download_button("Download report", to_xlsx(report_frame(full["rows"]), "Cards"),
                               file_name=f"Batch_Report_{pick}.xlsx", icon=":material/download:", type="primary")
        else:
            st.caption("Exports older than a day are cleared from cloud storage; the totals above are kept.")


def _stems_from_zip(zf):
    stems = set()
    for f in zf.infolist():
        if f.is_dir() or f.filename.startswith(NO_EID_FOLDER + "/"):
            continue
        stem = os.path.splitext(os.path.basename(f.filename))[0].upper()
        stems.add(stem)
    return stems


def _matches_zip(eid, stems):
    s = re.sub(_SAFE, "_", eid)
    return any(st_ == s or st_.startswith(s + "_") or st_ == f"FAMILY_{s}" or st_.startswith(f"PAGE_") and st_.endswith("_" + s)
               for st_ in stems)


def _gap_finder():
    st.caption("Upload the active employee list. The app compares it with the cards on file (or with a ZIP you made).")
    c1, c2 = st.columns(2)
    tracker = c1.file_uploader("Active employee list", type=["xlsx", "xls", "csv"], key="gap_xl")
    source = c2.radio("Compare with", ["Cards stored in the platform", "A ZIP file"], key="gap_src")
    zf = c2.file_uploader("E-cards ZIP", type=["zip"], key="gap_zp") if source == "A ZIP file" else None
    if not tracker:
        return
    df = read_sheet(tracker)
    cols = list(df.columns)
    g = robust_guess_column(cols, ["EMPLOYEE ID", "EMP ID", "EMPLOYEE CODE", "EMP CODE", "STAFF ID"]) or cols[0]
    ecol = st.selectbox("Employee ID column", cols, index=cols.index(g), key="gap_ecol")
    pol = None
    if source == "Cards stored in the platform":
        pols = sorted(get_db().ecards.distinct("policy_no", auth.scope_filter()))
        p = st.selectbox("Policy", ["All policies"] + pols, key="gap_pol")
        pol = None if p == "All policies" else p
    if not st.button("Find gaps", type="primary", icon=":material/troubleshoot:", disabled=(source == "A ZIP file" and not zf)):
        return
    ids = df[ecol].map(cell)
    if source == "A ZIP file":
        with zipfile.ZipFile(zf) as z:
            stems = _stems_from_zip(z)
        has = ids.map(lambda e: bool(e) and _matches_zip(e, stems))
    else:
        q = {**auth.scope_filter()}
        if pol:
            q["policy_no"] = pol
        on_file = set(get_db().ecards.distinct("emp_id", q))
        has = ids.isin(on_file)
    matched, missing = df[has], df[~has & (ids != "")]
    m = st.columns(3)
    m[0].metric("On the list", len(df))
    m[1].metric("Have a card", len(matched))
    m[2].metric("Missing a card", len(missing))
    if len(missing):
        waiting = get_db().unassigned_cards.count_documents(auth.scope_filter())
        if waiting:
            st.info(f"{waiting} card(s) without an Employee ID are in the Review queue; some of these may be among them.")
        st.dataframe(missing, hide_index=True, width="stretch", height=260)
        st.download_button("Download missing list", to_xlsx(missing, "Missing"), file_name="Missing_ECards.xlsx",
                           type="primary", icon=":material/download:")
    else:
        st.success("Everyone on the list has a card.", icon=":material/verified:")


def _emails():
    df = analytics.campaign_frame(None)
    scope = auth.company_scope()
    if scope is not None and not df.empty:
        pols = set(get_db().ecards.distinct("policy_no", auth.scope_filter()))
        df = df[df["policy_no"].isin(pols)]
    if df.empty:
        ui.empty_state("No e-mails sent yet", "Monthly totals per campaign and policy appear after the first send.")
        return
    ui.delivery_bars(df)
    t = df.groupby(["month", "campaign_type", "policy_no"])[["delivered", "failed"]].sum().reset_index() \
        .sort_values("month", ascending=False)
    st.dataframe(t.rename(columns={"month": "Month", "campaign_type": "Campaign", "policy_no": "Policy",
                                   "delivered": "Delivered", "failed": "Failed"}), hide_index=True, width="stretch")
    st.download_button("Download e-mail totals", to_xlsx(t, "Emails"), file_name="Email_Totals.xlsx",
                       icon=":material/download:")


def render():
    ui.page_header("Reports", "Batch history, coverage gaps and e-mail totals.")
    t1, t2, t3 = st.tabs(["Batches", "Coverage gaps", "E-mails"])
    with t1:
        _batches()
    with t2:
        _gap_finder()
    with t3:
        _emails()
