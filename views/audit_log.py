"""Audit trail: who did what, when, with a check that no entry was changed or removed."""

from datetime import datetime, timedelta

import pandas as pd
import streamlit as st

from capitup import audit, ui
from capitup.db import get_db
from capitup.tabular import to_xlsx


def render():
    ui.page_header("Audit trail", "Every sign-in, upload, download, e-mail, approval and deletion.")
    db = get_db()
    c1, c2, c3 = st.columns(3)
    days = c1.selectbox("Period", [1, 7, 30, 90, 365], index=1, format_func=lambda d: f"Last {d} day(s)", key="au_days")
    actions = sorted(db.audit.distinct("action"))
    act = c2.multiselect("Actions", actions, key="au_act")
    who = c3.text_input("User", key="au_user")
    q = {"ts": {"$gte": datetime.utcnow() - timedelta(days=days)}}
    if act:
        q["action"] = {"$in": act}
    if who.strip():
        q["user"] = who.strip()
    rows = list(db.audit.find(q, {"_id": 0}).sort("ts", -1).limit(2000))
    if not rows:
        ui.empty_state("No activity in this period")
        return
    df = pd.DataFrame([{"When (UTC)": r["ts"], "User": r.get("user"), "Role": r.get("role"), "Action": r["action"],
                        "Target": r.get("target"), "Details": ", ".join(f"{k}={v}" for k, v in (r.get("details") or {}).items())}
                       for r in rows])
    st.dataframe(df, hide_index=True, width="stretch", height=min(420, 38 + 35 * len(df)),
                 column_config={"When (UTC)": st.column_config.DatetimeColumn(format="DD MMM YYYY, HH:mm:ss")})
    c1, c2 = st.columns(2)
    c1.download_button("Download as Excel", to_xlsx(df, "Audit"), file_name="Audit_Trail.xlsx", icon=":material/download:")
    if c2.button("Check the trail has not been altered", icon=":material/verified_user:"):
        chain = list(db.audit.find({}, {"_id": 0}).sort([("ts", -1), ("_id", -1)]).limit(5000))[::-1]
        ok, bad = audit.verify_chain(chain)
        if ok:
            st.success(f"The last {len(chain):,} entries are intact.", icon=":material/verified:")
        else:
            e = chain[bad]
            st.error(f"The trail breaks at the entry of {e['ts']:%d %b %Y %H:%M} ({e['action']} by {e.get('user')}). "
                     "An entry was changed or removed there.", icon=":material/gpp_bad:")
