"""Portal launch: the dhAIrya HR / employee launch e-mails and feedback (see capitup/launch_center.py)."""

from capitup import storage, ui
from capitup.db import get_db
from capitup.launch_center import render_launch_center
from capitup.mailer import delete_asset, get_asset, log_email_dispatch, save_asset
from capitup.tabular import clean_and_align_dataframe


def render():
    ui.page_header("Portal launch", "Launch e-mails for the dhAIrya HR portal, and the feedback they bring back.")
    render_launch_center(get_db(), {
        "get_asset": get_asset, "save_asset": save_asset, "delete_asset": delete_asset,
        "log_email_dispatch": log_email_dispatch,
        "clean_and_align_dataframe": clean_and_align_dataframe,
        "get_live_tenants_and_policies": storage.live_tenants_and_policies,
    })
