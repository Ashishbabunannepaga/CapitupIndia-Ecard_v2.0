"""Ingest e-cards: split booklets, file every card, and report on the batch."""

import logging
import os
import re
import time
from datetime import datetime

import fitz
import pandas as pd
import streamlit as st

from capitup import audit, auth, batches, mailer, storage, ui
from capitup.ocr import make_lazy_ocr_reader
from capitup.pipeline.parser import extract_metadata_from_text
from capitup.pipeline.splitter import (build_family_zip, detect_card_boundaries_adaptive, release_pdf_caches,
                                       safe_name, scan_document)
from capitup.tabular import cell, check_sheet, read_sheet, robust_guess_column, template_xlsx, to_xlsx

STEPS = ["Client & policy", "Tracker (optional)", "Upload", "Process", "Results"]
NEW_COMPANY, NEW_POLICY = "New company…", "New policy…"
SOURCE_LABEL = {"label": "Printed on card", "tracker": "Tracker sheet", "parser": "Text parser",
                "ocr": "Scanned (OCR)", "none": "Not found"}


def _client_policy():
    tenants = storage.live_tenants_and_policies()
    c1, c2 = st.columns(2)
    with c1:
        sel = st.selectbox("Client company", [NEW_COMPANY] + sorted(tenants), key="u_comp_select",
                           help="Companies already in the system. Pick one, or add a new one.")
        company = st.text_input("Company name", value="" if sel == NEW_COMPANY else sel, key=f"u_comp_{sel}",
                                placeholder="e.g. ASA BHANU TECHNICAL SERVICES LIMITED")
    with c2:
        pols = tenants.get(sel, [])
        psel = st.selectbox("Policy number", [NEW_POLICY] + pols, key="u_pol_select")
        policy = st.text_input("Policy number to file under", value="" if psel == NEW_POLICY else psel,
                               key=f"u_pol_{psel}", placeholder="Leave blank to read it from each card")
    comp_p = re.sub(r'[\\/*?:"<>|]', "", company).strip().replace(" ", "_").upper() if company else "AUTO_DETECT"
    pol_p = re.sub(r'[\\/*?:"<>|]', "", policy).strip().replace(" ", "_").upper() if policy else "AUTO_DETECT"
    st.caption(f"Cards are filed at  ecards / {comp_p} / {pol_p} / BASE or TOPUP / Employee ID.pdf")
    return company, policy, comp_p


def _tracker():
    use = st.toggle("Use a tracker sheet to match card numbers to Employee IDs", key="u_use_tracker",
                    help="Needed for insurers whose cards print no Employee ID (for example Bajaj).")
    mapping = {}
    if not use:
        return mapping
    c1, c2 = st.columns([3, 1])
    t_file = c1.file_uploader("Tracker (CSV or Excel)", type=["xlsx", "xls", "csv"], key="u_tracker_sheet")
    c2.download_button("Template", template_xlsx(["Card No / UHID", "Employee ID", "Name", "Relationship"],
                                                 [["IL1234567890", "EMP001", "Asha Rao", "Self"],
                                                  ["IL1234567891", "EMP001", "Ravi Rao", "Spouse"]]),
                       file_name="Tracker_Template.xlsx", icon=":material/table:", width="stretch")
    if t_file:
        df = read_sheet(t_file)
        cols = list(df.columns)
        g_u = robust_guess_column(cols, ["UHID", "CARD NO", "ID CARD NO", "CARD NUMBER", "MEMBER ID"]) or cols[0]
        g_e = robust_guess_column(cols, ["EMPLOYEE ID", "EMP ID", "EMPLOYEE CODE", "EMP CODE", "STAFF ID", "CO", "HAT"]) \
            or (cols[1] if len(cols) > 1 else cols[0])
        m1, m2 = st.columns(2)
        ucol = m1.selectbox("Card number / UHID column", cols, index=cols.index(g_u), key="u_map_uhid_col")
        ecol = m2.selectbox("Employee ID column", cols, index=cols.index(g_e), key="u_map_eid_col")
        for issue in check_sheet(df, id_col=ucol):
            st.warning(issue, icon=":material/warning:")
        for _, r in df.iterrows():
            u, e = cell(r[ucol]), cell(r[ecol])
            if u and e:
                mapping[u] = e
        st.success(f"{len(mapping):,} card numbers mapped to Employee IDs.", icon=":material/check_circle:")
    return mapping


