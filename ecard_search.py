"""Find E-Cards tab: browse company -> policy -> employees, or quick-find one employee.

Cards live in Cloudflare R2 as ``ecards/<COMPANY>/<POLICY>/<CARD_TYPE>/<EMP_ID>.pdf`` (see
``save_card_to_db`` in app.py). MongoDB holds who each card belongs to (``ecards``, ``card_members``,
``directory``).

Free-tier care:
* Folder and file listings are cached for 10 minutes (R2 list calls are Class A operations), and
  only the picked company/policy is listed, never the whole bucket on every rerun.
* PDFs are fetched only for the cards a user opens or zips, never for the whole table.

Everything the module needs from app.py is passed into ``render_find_ecards`` so the same code can
move into the v3.0 ``views/`` layout unchanged.
"""

import os
import re
import zipfile
from datetime import datetime

import fitz
import pandas as pd
import streamlit as st

ROOT = "ecards/"
LIST_TTL = 600  # seconds a folder listing is reused before R2 is asked again
_ILLEGAL = r'[\\/*?:"<>|]'
_SELF = re.compile(r"SELF|EMPLOYEE|PRIMARY|INSURED|PROPOSER", re.I)


# ----------------------------------------------------------------------------------------------
# Pure helpers (unit tested)
# ----------------------------------------------------------------------------------------------
def folder_for(value):
    """Folder name app.py uses for a company or policy (illegal characters removed, spaces -> _)."""
    return re.sub(_ILLEGAL, "", str(value or "").strip().upper()).strip().replace(" ", "_")


def label_for(folder):
    return folder.replace("_", " ")


def norm_term(term):
    """Upper-cased term, and the same term without spaces, hyphens, slashes or dots (card numbers)."""
    t = str(term or "").strip().upper()
    return t, re.sub(r"[\s\-/.]", "", t)


def parse_card_key(key, company, policy):
    """``ecards/C/P/TYPE/EMP.pdf`` -> (card_type, file_stem); None for anything else."""
    prefix = f"{ROOT}{company}/{policy}/"
    if not key.startswith(prefix) or not key.lower().endswith(".pdf"):
        return None
    rest = key[len(prefix):].split("/")
    if len(rest) != 2 or not rest[1][:-4]:
        return None
    return rest[0], rest[1][:-4]


def build_policy_table(files, card_docs, members, directory):
    """One row per employee in a policy folder.

    files:     [{"key", "card_type", "stem", "size", "modified"}] from the R2 listing
    card_docs: Mongo ``ecards`` docs whose r2_key is in this folder (gives the real Employee ID)
    members:   Mongo ``card_members`` docs for those employees
    directory: Mongo ``directory`` docs for those employees
    """
    emp_by_key = {d["r2_key"]: d for d in card_docs if d.get("r2_key")}
    mem_by_emp, dir_by_emp = {}, {}
    for m in members:
        mem_by_emp.setdefault(m.get("emp_id"), []).append(m)
    for d in directory:
        dir_by_emp.setdefault(d.get("emp_id"), d)

    rows = {}
    for f in files:
        doc = emp_by_key.get(f["key"], {})
        emp = doc.get("emp_id") or f["stem"]
        r = rows.setdefault(emp, {"Employee ID": emp, "Name": "", "E-mail": "", "Card types": set(),
                                  "Family members": 0, "Card numbers": "", "Last upload": None,
                                  "keys": [], "policy_no": doc.get("policy_no")})
        r["Card types"].add(f["card_type"])
        r["keys"].append((f["card_type"], f["key"]))
        mod = f.get("modified")
        if mod is not None and (r["Last upload"] is None or mod > r["Last upload"]):
            r["Last upload"] = mod
        if not r["policy_no"]:
            r["policy_no"] = doc.get("policy_no")

    for emp, r in rows.items():
        mems = mem_by_emp.get(emp, [])
        if r["policy_no"]:
            mems = [m for m in mems if not m.get("policy_no") or m.get("policy_no") == r["policy_no"]] or mems
        head = next((m for m in mems if _SELF.search(str(m.get("relationship") or ""))), mems[0] if mems else None)
        d = dir_by_emp.get(emp, {})
        r["Name"] = (d.get("name") or (head or {}).get("name") or "").strip()
        r["E-mail"] = (d.get("email") or "").strip()
        r["Family members"] = len({(m.get("name"), m.get("relationship")) for m in mems})
        r["Card numbers"] = ", ".join(sorted({str(m["card_no"]) for m in mems if m.get("card_no")}))
        r["Card types"] = ", ".join(sorted(r["Card types"]))
    return sorted(rows.values(), key=lambda r: r["Employee ID"])


