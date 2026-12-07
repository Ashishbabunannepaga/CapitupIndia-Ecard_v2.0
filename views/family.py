"""Merge families: combine individual card PDFs into one file per employee, using a tracker (ZIP only)."""

import re
import zipfile

import fitz
import streamlit as st

from capitup import audit, batches, ui
from capitup.pipeline.splitter import release_pdf_caches
from capitup.tabular import cell, check_sheet, read_sheet, robust_guess_column

NAMING = {
    "underscore": "Underscores (TIPL_EIN_2421_Family_ECard.pdf)",
    "hyphen": "Hyphens (TIPL-EIN-2421_Family_ECard.pdf)",
    "folders": "Keep sub-folders (TIPL/EIN/2421_Family_ECard.pdf)",
}


def _merge(f_pdfs, u_to_e, naming):
    user = st.session_state.get("username", "")
    held = batches.acquire_heavy_lock(user, "merge families")
    if held:
        st.warning(f"Another large batch is running ({held.get('what')} by {held.get('owner')}). Please try when it finishes.")
        return
    try:
        batches.drop_batch_result("family")
        workspace = batches.new_batch_workspace()
        groups, unmatched = {}, []
        bar = st.progress(0.0, text="Matching files to employees")
        for i, pdf in enumerate(f_pdfs):
            cname = re.sub(r"(\.PDF|_ECARD|_CARD|_FAMILY).*$", "", pdf.name.upper()).strip()
            eid = u_to_e.get(cname) or next((u_to_e[k] for k in u_to_e if k in cname or cname in k), None)
            (groups.setdefault(eid, []) if eid else unmatched).append(i)
            bar.progress(0.2 * (i + 1) / len(f_pdfs), text="Matching files to employees")
        zip_name = "Family_ECards.zip"
        zip_path = workspace.zip_path(zip_name)
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            for n, (eid, idxs) in enumerate(groups.items(), start=1):
                merged = fitz.open()
                for i in idxs:
                    with fitz.open(stream=f_pdfs[i].getvalue(), filetype="pdf") as src:
                        merged.insert_pdf(src)
                if naming == "underscore":
                    out = f"{re.sub(r'[/*?:<>|]', '_', eid)}_Family_ECard.pdf"
                elif naming == "hyphen":
                    out = f"{re.sub(r'[/*?:<>|]', '-', eid)}_Family_ECard.pdf"
                else:
                    out = f"{eid}_Family_ECard.pdf"
                zf.writestr(out, merged.tobytes(garbage=4, deflate=True))
                merged.close()
                if n % 25 == 0:
                    release_pdf_caches()
                bar.progress(0.2 + 0.8 * n / max(len(groups), 1), text=f"Merged {n} of {len(groups)} families")
            for i in unmatched:
                zf.writestr(f"Unmatched_Cards/{f_pdfs[i].name}", f_pdfs[i].getvalue())
        release_pdf_caches()
        batches.store_batch_result("family", workspace, zip_path, zip_name,
                                   uploaded=len(f_pdfs), families=len(groups), unmatched=len(unmatched))
        audit.log("FAMILIES_MERGED", zip_name, files=len(f_pdfs), families=len(groups), unmatched=len(unmatched))
    finally:
        batches.release_heavy_lock(user)
    batches.reset_uploader("fam_pdfs")
    st.rerun()


def render():
    ui.page_header("Merge families", "Combine individual card PDFs into one file per employee using a tracker. Output is a ZIP only.")
    with st.container(border=True):
        st.markdown("**1. Tracker sheet**")
        mf = st.file_uploader("Active list tracker (CSV or Excel)", type=["xlsx", "xls", "csv"], key="fam_mf")
        if not mf:
            ui.empty_state("Start with the tracker", "It tells the app which card number belongs to which employee.")
            return
        df = read_sheet(mf)
        cols = list(df.columns)
        g_u = robust_guess_column(cols, ["UHID", "ID CARD NO", "CARD NO", "CARD NUMBER", "MEMBER ID"]) or cols[0]
        g_e = robust_guess_column(cols, ["EMPLOYEE ID", "EMP ID", "EMPLOYEE CODE", "EMP CODE", "STAFF ID", "CO", "HAT"]) \
            or (cols[1] if len(cols) > 1 else cols[0])
        c1, c2 = st.columns(2)
        ucol = c1.selectbox("Card number / UHID column", cols, index=cols.index(g_u), key="fam_uhid_col")
        ecol = c2.selectbox("Employee ID column", cols, index=cols.index(g_e), key="fam_emp_col_v3")
        for issue in check_sheet(df, id_col=ucol):
            st.warning(issue, icon=":material/warning:")
        naming = st.radio("File names for IDs with slashes", list(NAMING), format_func=NAMING.get, horizontal=True,
                          key="fam_naming")
    with st.container(border=True):
        st.markdown("**2. Card PDFs**")
        f_pdfs = st.file_uploader("Individual e-card PDFs", type=["pdf"], accept_multiple_files=True,
                                  key=batches.uploader_key("fam_pdfs"))
        if f_pdfs and st.button("Merge into family files", type="primary", width="stretch", icon=":material/merge:"):
            u_to_e = {cell(r[ucol]): cell(r[ecol]) for _, r in df.iterrows() if cell(r[ucol]) and cell(r[ecol])}
            _merge(f_pdfs, u_to_e, naming)

    res = st.session_state.get("batch_result_family")
    if res:
        m = st.columns(3)
        m[0].metric("Cards uploaded", res["uploaded"])
        m[1].metric("Families", res["families"])
        m[2].metric("Unmatched", res["unmatched"])
        batches.batch_file("family", "Download family files")
