"""Ingest by file name: individual card PDFs already named by Employee ID, plus a member list."""

import os

import streamlit as st

from capitup import audit, auth, storage, ui
from capitup.tabular import guess_column, read_sheet, robust_guess_column


def _module(title, card_type, key):
    with st.container(border=True):
        st.markdown(f"**{title}**")
        xl = st.file_uploader("Member list (CSV or Excel)", type=["xlsx", "xls", "csv"], key=f"m_{key}_xl")
        pdfs = st.file_uploader("Card PDFs named by Employee ID (e.g. EMP001.pdf)", type=["pdf"],
                                accept_multiple_files=True, key=f"m_{key}_pdf")
        if st.button(f"Ingest {card_type.title()} cards", type="primary", width="stretch", key=f"m_{key}_go",
                     disabled=not (xl and pdfs and auth.can("edit_cards")), icon=":material/upload:"):
            df = read_sheet(xl)
            cols = list(df.columns)
            emp_c = guess_column(cols, ["EMP", "ID", "HAT", "CO"])
            name_c = robust_guess_column(cols, ["NAME", "MEMBER", "INSURED"])
            comp_c = robust_guess_column(cols, ["COMPANY", "CORPORATE", "CLIENT"])
            pol_c = robust_guess_column(cols, ["POLICY", "POL"])
            company = str(df.iloc[0][comp_c]).strip().upper() if comp_c else f"{card_type}_CORP"
            policy = str(df.iloc[0][pol_c]).strip().upper() if pol_c else "UNKNOWN"
            ok, skipped = 0, []
            bar = st.progress(0.0)
            from views._shared import save_directory_entry
            for i, f in enumerate(pdfs):
                eid = os.path.splitext(f.name)[0].strip().upper()
                rows = df[df[emp_c].astype(str).str.strip().str.upper() == eid]
                if rows.empty:
                    skipped.append(f.name)
                else:
                    save_directory_entry(eid, str(rows.iloc[0][name_c]) if name_c else "", "", policy, company)
                    storage.save_card(eid, f.getvalue(), st.session_state.get("username", ""), [], policy, card_type, company)
                    ok += 1
                bar.progress((i + 1) / len(pdfs))
            storage.live_tenants_and_policies.clear()
            audit.log("FILES_INGESTED", company, card_type=card_type, cards=ok, skipped=len(skipped))
            st.success(f"{ok} {card_type.lower()} card(s) saved.")
            if skipped:
                with st.expander(f"{len(skipped)} file(s) not in the member list"):
                    st.write(", ".join(skipped))


def render():
    ui.page_header("Ingest by file name", "For cards that are already one PDF per employee, named by Employee ID.")
    c1, c2 = st.columns(2)
    with c1:
        _module("Base policy", "BASE", "base")
    with c2:
        _module("Top-up policy", "TOPUP", "top")