def filter_rows(rows, text, card_types=None):
    """Rows whose Employee ID, name, e-mail or card number contains ``text``."""
    t, n = norm_term(text)
    out = []
    for r in rows:
        if card_types and not set(r["Card types"].split(", ")) & set(card_types):
            continue
        if t:
            hay = " ".join([r["Employee ID"], r["Name"], r["E-mail"], r["Card numbers"]]).upper()
            hay_n = re.sub(r"[\s\-/.]", "", hay)
            if t not in hay and (not n or n not in hay_n):
                continue
        out.append(r)
    return out


def quick_find(db, term, company_folder=None, limit=50):
    """Employees matching an Employee ID, name, card number or e-mail, across all companies.

    Returns [{"Employee ID", "Name", "Company", "Policy", "Card types", "cards": [ecards docs]}].
    """
    t, n = norm_term(term)
    if len(n) < 2:
        return []
    proj = {"pdf_binary": 0}
    pairs = set()  # (emp_id, policy_no or None)
    rx = {"$regex": re.escape(t), "$options": "i"}

    for d in db.ecards.find({"emp_id": {"$in": list({t, n})}}, {"emp_id": 1, "policy_no": 1}).limit(limit):
        pairs.add((d["emp_id"], d.get("policy_no")))
    if not pairs:  # partial Employee ID
        for d in db.ecards.find({"emp_id": {"$regex": "^" + re.escape(t)}}, {"emp_id": 1, "policy_no": 1}).limit(limit):
            pairs.add((d["emp_id"], d.get("policy_no")))
    for m in db.card_members.find({"card_no": {"$in": list({t, n})}}, {"emp_id": 1, "policy_no": 1}).limit(limit):
        pairs.add((m["emp_id"], m.get("policy_no")))
    if "@" in t:
        for d in db.directory.find({"email": t.lower()}, {"emp_id": 1, "policy_no": 1}).limit(limit):
            pairs.add((d["emp_id"], d.get("policy_no")))
    if len(t) >= 3 and not pairs:
        for m in db.card_members.find({"name": rx}, {"emp_id": 1, "policy_no": 1}).limit(limit):
            pairs.add((m["emp_id"], m.get("policy_no")))
        for d in db.directory.find({"name": rx}, {"emp_id": 1, "policy_no": 1}).limit(limit):
            pairs.add((d["emp_id"], d.get("policy_no")))
    if not pairs:
        return []

    emp_ids = sorted({p[0] for p in pairs})[: limit]
    cards = list(db.ecards.find({"emp_id": {"$in": emp_ids}}, proj))  # every policy the employee is on
    names = {}
    for d in db.directory.find({"emp_id": {"$in": emp_ids}}, {"emp_id": 1, "policy_no": 1, "name": 1}):
        names.setdefault((d["emp_id"], d.get("policy_no")), d.get("name"))
    for m in db.card_members.find({"emp_id": {"$in": emp_ids}}, {"emp_id": 1, "policy_no": 1, "name": 1, "relationship": 1}):
        if _SELF.search(str(m.get("relationship") or "")):
            names.setdefault((m["emp_id"], m.get("policy_no")), m.get("name"))

    grouped = {}
    for c in cards:
        key = (c["emp_id"], c.get("policy_no"))
        if company_folder and folder_for(c.get("company_name")) != company_folder:
            continue
        g = grouped.setdefault(key, {"Employee ID": c["emp_id"], "Name": names.get(key) or "",
                                     "Company": label_for(folder_for(c.get("company_name"))),
                                     "Policy": c.get("policy_no") or "", "types": set(), "cards": []})
        g["types"].add(c.get("card_type") or "")
        g["cards"].append(c)
    out = []
    for g in grouped.values():
        g["Card types"] = ", ".join(sorted(t for t in g.pop("types") if t))
        out.append(g)
    return sorted(out, key=lambda g: (g["Employee ID"], g["Policy"]))


# ----------------------------------------------------------------------------------------------
# Cached R2 listings (one folder level at a time)
# ----------------------------------------------------------------------------------------------
def _subfolders(s3, bucket, prefix):
    out = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix, Delimiter="/"):
        for cp in page.get("CommonPrefixes", []) or []:
            name = cp["Prefix"][len(prefix):].strip("/")
            if name:
                out.append(name)
    return sorted(set(out))


@st.cache_data(ttl=LIST_TTL, show_spinner="Reading companies from cloud storage…")
def list_companies(_s3, bucket):
    return [c for c in _subfolders(_s3, bucket, ROOT) if c not in ("UNKNOWN_COMPANY",)]


