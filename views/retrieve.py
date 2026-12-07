"""Find & download: one employee's cards (by ID, card number or name), or many at once as a ZIP."""

import re
import zipfile

import fitz
import streamlit as st

from capitup import approvals, audit, auth, batches, storage, ui
from capitup.db import get_db
from capitup.tabular import cell, read_sheet, robust_guess_column

_SAFE = r'[\\/*?:"<>|]'


def _resolve(term: str):
    """Employee IDs matching an Employee ID, card number or name (within the user's companies)."""
    db = get_db()
    scope = auth.scope_filter()
    t = term.strip().upper()
    if db.ecards.find_one({"emp_id": t, **scope}, {"_id": 1}):
        return [t], []
    norm = re.sub(r"[\s\-/]", "", t)
    ids = set(db.card_members.distinct("emp_id", {"card_no": {"$in": [t, norm]}, **scope}))
    ids |= set(db.ecards.distinct("emp_id", {"card_no": {"$in": [t, norm]}, **scope}))
    if not ids and len(t) >= 3:
        rx = {"$regex": re.escape(t), "$options": "i"}
        ids |= set(db.card_members.distinct("emp_id", {"name": rx, **scope}))
        ids |= set(db.directory.distinct("emp_id", {"name": rx, **scope}))
    waiting = list(db.unassigned_cards.find(
        {"$or": [{"card_nos": norm}, {"proposer": {"$regex": re.escape(t)}}, {"member_names": {"$regex": re.escape(t)}}],
         **scope}, {"pdf_binary": 0}).limit(10))
    return sorted(ids)[:25], waiting


def _log_download(target, **kw):
    audit.log("CARD_DOWNLOADED", target, **kw)


def _card_block(emp_id, c, i):
    with st.container(border=True):
        top = st.columns([2.2, 1, 1, 1])
        top[0].markdown(f"**{c['card_type']} card** · Policy `{c['policy_no']}`")
        top[0].caption(f"{c.get('company_name')} · {c.get('insurer') or 'insurer not recorded'} · "
                       f"uploaded {c['upload_date']:%d %b %Y}")
        safe = re.sub(_SAFE, "_", emp_id)
        fname = f"CapitUp_{safe}_{c['card_type']}_ECard.pdf"
        if auth.can("download"):
            top[1].download_button("Download", c["pdf_data"], file_name=fname, mime="application/pdf", type="primary",
                                   key=f"dl_{emp_id}_{i}", on_click=_log_download, args=(emp_id,),
                                   kwargs={"policy": c["policy_no"], "card_type": c["card_type"]},
                                   icon=":material/download:", width="stretch")
            link = storage.signed_link(c.get("r2_key"), fname) if c.get("r2_key") else None
            if link:
                top[2].link_button("Secure link", link, icon=":material/link:", width="stretch",
                                   help="Opens straight from cloud storage. Expires in 15 minutes.")
        with st.expander("Preview", expanded=(i == 0), icon=":material/visibility:"):
            with fitz.open(stream=c["pdf_data"], filetype="pdf") as pdoc:
                for p in pdoc:
                    st.image(p.get_pixmap(dpi=110).tobytes("png"), width="stretch")
        if auth.can("edit_cards"):
            with st.expander("Manage this card", icon=":material/settings:"):
                new = st.file_uploader("Replace with a corrected PDF", type=["pdf"], key=f"rep_{emp_id}_{i}")
                if new and st.button("Replace card", key=f"repgo_{emp_id}_{i}", icon=":material/swap_horiz:"):
                    storage.save_card(emp_id, new.getvalue(), st.session_state.get("username", ""), [], c["policy_no"],
                                      c["card_type"], c.get("company_name"), insurer=c.get("insurer"))
                    audit.log("CARD_REPLACED", emp_id, policy=c["policy_no"], card_type=c["card_type"])
                    st.toast("Card replaced. The old one is kept as a version.", icon=":material/task_alt:")
                    st.rerun()
                if c.get("versions"):
                    st.caption("Earlier versions (kept for restore)")
                    for v in c["versions"]:
                        vc = st.columns([3, 1])
                        vc[0].write(f"Replaced {v['replaced_at']:%d %b %Y %H:%M} by {v.get('replaced_by', '')}")
                        if vc[1].button("Restore", key=f"rs_{emp_id}_{i}_{v['r2_key']}"):
                            storage.restore_version(emp_id, c["policy_no"], c["card_type"], v["r2_key"],
                                                    st.session_state.get("username", ""))
                            audit.log("CARD_RESTORED", emp_id, policy=c["policy_no"], version=v["r2_key"])
                            st.rerun()
                reason = st.text_input("Reason for deleting", key=f"delr_{emp_id}_{i}")
                if st.button("Request deletion", key=f"del_{emp_id}_{i}", disabled=not reason.strip(),
                             icon=":material/delete:", help="A second person approves deletions in Users & settings."):
                    approvals.request("DELETE_CARD", f"{emp_id} {c['policy_no']} {c['card_type']}",
                                      st.session_state.get("username", ""), reason, emp_id=emp_id,
                                      policy_no=c["policy_no"], card_type=c["card_type"])
                    st.success("Deletion requested. Another Owner or Ops user must approve it.")


