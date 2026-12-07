"""Reading tracker / mapping sheets, guessing their columns, and checking them before use."""

from __future__ import annotations

import re
from io import BytesIO

import pandas as pd


def read_sheet(uploaded) -> pd.DataFrame:
    """CSV or Excel upload -> DataFrame with a cleaned header row."""
    raw = pd.read_csv(uploaded) if uploaded.name.lower().endswith(".csv") else pd.read_excel(uploaded)
    return clean_and_align_dataframe(raw)


def cell(value) -> str:
    """Spreadsheet cell -> clean upper-case text ("123.0" -> "123", NaN -> "")."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    v = str(value).strip().upper()
    if v in ("NAN", "NONE", "NULL"):
        return ""
    return v[:-2] if v.endswith(".0") else v


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def check_sheet(df: pd.DataFrame, id_col=None, email_col=None, required=()) -> list:
    """Upfront checks so a bad tracker is caught before a batch starts. Returns warning strings."""
    issues = []
    for col in required:
        if col not in df.columns:
            issues.append(f"Column '{col}' is missing.")
    if id_col and id_col in df.columns:
        ids = df[id_col].map(cell)
        blank = int((ids == "").sum())
        if blank:
            issues.append(f"{blank} row(s) have no value in '{id_col}'.")
        filled = ids[ids != ""]
        dup = filled[filled.duplicated(keep=False)]
        if len(dup):
            sample = ", ".join(sorted(set(dup))[:5])
            issues.append(f"{len(dup)} row(s) share an ID in '{id_col}' (e.g. {sample}).")
    if email_col and email_col in df.columns:
        emails = df[email_col].astype(str).str.strip()
        bad = emails[(emails != "") & ~emails.str.lower().isin(["nan", "none"]) & ~emails.str.match(_EMAIL_RE)]
        if len(bad):
            issues.append(f"{len(bad)} e-mail address(es) look wrong (e.g. {bad.iloc[0]}).")
    return issues


def template_xlsx(columns, example_rows) -> bytes:
    out = BytesIO()
    with pd.ExcelWriter(out, engine="openpyxl") as w:
        pd.DataFrame(example_rows, columns=columns).to_excel(w, index=False)
    return out.getvalue()


def to_xlsx(df: pd.DataFrame, sheet="Report") -> bytes:
    out = BytesIO()
    with pd.ExcelWriter(out, engine="openpyxl") as w:
        df.to_excel(w, index=False, sheet_name=sheet[:31])
    return out.getvalue()


def guess_column(columns, keywords, index_fallback=0):
    for col in columns:
        for kw in keywords:
            if kw.upper() in str(col).upper(): return col
    return columns[index_fallback]

def parse_int_safe(val):
    if pd.isna(val): return None
    val_str = str(val).split('.')[0].strip()
    try: return int(val_str)
    except ValueError: return None

def clean_and_align_dataframe(df, forced_header_row=None):
    """
    Intelligently protects valid headers on Row 0 and only scans for multi-row headers
    if the spreadsheet starts with blank/unnamed rows or title banners.
    """
    if df.empty:
        return df

    KEYWORD_BANK = [
        "EMP", "EMPLOYEE", "ID", "MEMBER", "NAME", "INSURED", "EMAIL", "MAIL", 
        "RELATION", "RELATIONSHIP", "POLICY", "CARD", "DOB", "AGE", "GENDER", 
        "GHI", "SUM", "DOJ", "CO", "HAT", "ADDRESS", "UHID", "CODE", "STATUS", "CORP"
    ]

    # 1. If user explicitly picked a header row from the UI
    if forced_header_row is not None and 0 <= forced_header_row < len(df):
        raw_headers = df.iloc[forced_header_row].values
        clean_headers = []
        seen = {}
        for i, h in enumerate(raw_headers):
            h_clean = str(h).strip() if pd.notna(h) and str(h).strip() not in ["", "nan", "None"] else f"Column_{i+1}"
            if h_clean in seen:
                seen[h_clean] += 1
                h_clean = f"{h_clean}_{seen[h_clean]}"
            else:
                seen[h_clean] = 0
            clean_headers.append(h_clean)
        df.columns = clean_headers
        df = df.iloc[forced_header_row + 1:].reset_index(drop=True)
        return df.dropna(how="all").reset_index(drop=True)

    # 2. Check if current headers are ALREADY valid on Row 0
    cols_str = [str(c).strip().upper() for c in df.columns]
    current_header_score = sum(1 for c in cols_str if any(kw in c for kw in KEYWORD_BANK))
    unnamed_count = sum(1 for c in cols_str if "UNNAMED" in c or c in ["", "NAN", "NONE"])
    
    # If the file already has valid headers on row 0, PRESERVE THEM!
    if current_header_score >= 2 and (unnamed_count / len(cols_str)) <= 0.3:
        df.columns = [str(c).strip() for c in df.columns]
        return df.dropna(how="all").reset_index(drop=True)

    best_header_idx = None
    max_score = current_header_score
    scan_limit = min(15, len(df))
    for r_idx in range(scan_limit):
        row_vals = [str(x).strip().upper() for x in df.iloc[r_idx].values if pd.notna(x)]
        score = 0
        for val in row_vals:
            for kw in KEYWORD_BANK:
                if kw in val:
                    score += 1
                    break
        if score > max_score and score >= 2:
            max_score = score
            best_header_idx = r_idx

    if best_header_idx is not None:
        raw_headers = df.iloc[best_header_idx].values
        clean_headers = []
        seen = {}
        for i, h in enumerate(raw_headers):
            h_clean = str(h).strip() if pd.notna(h) and str(h).strip() not in ["", "nan", "None"] else f"Column_{i+1}"
            if h_clean in seen:
                seen[h_clean] += 1
                h_clean = f"{h_clean}_{seen[h_clean]}"
            else:
                seen[h_clean] = 0
            clean_headers.append(h_clean)
        df.columns = clean_headers
        df = df.iloc[best_header_idx + 1:].reset_index(drop=True)

    df.columns = [str(c).strip() for c in df.columns]
    return df.dropna(how="all").reset_index(drop=True)

def robust_guess_column(columns, primary_keywords, fallback_keywords=None):
    columns_upper = [str(c).strip().upper() for c in columns]
    for kw in primary_keywords:
        kw_up = kw.strip().upper()
        if kw_up in columns_upper: return columns[columns_upper.index(kw_up)]
    if fallback_keywords:
        for kw in fallback_keywords:
            kw_up = kw.strip().upper()
            if kw_up in columns_upper: return columns[columns_upper.index(kw_up)]
    for idx, col in enumerate(columns_upper):
        for kw in primary_keywords:
            kw_up = kw.strip().upper()
            if len(kw_up) > 1 and kw_up in col: return columns[idx]
    if fallback_keywords:
        for idx, col in enumerate(columns_upper):
            for kw in fallback_keywords:
                kw_up = kw.strip().upper()
                if len(kw_up) > 1 and kw_up in col: return columns[idx]
    return None
