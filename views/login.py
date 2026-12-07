"""Sign-in: staff (password or Google/Microsoft), staff registration, and employee access by e-mail code."""

import time

import streamlit as st

from capitup import audit, auth, mailer
from capitup.config import ALLOWED_DOMAINS, sso_enabled
from capitup.db import get_db


def _sso_block():
    if not sso_enabled():
        return
    user = getattr(st, "user", None)
    if user is not None and getattr(user, "is_logged_in", False):
        account = auth.find_user(user.get("email", ""))
        if account and account.get("active", True):
            auth.start_session(account)
            audit.log("SIGN_IN", account["username"], method="SSO")
            st.rerun()
        st.warning(f"{user.get('email', 'This account')} has no access yet. Ask a CapitUp owner to add you.")
        if st.button("Use another account"):
            st.logout()
        return
    if st.button("Sign in with your company account", icon=":material/login:", width="stretch"):
        st.login()
    st.caption("or with your username and password")


def _staff_login():
    pending = st.session_state.get("mfa_pending")
    if pending:
        st.info(f"We e-mailed a 6-digit code to {pending['email_masked']}.")
        with st.form("mfa_form"):
            code = st.text_input("Code", max_chars=6)
            c1, c2 = st.columns(2)
            ok = c1.form_submit_button("Verify", type="primary", width="stretch")
            back = c2.form_submit_button("Back", width="stretch")
        if back:
            st.session_state.pop("mfa_pending", None)
            st.rerun()
        if ok:
            data = auth.check_otp("mfa_otp", code)
            if data:
                user = auth.find_user(data["username"])
                st.session_state.pop("mfa_pending", None)
                auth.start_session(user)
                audit.log("SIGN_IN", user["username"], method="PASSWORD+CODE")
                st.rerun()
            st.error("That code is wrong or has expired.")
        return

    _sso_block()
    with st.form("login_form"):
        user_input = st.text_input("Username or e-mail")
        pass_input = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Sign in", width="stretch", type="primary")
    if not submitted:
        return
    user = auth.find_user(user_input)
    if not auth.check_password(user, pass_input):
        audit.log("SIGN_IN_FAILED", user_input.strip())
        st.error("Wrong username or password.")
        return
    if auth.get_setting("require_email_code", False) and user.get("email"):
        if not auth.otp_allowed("staff:" + user["username"]):
            st.error("Too many codes requested. Try again in an hour.")
            return
        code = auth.new_otp()
        ok, _ = mailer.send_html(user["email"], "Your CapitUp sign-in code", mailer.code_email_html("CAPITUP SIGN-IN", code))
        if not ok:
            st.error("Could not send the sign-in code. Contact your administrator.")
            return
        auth.remember_otp("mfa_otp", code, username=user["username"])
        from capitup.ui import mask_email
        st.session_state.mfa_pending = {"email_masked": mask_email(user["email"])}
        st.rerun()
    auth.start_session(user)
    audit.log("SIGN_IN", user["username"], method="PASSWORD")
    st.rerun()