def _single():
    c1, c2, c3 = st.columns([2.4, 1.4, 0.8])
    term = c1.text_input("Employee ID, card number or name", placeholder="e.g. ABTS2023046, IL1234567890 or Asha Rao",
                         key="find_term")
    pol = c2.text_input("Policy (optional)", key="find_pol")
    c3.write("")
    c3.write("")
    go = c3.button("Search", type="primary", width="stretch", icon=":material/search:")
    if go:
        st.session_state["find_go"] = term.strip()
    term = st.session_state.get("find_go")
    if not term:
        ui.empty_state("Search for an employee", "Results show every card on file with a preview and download.")
        return
    ids, waiting = _resolve(term)
    if len(ids) > 1:
        emp = st.selectbox(f"{len(ids)} employees match", ids, key="find_pick")
    elif ids:
        emp = ids[0]
    else:
        emp = None
    if emp:
        cards, errors = storage.get_cards(emp, pol or None, auth.company_scope())
        members = list(get_db().card_members.find({"emp_id": emp, **auth.scope_filter()},
                                                  {"_id": 0, "name": 1, "relationship": 1, "card_no": 1, "age": 1,
                                                   "valid_up_to": 1, "policy_no": 1}))
        st.markdown(f"#### {emp}")
        if members:
            st.dataframe(members, hide_index=True, width="stretch")
        for e in errors:
            st.error(f"The {e} card is on record but its file could not be fetched. Check System health.",
                     icon=":material/cloud_off:")
        for i, c in enumerate(cards):
            _card_block(emp, c, i)
    if waiting:
        st.info(f"{len(waiting)} matching card(s) are waiting in the Review queue (no Employee ID yet).",
                icon=":material/fact_check:")
        for w in waiting:
            st.caption(f"{w.get('proposer')} · {', '.join(w.get('card_nos', []))} · {w.get('company_name')}")
    if not emp and not waiting:
        st.warning("Nothing found. Try the card number exactly as printed, or part of the name.")


def _bulk():
    st.caption("Paste Employee IDs or upload a sheet. Cards are packed one at a time, so large lists are safe.")
    c1, c2 = st.columns([2, 1])
    text = c1.text_area("Employee IDs (comma, space or one per line)", key="bulk_ids", height=110)
    sheet = c2.file_uploader("…or a sheet", type=["xlsx", "xls", "csv"], key="bulk_sheet")
    pol = c2.text_input("Policy (optional)", key="bulk_pol")
    ids = {i.strip().upper() for i in re.split(r"[,\s]+", text or "") if i.strip()}
    if sheet:
        df = read_sheet(sheet)
        col = robust_guess_column(list(df.columns), ["EMPLOYEE ID", "EMP ID", "EMPLOYEE CODE", "EMP CODE"]) or df.columns[0]
        col = st.selectbox("Employee ID column", list(df.columns), index=list(df.columns).index(col), key="bulk_col")
        ids |= {cell(v) for v in df[col] if cell(v)}
    if st.button(f"Build ZIP for {len(ids):,} employee(s)", type="primary", disabled=not ids, icon=":material/inventory_2:"):
        batches.drop_batch_result("bulk")
        ws = batches.new_batch_workspace()
        zpath = ws.zip_path("Bulk_ECards.zip")
        n, missing_files = 0, []
        bar = st.progress(0.0, text="Packing cards")
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            for row, data in storage.iter_bulk_cards(sorted(ids), pol or None, auth.company_scope()):
                if data:
                    zf.writestr(f"{row['policy_no']}_{re.sub(_SAFE, '_', row['emp_id'])}_{row['card_type']}.pdf", data)
                    n += 1
                else:
                    missing_files.append(row["emp_id"])
                bar.progress(min(1.0, n / max(len(ids), 1)), text=f"Packed {n} card(s)")
        found = set(get_db().ecards.distinct("emp_id", {"emp_id": {"$in": list(ids)}}))
        key = storage.upload_export(zpath, "Bulk_ECards.zip") if (n and storage.r2_enabled()) else None
        batches.store_batch_result("bulk", ws, zpath, "Bulk_ECards.zip", count=n, not_found=sorted(ids - found),
                                   unreadable=missing_files, export_key=key)
        audit.log("BULK_DOWNLOAD_BUILT", f"{len(ids)} ids", cards=n)
    res = st.session_state.get("batch_result_bulk")
    if res:
        st.success(f"Packed {res['count']} card(s).")
        if res.get("not_found"):
            with st.expander(f"{len(res['not_found'])} Employee ID(s) have no card"):
                st.write(", ".join(res["not_found"]))
        if res.get("unreadable"):
            st.warning(f"{len(res['unreadable'])} card file(s) could not be fetched: {', '.join(res['unreadable'][:10])}")
        c1, c2 = st.columns(2)
        with c1:
            batches.batch_file("bulk", "Download ZIP")
        link = storage.signed_link(res.get("export_key"), "Bulk_ECards.zip") if res.get("export_key") else None
        if link:
            c2.link_button("Secure link (15 min)", link, icon=":material/link:", width="stretch",
                           help="Share with a colleague who has to download it soon. It stops working after 15 minutes.")


def render():
    ui.page_header("Find & download", "Look up one employee, or download many cards at once.")
    t1, t2 = st.tabs(["One employee", "Many employees"])
    with t1:
        _single()
    with t2:
        if auth.can("download"):
            _bulk()
        else:
            st.info("Your role cannot download cards.")