def _preview(pdf_file, slice_pages):
    """Draw the detected cut lines on the first pages, without saving anything."""
    with fitz.open(stream=pdf_file.getvalue(), filetype="pdf") as doc:
        n = min(3, len(doc))
        cols = st.columns(n) if n else []
        for i in range(n):
            page = doc[i]
            rects = detect_card_boundaries_adaptive(page) if slice_pages else [page.rect]
            for r in rects:
                page.draw_rect(r, color=(0.76, 0.61, 0.22), width=2)
            cols[i].image(page.get_pixmap(dpi=60).tobytes("png"), caption=f"Page {i + 1}: {len(rects)} card(s)",
                          width="stretch")
    release_pdf_caches()


def _run_batch(pdf_files, company, policy, comp_p, mapping, opts):
    user = st.session_state.get("username", "")
    held = batches.acquire_heavy_lock(user, "ingest")
    if held:
        st.warning(f"Another large batch is running ({held.get('what')} by {held.get('owner')}). "
                   "To keep the server inside its memory, please start yours when it finishes.",
                   icon=":material/hourglass_top:")
        return
    batch_id = batches.new_batch_id()
    started = time.time()
    batches.drop_batch_result("universal")
    workspace = batches.new_batch_workspace()
    ocr_reader = make_lazy_ocr_reader()
    all_units, failed, save_errors, rows = [], [], [], []
    saved_counts = {"R2": 0, "DB": 0, "PENDING": 0, "UNCHANGED": 0, "QUEUE": 0}
    try:
        with st.status(f"Processing {len(pdf_files)} file(s)…", expanded=True) as status:
            bar = st.progress(0.0)
            for idx, f in enumerate(pdf_files):
                t0 = time.time()
                try:
                    with fitz.open(stream=f.getvalue(), filetype="pdf") as doc:
                        units, _ = scan_document(doc, f.name, workspace, slice_pages=opts["slice"],
                                                 merge_families=opts["merge"], tracker_map=mapping or None,
                                                 ocr_text_for=ocr_reader, fallback_parser=extract_metadata_from_text)
                    all_units.extend(units)
                    st.write(f"{f.name}: {len(units)} card(s) in {time.time() - t0:.1f} s")
                except Exception as e:
                    logging.exception("Could not process %s", f.name)
                    failed.append(f"{f.name}: {e}")
                    st.write(f"{f.name}: could not be read ({e})")
                done = idx + 1
                rate = len(all_units) / max(time.time() - started, 0.1)
                eta = (time.time() - started) / done * (len(pdf_files) - done)
                bar.progress(0.6 * done / len(pdf_files),
                             text=f"File {done} of {len(pdf_files)} · {rate:.1f} cards/s · about {eta:.0f} s left")

            # Duplicates: same card text seen twice in this batch
            seen, dup_hashes = {}, set()
            for u in all_units:
                if u.content_hash:
                    if u.content_hash in seen:
                        dup_hashes.add(u.content_hash)
                    seen[u.content_hash] = True

            def file_name_for(eid, metadata, first, topup):
                safe_eid = safe_name(eid)
                primary = getattr(metadata[0], "name", None) if metadata else None
                clean = re.sub(r"[^A-Za-z0-9]", "_", primary or "").strip("_")
                fmt = opts["naming"]
                if fmt == "id":
                    return f"{safe_eid}.pdf"
                if fmt == "id_name" and clean:
                    return f"{safe_eid}_{clean}.pdf"
                if opts["merge"]:
                    return f"{safe_eid}_Family_ECard.pdf"
                return f"{safe_eid}_ECard.pdf"

            def pol_comp(first):
                p_no = policy.strip().upper() if policy else (first.policy_no or "UNKNOWN_POLICY")
                c_nm = company.strip().upper() if company else (first.company_name or "GENERAL_CORP")
                return p_no, c_nm

            last_saved = {}

            def on_output(eid, pdf_bytes, metadata, first, topup):
                p_no, c_nm = pol_comp(first)
                try:
                    res = storage.save_card(eid, pdf_bytes, user, metadata, p_no, "TOPUP" if topup else "BASE", c_nm,
                                            insurer=first.insurer, tpa=first.tpa, card_no=first.card_no,
                                            content_hash=first.content_hash, batch_id=batch_id)
                except Exception as e:
                    logging.exception("Could not save card %s", eid)
                    save_errors.append(f"{eid}: {e}")
                    res = "ERROR"
                saved_counts[res] = saved_counts.get(res, 0) + 1
                last_saved["status"] = res

            def on_unassigned(label, pdf_bytes, metadata, first, topup, units):
                p_no, c_nm = pol_comp(first)
                try:
                    res = storage.save_unassigned(label, pdf_bytes, metadata, units, policy_no=p_no, company_name=c_nm,
                                                  card_type="TOPUP" if topup else "BASE", username=user,
                                                  batch_id=batch_id)
                    saved_counts["QUEUE"] += 1
                except Exception as e:
                    logging.exception("Could not store unassigned card %s", label)
                    save_errors.append(f"{label}: {e}")
                    res = "ERROR"
                last_saved["status"] = "REVIEW_QUEUE" if res != "ERROR" else "ERROR"

            def on_written(name, label, has_eid, units):
                first = units[0]
                note = []
                if any(u.content_hash in dup_hashes for u in units):
                    note.append("Same card appears more than once in this batch")
                where = {"R2": "Cloud storage", "DB": "Database", "PENDING": "Waiting to upload (kept safe)",
                         "UNCHANGED": "Already stored (unchanged)", "REVIEW_QUEUE": "Review queue",
                         "ERROR": "Not saved"}.get(last_saved.pop("status", ""), "")
                if not opts["save"]:
                    where = "ZIP only"
                rows.append([name, label if has_eid else "", (first.proposer or first.member_name or "") if not has_eid
                             else (first.member_name or ""), first.card_no or "", first.insurer or "", first.tpa or "",
                             "TOPUP" if any(u.is_topup for u in units) else "BASE",
                             first.source_name, ", ".join(str(u.page_num) for u in units),
                             SOURCE_LABEL.get(first.eid_source, first.eid_source),
                             min((u.confidence for u in units), key=["Low", "Medium", "High"].index),
                             where, "; ".join(note)])

            status.update(label=f"Merging and saving {len(all_units)} cards…")
            zip_name = f"{comp_p}_ECards.zip"
            zip_path = workspace.zip_path(zip_name)
            files, unmapped = build_family_zip(
                all_units, zip_path, merge_families=opts["merge"], file_name_for=file_name_for,
                on_output=on_output if opts["save"] else None,
                on_unassigned=on_unassigned if opts["save"] else None,
                on_written=on_written,
                progress=lambda fr: bar.progress(0.6 + 0.4 * fr, text="Merging families and saving"))

            auto = storage.auto_assign_from_map(mapping, user, policy or None) if (mapping and opts["save"]) else 0
            insurers = {}
            for u in all_units:
                k = u.insurer or "Not recognised"
                insurers[k] = insurers.get(k, 0) + 1
            report = batches.report_frame(rows)
            report_name = f"{comp_p}_Batch_Report_{datetime.now():%Y%m%d_%H%M}.xlsx"
            report_path = workspace.zip_path(report_name)
            with open(report_path, "wb") as fh:
                fh.write(to_xlsx(report, "Cards"))
            report_key = storage.upload_export(report_path, f"report_{batch_id}.xlsx") if storage.r2_enabled() else None
            workspace.drop_cards()
            release_pdf_caches()
            elapsed = time.time() - started
            status.update(label=f"Done: {len(all_units)} cards in {elapsed:.0f} s", state="complete", expanded=False)
    finally:
        batches.release_heavy_lock(user)

    low = int((report["Confidence"] == "Low").sum()) if not report.empty else 0
    summary = dict(cards=len(all_units), files=files, company=comp_p, unmapped=unmapped, failed=failed,
                   save_errors=save_errors, insurers=insurers, ocr_pages=ocr_reader.state["used"],
                   ocr_missing=ocr_reader.state["tried"] and ocr_reader.state["engine"] is None,
                   saved=saved_counts, auto_assigned=auto, low_confidence=low, duplicates=len(dup_hashes),
                   report_path=report_path, report_name=report_name, batch_id=batch_id, elapsed=elapsed)
    batches.store_batch_result("universal", workspace, zip_path, zip_name, **summary)
    batches.save_batch_record(batch_id, started_at=datetime.utcfromtimestamp(started), finished_at=datetime.utcnow(),
                              user=user, company=company.strip().upper() or comp_p, policy=policy.strip().upper(),
                              files=len(pdf_files), cards=len(all_units), outputs=files, unassigned=len(unmapped),
                              auto_assigned=auto, failed_files=len(failed), save_errors=len(save_errors),
                              low_confidence=low, duplicates=len(dup_hashes), insurers=insurers,
                              ocr_pages=ocr_reader.state["used"], saved=saved_counts, report_key=report_key,
                              saved_to_storage=opts["save"], seconds=round(elapsed, 1),
                              rows=rows if len(rows) <= 3000 and not report_key else None)
    audit.log("BATCH_INGESTED", batch_id, company=comp_p, files=len(pdf_files), cards=len(all_units),
              unassigned=len(unmapped))
    storage.live_tenants_and_policies.clear()

    if opts["digest"] and st.session_state.get("user_email") and mailer.smtp_configured():
        body = (f"<p>Batch <b>{batch_id}</b> for <b>{comp_p}</b> finished.</p><ul>"
                f"<li>{len(all_units)} cards from {len(pdf_files)} file(s) into {files} family files</li>"
                f"<li>{len(unmapped)} without an Employee ID (in the Review queue)</li>"
                f"<li>{low} low-confidence card(s), {len(failed)} unreadable file(s)</li></ul>"
                "<p>The full report is attached.</p>")
        with open(report_path, "rb") as fh:
            mailer.send_html(st.session_state["user_email"], f"Batch report: {comp_p}", body,
                             [(report_name, fh.read(), "vnd.openxmlformats-officedocument.spreadsheetml.sheet")])

    batches.reset_uploader("v1upload")
    st.toast(f"{len(all_units)} cards processed", icon=":material/task_alt:")
    st.rerun()


