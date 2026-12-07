"""Users & settings: approvals, user accounts and roles, sign-in rules, policy benefits and client branding."""

import streamlit as st
from bson import ObjectId

from capitup import approvals, audit, auth, storage, ui
from capitup.db import get_db
from capitup.mailer import get_asset, save_asset

BENEFIT_FIELDS = [
    ("sum_insured", "Sum insured", "e.g. ₹5,00,000 family floater"),
    ("room_rent", "Room rent limit", "e.g. 1% of sum insured per day"),
    ("icu", "ICU limit", "e.g. 2% of sum insured per day"),
    ("maternity", "Maternity", "e.g. ₹50,000 normal / ₹75,000 C-section"),
    ("ped", "Pre-existing diseases", "e.g. covered from day 1"),
    ("co_pay", "Co-payment", "e.g. none"),
    ("pre_post", "Pre and post hospitalisation", "e.g. 30 days before, 60 days after"),
    ("cashless", "Cashless process", "e.g. show the e-card at the TPA desk; planned admissions 48 hours ahead"),
    ("claims_email", "Where to send reimbursement claims", "e.g. claims@capitupindia.com"),
    ("notes", "Anything else employees should know", ""),
]


def _approvals():
    me = st.session_state.get("username", "")
    if not auth.can("approve"):
        st.info("Your role cannot approve requests.")
    else:
        rows = approvals.pending(exclude_requester=me)
        if not rows:
            ui.empty_state("Nothing to approve", "Deletion and large e-mail requests from colleagues appear here.")
        for r in rows:
            with st.container(border=True):
                c1, c2, c3 = st.columns([3, 1, 1])
                c1.markdown(f"**{r['action'].replace('_', ' ').title()}** · {r['target']}")
                c1.caption(f"Requested by {r['requested_by']} on {r['requested_at']:%d %b %Y %H:%M} UTC · Reason: {r.get('reason') or '-'}")
                if c2.button("Approve", key=f"ap_{r['_id']}", type="primary", width="stretch", icon=":material/check:"):
                    st.toast(approvals.decide(str(r["_id"]), me, True), icon=":material/task_alt:")
                    st.rerun()
                if c3.button("Reject", key=f"rj_{r['_id']}", width="stretch", icon=":material/close:"):
                    st.toast(approvals.decide(str(r["_id"]), me, False))
                    st.rerun()
    mine = approvals.mine(me)
    if mine:
        st.markdown("**Your requests**")
        st.dataframe([{"Action": m["action"], "Target": m["target"], "Status": m["status"],
                       "Decided by": m.get("decided_by", ""), "Result": m.get("result", "")} for m in mine],
                     hide_index=True, width="stretch")


def _users():
    if not auth.can("manage_users"):
        st.info("Only Owners can manage users.")
        return
    db = get_db()
    companies = sorted(storage.live_tenants_and_policies())
    users = list(db.users.find({}, {"password_hash": 0}).sort("username", 1))
    if not users:
        ui.empty_state("No users yet")
        return
    st.dataframe([{"Username": u["username"], "E-mail": u.get("email", ""),
                   "Role": auth.ROLE_LABELS.get(auth.normalise_role(u.get("role")), u.get("role")),
                   "Companies": ", ".join(u.get("companies", [])) or "All", "Active": u.get("active", True),
                   "Last sign-in": u.get("last_login")} for u in users], hide_index=True, width="stretch",
                 column_config={"Last sign-in": st.column_config.DatetimeColumn(format="DD MMM YYYY")})

    c1, c2 = st.columns(2)
    with c1, st.container(border=True):
        st.markdown("**Change a user's role or access**")
        name = st.selectbox("User", [u["username"] for u in users], key="ad_u")
        u = next(x for x in users if x["username"] == name)
        role = st.selectbox("Role", auth.STAFF_ROLES, format_func=auth.ROLE_LABELS.get,
                            index=auth.STAFF_ROLES.index(auth.normalise_role(u.get("role"))), key=f"ad_r_{name}")
        comps = st.multiselect("Companies (client roles only)", companies,
                               default=[c for c in u.get("companies", []) if c in companies], key=f"ad_c_{name}",
                               disabled=role not in auth.CLIENT_ROLES)
        active = st.toggle("Active", value=u.get("active", True), key=f"ad_a_{name}")
        if st.button("Save", type="primary", key="ad_save", icon=":material/save:"):
            if name == st.session_state.get("username") and role != auth.OWNER:
                st.error("You cannot remove your own Owner role.")
            elif role in auth.CLIENT_ROLES and not comps:
                st.error("Pick at least one company for a client role.")
            else:
                db.users.update_one({"_id": u["_id"]}, {"$set": {"role": role, "active": active,
                                                                 "companies": comps if role in auth.CLIENT_ROLES else []}})
                audit.log("USER_UPDATED", name, role=role, active=active, companies=",".join(comps))
                st.toast("Saved", icon=":material/task_alt:")
                st.rerun()
    with c2, st.container(border=True):
        st.markdown("**Add a client HR user**")
        with st.form("ad_new"):
            nu = st.text_input("Username")
            ne = st.text_input("E-mail")
            npw = st.text_input("Temporary password (min 8)", type="password")
            nr = st.selectbox("Role", auth.STAFF_ROLES, index=2, format_func=auth.ROLE_LABELS.get)
            nc = st.multiselect("Companies", companies)
            go = st.form_submit_button("Create user", type="primary")
        if go:
            if not nu.strip() or "@" not in ne or len(npw) < 8:
                st.error("Fill in a username, a valid e-mail and a password of at least 8 characters.")
            elif nr in auth.CLIENT_ROLES and not nc:
                st.error("Pick at least one company for a client role.")
            elif auth.create_user(nu, ne, npw, nr, nc if nr in auth.CLIENT_ROLES else [], st.session_state.get("username")):
                audit.log("USER_CREATED", nu.strip(), role=nr, companies=",".join(nc))
                st.success(f"{nu.strip()} can now sign in. Share the temporary password with them privately.")
            else:
                st.error("A user with this username or e-mail already exists.")