@st.cache_data(ttl=LIST_TTL, show_spinner="Reading policies…")
def list_policies(_s3, bucket, company):
    return _subfolders(_s3, bucket, f"{ROOT}{company}/")


@st.cache_data(ttl=LIST_TTL, show_spinner="Reading the e-cards in this policy…")
def list_policy_files(_s3, bucket, company, policy):
    files = []
    prefix = f"{ROOT}{company}/{policy}/"
    for page in _s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for o in page.get("Contents", []) or []:
            parsed = parse_card_key(o["Key"], company, policy)
            if parsed:
                files.append({"key": o["Key"], "card_type": parsed[0], "stem": parsed[1],
                              "size": o.get("Size", 0), "modified": o.get("LastModified")})
    return files


@st.cache_data(ttl=LIST_TTL, show_spinner=False)
def _policy_people(_db, company, policy, keys):
    """Mongo records for the cards in one policy folder (cached with the listing)."""
    keys = list(keys)
    docs = list(_db.ecards.find({"r2_key": {"$in": keys}}, {"pdf_binary": 0, "_id": 0})) if keys else []
    emp_ids = sorted({d["emp_id"] for d in docs})
    pols = sorted({d["policy_no"] for d in docs if d.get("policy_no")})
    q = {"emp_id": {"$in": emp_ids}}
    if pols:
        q["policy_no"] = {"$in": pols}
    mems = list(_db.card_members.find({"emp_id": {"$in": emp_ids}}, {"_id": 0})) if emp_ids else []
    dirs = list(_db.directory.find(q, {"_id": 0})) if emp_ids else []
    return docs, mems, dirs


# Mongo-only fallback (when R2 is not configured): same shapes, built from the ecards collection.
@st.cache_data(ttl=LIST_TTL, show_spinner=False)
def _mongo_tree(_db):
    tree = {}
    for d in _db.ecards.aggregate([{"$group": {"_id": {"c": "$company_name", "p": "$policy_no"}}}]):
        c, p = folder_for(d["_id"].get("c")), folder_for(d["_id"].get("p"))
        if c and c not in ("UNKNOWN_COMPANY",):
            tree.setdefault(c, set()).add(p or "UNKNOWN_POLICY")
    return {c: sorted(p) for c, p in tree.items()}


def _mongo_policy_files(db, company, policy):
    files, docs = [], []
    for d in db.ecards.find({}, {"pdf_binary": 0, "_id": 0}):
        if folder_for(d.get("company_name")) == company and folder_for(d.get("policy_no")) == policy:
            key = d.get("r2_key") or f"mongo:{d['emp_id']}|{d.get('policy_no')}|{d.get('card_type')}"
            d["r2_key"] = key
            docs.append(d)
            files.append({"key": key, "card_type": d.get("card_type") or "BASE", "stem": d["emp_id"],
                          "size": 0, "modified": d.get("upload_date")})
    return files, docs


def clear_listing_cache():
    for fn in (list_companies, list_policies, list_policy_files, _policy_people, _mongo_tree):
        fn.clear()


# ----------------------------------------------------------------------------------------------
# PDF fetch / preview
# ----------------------------------------------------------------------------------------------
def _fetch_pdf(s3, bucket, db, key):
    if key.startswith("mongo:"):
        emp, pol, ctype = key[6:].split("|")
        doc = db.ecards.find_one({"emp_id": emp, "policy_no": pol, "card_type": ctype}, {"pdf_binary": 1})
        return bytes(doc["pdf_binary"]) if doc and doc.get("pdf_binary") else None
    return s3.get_object(Bucket=bucket, Key=key)["Body"].read()


def _render_card(pdf_bytes, file_name, key):
    st.download_button(f"Download {file_name}", data=pdf_bytes, file_name=file_name, mime="application/pdf",
                       key=f"fe_dl_{key}", type="primary", icon=":material/download:")
    with fitz.open(stream=pdf_bytes, filetype="pdf") as pdoc:
        for p in pdoc:
            st.image(p.get_pixmap(dpi=110).tobytes("png"), width="stretch")


def _show_employee_cards(ctx, emp_id, cards):
    """cards: [(card_type, policy_label, key)]"""
    safe = re.sub(_ILLEGAL, "_", emp_id)
    for i, (ctype, pol, key) in enumerate(cards):
        with st.expander(f"{emp_id} · {ctype} card · policy {pol}", expanded=i == 0,
                         icon=":material/badge:"):
            try:
                pdf = _fetch_pdf(ctx["s3"], ctx["bucket"], ctx["db"], key)
            except Exception as e:  # noqa: BLE001 - show the reason, keep the page alive
                st.error(f"Could not fetch this card from cloud storage: {e}", icon=":material/cloud_off:")
                continue
            if not pdf:
                st.error("This card is on record but its file is missing.", icon=":material/cloud_off:")
                continue
            _render_card(pdf, f"{safe}_{ctype}.pdf", key)