def _results():
    res = st.session_state.get("batch_result_universal")
    if not res:
        return
    st.subheader("Results")
    m = st.columns(5)
    m[0].metric("Cards read", f"{res['cards']:,}")
    m[1].metric("Family files", f"{res['files']:,}")
    m[2].metric("In review queue", len(res.get("unmapped") or []),
                help="Cards that print no Employee ID. Assign them in the Review queue.")
    m[3].metric("Low confidence", res.get("low_confidence", 0), help="Check these in the batch report.")
    m[4].metric("Time", f"{res.get('elapsed', 0):.0f} s")
    if res.get("insurers"):
        ui.show_pills([f"{k}: {v}" for k, v in sorted(res["insurers"].items(), key=lambda kv: -kv[1])], "blue")
    s = res.get("saved", {})
    if s:
        parts = [f"{s.get('R2', 0) + s.get('DB', 0)} saved", f"{s.get('UNCHANGED', 0)} already up to date"]
        if s.get("PENDING"):
            parts.append(f"{s['PENDING']} kept safe and waiting to upload (retried automatically)")
        if res.get("auto_assigned"):
            parts.append(f"{res['auto_assigned']} waiting card(s) filed from the tracker")
        st.caption(" · ".join(parts))
    if res.get("duplicates"):
        st.info(f"{res['duplicates']} card(s) appear more than once in the uploaded files. See the report's Note column.",
                icon=":material/content_copy:")
    if res.get("ocr_pages"):
        st.caption(f"OCR read {res['ocr_pages']} scanned page(s) without digital text.")
    if res.get("ocr_missing"):
        st.warning("Some pages are scanned images and OCR is not available on this server, so they could not be read.")
    if res.get("unmapped"):
        with st.expander(f"Cards without an Employee ID ({len(res['unmapped'])})", icon=":material/help:"):
            st.caption("They are in the ZIP's No_Employee_ID folder and in the Review queue, where you can file them "
                       "under the right employee.")
            for w in res["unmapped"]:
                st.write(w)
    if res.get("failed"):
        with st.expander(f"Files that could not be read ({len(res['failed'])})", icon=":material/error:"):
            for w in res["failed"]:
                st.write(w)
    if res.get("save_errors"):
        with st.expander(f"Cards that could not be saved ({len(res['save_errors'])})", icon=":material/error:", expanded=True):
            for w in res["save_errors"]:
                st.write(w)
    c1, c2 = st.columns(2)
    with c1:
        batches.batch_file("universal", "Download family ZIP")
    with c2:
        batches.batch_file("universal", "Download batch report", path_key="report_path", name_key="report_name",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", type_="secondary")
    st.caption("Uploaded PDFs are cleared after processing to free server memory.")


def render():
    ui.page_header("Ingest e-cards", "Split insurer booklets into family e-cards, file them, and get a batch report.")
    has_result = bool(st.session_state.get("batch_result_universal"))

    with st.container(border=True):
        st.markdown("**1. Client and policy**")
        company, policy, comp_p = _client_policy()
    with st.container(border=True):
        st.markdown("**2. Tracker sheet (optional)**")
        mapping = _tracker()
    with st.container(border=True):
        st.markdown("**3. Upload e-card PDFs**")
        pdf_files = st.file_uploader("Master booklets or individual cards", type=["pdf"], accept_multiple_files=True,
                                     key=batches.uploader_key("v1upload"))
        o1, o2, o3 = st.columns(3)
        slice_pages = o1.checkbox("Cut multi-card pages", value=True,
                                  help="Finds each card on pages that hold several. Single-card pages stay whole.")
        merge = o2.checkbox("One file per family", value=True, help="Merges all cards of one employee into one PDF.")
        save = o3.checkbox("Save to the platform", value=True,
                           help="Off = ZIP only (a dry run): nothing is stored and nobody is e-mailed.")
        naming = st.radio("File names in the ZIP", ["id", "family", "id_name"], horizontal=True,
                          format_func={"id": "Employee ID (EMP001.pdf)", "family": "EMP001_Family_ECard.pdf",
                                       "id_name": "Employee ID + name"}.get, key="u_naming")
        digest = st.checkbox("E-mail me the batch report when it finishes", value=False,
                             disabled=not st.session_state.get("user_email"))
        if pdf_files:
            total_mb = sum(f.size for f in pdf_files) / 1024 / 1024
            st.caption(f"{len(pdf_files)} file(s), {total_mb:.1f} MB")
            with st.expander("Preview how the first file will be cut", icon=":material/preview:"):
                _preview(pdf_files[0], slice_pages)

    current = 4 if has_result else (2 if not pdf_files else 3)
    ui.stepper(STEPS, current)
    if pdf_files and st.button("Process, split and file e-cards", type="primary", width="stretch",
                               icon=":material/play_arrow:"):
        _run_batch(pdf_files, company, policy, comp_p, mapping,
                   {"slice": slice_pages, "merge": merge, "save": save, "naming": naming, "digest": digest})
    _results()