def _settings():
    if not auth.can("edit_settings"):
        st.info("Your role cannot change settings.")
        return
    with st.container(border=True):
        st.markdown("**Sign-in**")
        code = st.toggle("Ask staff for an e-mailed code after their password",
                         value=bool(auth.get_setting("require_email_code", False)), key="set_mfa")
        emp = st.toggle("Let employees open their own e-cards (e-mailed code to their directory address)",
                        value=bool(auth.get_setting("employee_portal_enabled", False)), key="set_emp")
        gas = st.text_input("Correction form script URL", value=auth.get_setting("gas_url", "") or "", key="set_gas",
                            help="Google Apps Script that opens and closes the correction form.")
        if st.button("Save sign-in settings", type="primary", icon=":material/save:"):
            auth.set_setting("require_email_code", code)
            auth.set_setting("employee_portal_enabled", emp)
            if gas.strip():
                auth.set_setting("gas_url", gas.strip())
            audit.log("SETTINGS_CHANGED", "sign-in", email_code=code, employee_portal=emp)
            st.toast("Saved", icon=":material/task_alt:")
        from capitup.config import sso_enabled
        st.caption("Company sign-in (Google or Microsoft) is " + ("on." if sso_enabled() else
                   "off. Add an [auth] section to the app's secrets to turn it on; see docs/README.md."))

    tenants = storage.live_tenants_and_policies()
    with st.container(border=True):
        st.markdown("**Policy benefits** (used by the employee view and its assistant)")
        pols = sorted({p for ps in tenants.values() for p in ps})
        if not pols:
            st.caption("Policies appear here after the first batch.")
        else:
            pol = st.selectbox("Policy", pols, key="ben_pol")
            cur = auth.get_setting(f"benefits_{pol}", {}) or {}
            with st.form(f"ben_{pol}"):
                vals = {k: st.text_input(label, value=cur.get(k, ""), placeholder=ph) for k, label, ph in BENEFIT_FIELDS}
                if st.form_submit_button("Save benefits", type="primary"):
                    auth.set_setting(f"benefits_{pol}", vals)
                    audit.log("BENEFITS_SAVED", pol)
                    st.toast("Saved", icon=":material/task_alt:")

    with st.container(border=True):
        st.markdown("**Client branding** (logo shown to that client's employees and HR)")
        if not tenants:
            st.caption("Companies appear here after the first batch.")
        else:
            comp = st.selectbox("Company", sorted(tenants), key="br_comp")
            key = f"logo_{comp}"
            c1, c2 = st.columns([1, 2])
            logo = get_asset(key)
            if logo:
                c1.image(logo, width=140)
            up = c2.file_uploader("Logo (PNG or JPG, under 300 KB)", type=["png", "jpg", "jpeg"], key=f"br_up_{comp}")
            if up:
                if up.size > 300 * 1024:
                    st.error("Please use a logo under 300 KB.")
                else:
                    save_asset(key, up.getvalue())
                    audit.log("BRANDING_SAVED", comp)
                    st.rerun()


def render():
    ui.page_header("Users & settings", "Approvals, people and their access, and platform settings.")
    t1, t2, t3 = st.tabs(["Approvals", "Users & roles", "Settings"])
    with t1:
        _approvals()
    with t2:
        _users()
    with t3:
        _settings()