# ----------------------------------------------------------------------------------------------
# UI
# ----------------------------------------------------------------------------------------------
def _browse(ctx):
    db, s3, bucket = ctx["db"], ctx["s3"], ctx["bucket"]
    if s3 is not None:
        companies = list_companies(s3, bucket)
    else:
        tree = _mongo_tree(db)
        companies = sorted(tree)
    if not companies:
        st.info("No e-cards are stored yet. Process a booklet in the first tab to add some.", icon=":material/info:")
        return

    c1, c2, c3 = st.columns([2, 2, 0.8])
    company = c1.selectbox("1 · Company", companies, index=None, format_func=label_for,
                           placeholder=f"Pick one of {len(companies)} companies", key="fe_company")
    policies = []
    if company:
        policies = list_policies(s3, bucket, company) if s3 is not None else tree.get(company, [])
    policy = c2.selectbox("2 · Policy number", policies, index=0 if len(policies) == 1 else None,
                          placeholder=("Pick a company first" if not company else f"{len(policies)} policies"),
                          disabled=not company, key=f"fe_policy_{company}")
    c3.write("")
    c3.write("")
    if c3.button("Refresh", icon=":material/refresh:", width="stretch",
                 help="Lists are kept for 10 minutes. Refresh to see cards uploaded just now."):
        clear_listing_cache()
        st.rerun()
    if company and not policies:
        st.warning("This company folder has no policy folders yet.")
    if not (company and policy):
        return

    if s3 is not None:
        files = list_policy_files(s3, bucket, company, policy)
        docs, mems, dirs = _policy_people(db, company, policy, tuple(sorted(f["key"] for f in files)))
    else:
        files, docs = _mongo_policy_files(db, company, policy)
        emp_ids = sorted({d["emp_id"] for d in docs})
        mems = list(db.card_members.find({"emp_id": {"$in": emp_ids}}, {"_id": 0}))
        dirs = list(db.directory.find({"emp_id": {"$in": emp_ids}}, {"_id": 0}))
    rows = build_policy_table(files, docs, mems, dirs)
    if not rows:
        st.warning("No e-cards found in this policy folder.")
        return

    types = sorted({f["card_type"] for f in files})
    named = sum(1 for r in rows if r["Name"])
    last = max((r["Last upload"] for r in rows if r["Last upload"] is not None), default=None)
    m = st.columns(4)
    m[0].metric("Employees", f"{len(rows):,}")
    m[1].metric("E-card files", f"{len(files):,}")
    m[2].metric("Card types", ", ".join(types))
    m[3].metric("Last upload", f"{last:%d %b %Y}" if isinstance(last, datetime) else "—")
    if named < len(rows):
        st.caption(f"{len(rows) - named} employee(s) have no name on record; they are listed by Employee ID.")

    f1, f2 = st.columns([3, 1.4])
    text = f1.text_input("3 · Filter this policy", placeholder="Type an Employee ID, part of a name, card number or e-mail",
                         key=f"fe_filter_{company}_{policy}")
    pick_types = f2.multiselect("Card type", types, key=f"fe_types_{company}_{policy}") if len(types) > 1 else None
    shown = filter_rows(rows, text, pick_types)

    df = pd.DataFrame([{k: r[k] for k in ("Employee ID", "Name", "E-mail", "Card types", "Family members",
                                          "Card numbers", "Last upload")} for r in shown])
    st.caption(f"Showing {len(shown):,} of {len(rows):,} employees. Tick rows to open their e-cards.")
    event = st.dataframe(df, hide_index=True, width="stretch", on_select="rerun", selection_mode="multi-row",
                         key=f"fe_table_{company}_{policy}_{len(shown)}",
                         column_config={"Last upload": st.column_config.DatetimeColumn(format="D MMM YYYY")})
    picked = [shown[i] for i in (event.selection.rows if event else [])][:20]
    if len(shown) == 1 and not picked:
        picked = shown
    for r in picked:
        _show_employee_cards(ctx, r["Employee ID"], [(t, label_for(policy), k) for t, k in sorted(r["keys"])])

    with st.expander(f"Download e-cards of this policy as one ZIP ({len(shown):,} employees shown)",
                     icon=":material/folder_zip:"):
        st.caption("Packs the employees currently shown (clear the filter for the whole policy). "
                   "Cards are fetched one at a time, so large policies are safe.")
        name = f"fe_{company}_{policy}"[:60]
        if st.button("Build ZIP", key=f"fe_zip_{company}_{policy}", icon=":material/inventory_2:"):
            _build_zip(ctx, name, f"{company}_{policy}_ECards.zip",
                       [(r["Employee ID"], t, k) for r in shown for t, k in r["keys"]])
        res = ctx["render_batch_download"](name, "Download ZIP")
        if res and res.get("missing"):
            st.warning(f"{res['missing']} card(s) could not be fetched and were left out.")


