"""Settings, secrets and fixed contact details. Secrets are read lazily so modules import in tests."""

from __future__ import annotations

import os

import streamlit as st

APP_NAME = "CapitUp E-Card Platform"
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSET_DIR = os.path.join(ROOT_DIR, "assets")

ALLOWED_DOMAINS = ["capitupindia.com", "capitup.com"]
DEFAULT_GAS_URL = ("https://script.google.com/macros/s/AKfycbwexxFRlk43f3-SP6fH5VsgSeGpf-cDQXkETNlUT8OJ06A"
                   "lOGirJ39ivP44HszMMNpAFg/exec")
CORRECTION_FORM_BASE = ("https://docs.google.com/forms/d/e/1FAIpQLSfMZ0SHY4pr9NVfZwHQRhU6Jmy-vN2K8INePRdkYQarVA_EMw"
                        "/viewform?usp=pp_url")

# CapitUp contacts shown to employees (never the insurer's contacts).
SUPPORT = {
    "phone_label": "Uday",
    "phone": "+91 99638 03876",
    "emails": ["syamala.g@capitupindia.com", "info@capitupindia.com"],
    "address": "4th Floor, HUDA Techno Enclave, HITEC City, Hyderabad-500081",
}
ESCALATION = [
    ("L1", "Uday", "+91 99638 03876"),
    ("L2", "Syamala G", "+91 94945 46630"),
    ("L3", "Sravani", "+91 93811 34800"),
]

# Free-tier guard rails (MongoDB Atlas free cluster holds 512 MB).
MONGO_FREE_TIER_MB = 512
R2_FREE_TIER_GB = 10
HEAVY_JOB_LOCK_MINUTES = 30
SIGNED_LINK_SECONDS = 15 * 60
CACHE_TTL = 300


def secret_section(name: str) -> dict:
    try:
        if name in st.secrets:
            return dict(st.secrets[name])
    except Exception:  # no secrets file at all (tests, first local run)
        pass
    return {}


def mongo_settings():
    m = secret_section("mongo")
    return m.get("uri"), m.get("dbname")


def smtp_settings() -> dict:
    return secret_section("smtp")


def r2_settings() -> dict:
    return secret_section("r2")


def sso_enabled() -> bool:
    """Google / Microsoft sign-in is offered when an [auth] section is configured (st.login)."""
    return bool(secret_section("auth"))