def _register():
    step = st.session_state.get("reg_step", 1)
    if step == 1:
        with st.form("reg_step1"):
            reg_email = st.text_input("Work e-mail", placeholder="name@capitupindia.com")
            reg_user = st.text_input("Username")
            reg_pass = st.text_input("Password (at least 8 characters)", type="password")
            reg_confirm = st.text_input("Confirm password", type="password")
            send = st.form_submit_button("Send verification code", width="stretch", type="primary")
        if send:
            email, username = reg_email.strip().lower(), reg_user.strip()
            if not email or not username or not reg_pass:
                st.warning("Fill in every field.")
            elif not auth.is_corporate_email(email):
                st.error(f"Only {', '.join(ALLOWED_DOMAINS)} addresses can register. Client HR accounts are created by CapitUp.")
            elif len(reg_pass) < 8 or reg_pass != reg_confirm:
                st.error("The password must be at least 8 characters and both entries must match.")
            elif auth.find_user(username) or auth.find_user(email):
                st.error("An account with this username or e-mail already exists.")
            elif not auth.otp_allowed("reg:" + email):
                st.error("Too many codes requested. Try again in an hour.")
            else:
                code = auth.new_otp()
                ok, _ = mailer.send_html(email, "CapitUp portal: registration code",
                                         mailer.code_email_html("CAPITUP PORTAL VERIFICATION", code))
                if ok:
                    auth.remember_otp("reg_otp", code, username=username, email=email, password=reg_pass)
                    st.session_state.reg_step = 2
                    st.rerun()
                st.error("Could not send the code. Check the address and try again.")
    else:
        with st.form("reg_step2"):
            code = st.text_input("6-digit code from your e-mail", max_chars=6)
            c1, c2 = st.columns(2)
            ok = c1.form_submit_button("Verify and create account", width="stretch", type="primary")
            cancel = c2.form_submit_button("Cancel", width="stretch")
        if cancel:
            st.session_state.reg_step = 1
            st.rerun()
        if ok:
            data = auth.check_otp("reg_otp", code)
            if not data:
                st.error("That code is wrong or has expired.")
            elif auth.create_user(data["username"], data["email"], data["password"], auth.OPS):
                audit.log("USER_REGISTERED", data["username"], role=auth.OPS)
                st.session_state.reg_step = 1
                st.success("Account created. You can sign in now.")
                time.sleep(1.2)
                st.rerun()
            else:
                st.error("An account with this username or e-mail already exists.")


def _employee_access():
    if st.session_state.get("emp_otp"):
        with st.form("emp_code"):
            code = st.text_input("6-digit code from your e-mail", max_chars=6)
            c1, c2 = st.columns(2)
            ok = c1.form_submit_button("Open my e-cards", type="primary", width="stretch")
            back = c2.form_submit_button("Back", width="stretch")
        if back:
            st.session_state.pop("emp_otp", None)
            st.rerun()
        if ok:
            data = auth.check_otp("emp_otp", code)
            if data:
                emp = get_db().directory.find_one({"emp_id": data["emp_id"], "policy_no": data["policy_no"]})
                auth.start_employee_session(emp)
                audit.log("EMPLOYEE_SIGN_IN", data["emp_id"])
                st.rerun()
            st.error("That code is wrong or has expired.")
        return
    with st.form("emp_lookup"):
        ident = st.text_input("Employee ID or work e-mail")
        go = st.form_submit_button("E-mail me a code", type="primary", width="stretch")
    if go and ident.strip():
        clean = ident.strip()
        emp = get_db().directory.find_one({"$or": [{"emp_id": clean.upper()}, {"email": clean.lower()}]})
        # Same message whether or not the employee exists, so IDs cannot be guessed from replies.
        msg = "If we have an e-mail address for you, a code is on its way. It is valid for 5 minutes."
        if emp and emp.get("email") and "@" in emp["email"] and auth.otp_allowed("emp:" + emp["emp_id"]):
            code = auth.new_otp()
            sent, _ = mailer.send_html(emp["email"], "Your CapitUp e-card access code",
                                       mailer.code_email_html("CAPITUP E-CARD ACCESS", code))
            if sent:
                auth.remember_otp("emp_otp", code, emp_id=emp["emp_id"], policy_no=emp["policy_no"])
        st.session_state["emp_msg"] = msg
        st.rerun()
    if st.session_state.get("emp_msg"):
        st.info(st.session_state.pop("emp_msg"))


def render():
    _, mid, _ = st.columns([1, 1.6, 1])
    with mid:
        st.html("""<div style="text-align:center;margin:28px 0 8px 0">
<div style="font-size:1.7rem;font-weight:700;color:#0B1E30">CapitUp E-Card Platform</div>
<div style="color:#6B7280">Group health e-cards, from insurer booklet to employee inbox</div></div>""")
        tabs = ["Staff sign-in", "Register (CapitUp staff)"]
        employee_open = auth.get_setting("employee_portal_enabled", False)
        if employee_open:
            tabs.append("Employee access")
        t = st.tabs(tabs)
        with t[0]:
            _staff_login()
        with t[1]:
            _register()
        if employee_open:
            with t[2]:
                _employee_access()