def _build_zip(ctx, name, zip_name, items):
    ctx["drop_batch_result"](name)
    ws = ctx["new_batch_workspace"]()
    zpath = ws.zip_path(zip_name)
    missing = 0
    bar = st.progress(0.0, text="Packing cards")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        for i, (emp, ctype, key) in enumerate(items, 1):
            try:
                pdf = _fetch_pdf(ctx["s3"], ctx["bucket"], ctx["db"], key)
            except Exception:  # noqa: BLE001
                pdf = None
            if pdf:
                zf.writestr(f"{ctype}/{re.sub(_ILLEGAL, '_', emp)}.pdf", pdf)
            else:
                missing += 1
            bar.progress(i / max(len(items), 1), text=f"Packing cards ({i:,}/{len(items):,})")
    bar.empty()
    ctx["store_batch_result"](name, ws, zpath, zip_name, count=len(items) - missing, missing=missing)


def _quick(ctx):
    db = ctx["db"]
    c1, c2 = st.columns([3, 1.6])
    term = c1.text_input("Employee ID, name, card number or e-mail",
                         placeholder="e.g. 771461, TIPL/EIN/2421, Asha Rao, IL1234567890 or asha@company.com",
                         key="fe_quick_term")
    companies = ctx.get("companies") or []
    scope = c2.selectbox("Company", ["All companies"] + companies, key="fe_quick_company",
                         format_func=lambda c: c if c == "All companies" else label_for(c))
    if not term.strip():
        st.caption("Exact Employee IDs and card numbers are found instantly; names match on any part "
                   "(3 letters or more). Card numbers can be typed with or without spaces and hyphens.")
        return
    hits = quick_find(db, term, None if scope == "All companies" else scope)
    if not hits:
        st.warning("Nothing found. Check the spelling, try part of the name, or browse by company and policy.")
        return
    st.caption(f"{len(hits)} match{'es' if len(hits) != 1 else ''}. Tick rows to open their e-cards.")
    df = pd.DataFrame([{k: h[k] for k in ("Employee ID", "Name", "Company", "Policy", "Card types")} for h in hits])
    event = st.dataframe(df, hide_index=True, width="stretch", on_select="rerun", selection_mode="multi-row",
                         key=f"fe_quick_table_{term.strip().upper()}_{scope}")
    picked = [hits[i] for i in (event.selection.rows if event else [])]
    if len(hits) == 1 and not picked:
        picked = hits
    for h in picked[:20]:
        cards = []
        for c in sorted(h["cards"], key=lambda c: c.get("card_type") or ""):
            key = c.get("r2_key") or f"mongo:{c['emp_id']}|{c.get('policy_no')}|{c.get('card_type')}"
            cards.append((c.get("card_type") or "BASE", c.get("policy_no") or "", key))
        _show_employee_cards(ctx, h["Employee ID"], cards)


def render_find_ecards(*, db, s3=None, bucket=None, new_batch_workspace, store_batch_result,
                       drop_batch_result, render_batch_download):
    """Tab 2 of the HR hub. ``s3`` is the R2 client, or None when R2 is not configured."""
    ctx = dict(db=db, s3=s3, bucket=bucket, new_batch_workspace=new_batch_workspace,
               store_batch_result=store_batch_result, drop_batch_result=drop_batch_result,
               render_batch_download=render_batch_download)
    st.markdown("### 🔍 Find E-Cards")
    mode = st.radio("How do you want to search?", ["🏢 By company & policy", "🔎 By employee (ID, name, card no., e-mail)"],
                    horizontal=True, key="fe_mode", label_visibility="collapsed")
    try:
        if s3 is not None:
            ctx["companies"] = list_companies(s3, bucket)
        else:
            ctx["companies"] = sorted(_mongo_tree(db))
    except Exception as e:  # noqa: BLE001
        st.error(f"Could not read the company folders from cloud storage: {e}", icon=":material/cloud_off:")
        ctx["companies"] = []
    if mode.startswith("🏢"):
        _browse(ctx)
    else:
        _quick(ctx)
