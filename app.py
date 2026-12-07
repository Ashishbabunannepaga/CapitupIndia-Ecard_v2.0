"""CapitUp E-Card Platform: page setup, sign-in and navigation only.

Screens live in views/, business logic in capitup/. See docs/README.md for the layout.
"""

import glob
import os
import sys
import warnings

import streamlit as st

os.environ["GLOG_minloglevel"] = "3"
os.environ["KMP_WARNINGS"] = "0"
warnings.filterwarnings("ignore")

st.set_page_config(page_title="CapitUp E-Card Platform", page_icon=":material/badge:", layout="wide")


# After a redeploy Streamlit re-runs app.py but can keep older copies of our modules in memory, so new
# code would call old objects. Drop them whenever any of our files changed since they were loaded.
def _fresh_imports():
    import builtins
    here = os.path.dirname(os.path.abspath(__file__))
    files = glob.glob(os.path.join(here, "capitup", "**", "*.py"), recursive=True) + \
        glob.glob(os.path.join(here, "views", "*.py"))
    stamp = max((os.path.getmtime(f) for f in files), default=0)
    if getattr(builtins, "_capitup_code_stamp", stamp) != stamp:
        for name in [m for m in sys.modules if m in ("capitup", "views") or m.startswith(("capitup.", "views."))]:
            del sys.modules[name]
    builtins._capitup_code_stamp = stamp


_fresh_imports()

import pillow_heif  # noqa: E402

from capitup import __version__, auth, ui  # noqa: E402
from capitup.config import mongo_settings  # noqa: E402
from capitup.db import get_db, init_db  # noqa: E402

pillow_heif.register_heif_opener()
ui.apply_theme()

if not all(mongo_settings()):
    st.error("The database is not configured. Add a [mongo] section with uri and dbname to the app's secrets.")
    st.stop()
try:
    init_db()
except Exception as e:  # e.g. Atlas paused or network blocked
    st.error(f"Could not reach the database: {e}")
    st.stop()

# --- SIGN-IN -----------------------------------------------------------------------------------------
if not st.session_state.get("logged_in"):
    from views import login
    login.render()
    st.stop()

role = auth.role()

# --- NAVIGATION (each role sees only its pages) --------------------------------------------------------
from views import (admin, audit_log, directory, employee, family, file_ingest, health, ingest,  # noqa: E402
                   launch, overview, reports, retrieve, review_queue, welcome_kit)

PAGES = {
    "overview": st.Page(overview.render, title="Overview", icon=":material/space_dashboard:", url_path="overview"),
    "ingest": st.Page(ingest.render, title="Ingest e-cards", icon=":material/upload_file:", url_path="ingest"),
    "review": st.Page(review_queue.render, title="Review queue", icon=":material/fact_check:", url_path="review"),
    "file_ingest": st.Page(file_ingest.render, title="Ingest by file name", icon=":material/drive_folder_upload:",
                           url_path="ingest-by-file-name"),
    "family": st.Page(family.render, title="Merge families", icon=":material/family_restroom:", url_path="merge-families"),
    "retrieve": st.Page(retrieve.render, title="Find & download", icon=":material/search:", url_path="find"),
    "directory": st.Page(directory.render, title="Directory", icon=":material/groups:", url_path="directory"),
    "employee": st.Page(employee.render, title="Employee view", icon=":material/badge:", url_path="employee"),
    "welcome": st.Page(welcome_kit.render, title="Welcome kit e-mails", icon=":material/mail:", url_path="welcome-kit"),
    "launch": st.Page(launch.render, title="Portal launch", icon=":material/rocket_launch:", url_path="launch"),
    "reports": st.Page(reports.render, title="Reports", icon=":material/monitoring:", url_path="reports"),
    "audit": st.Page(audit_log.render, title="Audit trail", icon=":material/policy:", url_path="audit"),
    "admin": st.Page(admin.render, title="Users & settings", icon=":material/admin_panel_settings:", url_path="admin"),
    "health": st.Page(health.render, title="System health", icon=":material/monitor_heart:", url_path="health"),
}
SECTIONS = {
    "Work": ["overview", "ingest", "review", "file_ingest", "family", "retrieve"],
    "People": ["directory", "employee"],
    "Communicate": ["welcome", "launch"],
    "Insights": ["reports", "audit"],
    "Admin": ["admin", "health"],
}
nav = {sec: [PAGES[k] for k in keys if auth.can_see(k)] for sec, keys in SECTIONS.items()}
nav = {sec: pages for sec, pages in nav.items() if pages}
current = st.navigation(nav, position="sidebar" if role != auth.EMPLOYEE else "hidden", expanded=True)

# --- SIDEBAR -----------------------------------------------------------------------------------------
with st.sidebar:
    st.markdown(f"**{st.session_state.get('username', '')}**  \n{auth.ROLE_LABELS.get(role, role)}")
    scope = auth.company_scope()
    if scope:
        st.caption("Company: " + ", ".join(scope))
    with st.popover("What's new", icon=":material/new_releases:", width="stretch"):
        from capitup.whatsnew import WHATS_NEW
        st.markdown(WHATS_NEW)
    if role in auth.STAFF_ROLES:
        from capitup.launch_center import render_feedback_widget
        render_feedback_widget(get_db(), st.session_state.get("username", ""), "HR_ADMIN", key="fb_sidebar")
    if st.button("Sign out", icon=":material/logout:", width="stretch"):
        from capitup import audit
        audit.log("SIGN_OUT")
        auth.end_session()
        if getattr(st, "user", None) is not None and getattr(st.user, "is_logged_in", False):
            st.logout()
        st.rerun()

current.run()
ui.footer(__version__)
