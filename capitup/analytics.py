"""Numbers for the Overview dashboard and Reports. One light query per source, cached 5 minutes."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional, Tuple

import pandas as pd
import streamlit as st

from .config import CACHE_TTL
from .db import get_db


def _q(scope: Optional[Tuple[str, ...]], field="company_name") -> dict:
    return {} if scope is None else {field: {"$in": list(scope)}}


@st.cache_data(ttl=CACHE_TTL, show_spinner=False)
def cards_frame(scope: Optional[Tuple[str, ...]] = None) -> pd.DataFrame:
    rows = list(get_db().ecards.find(_q(scope), {"_id": 0, "emp_id": 1, "company_name": 1, "policy_no": 1,
                                                 "card_type": 1, "insurer": 1, "upload_date": 1, "email_sent": 1,
                                                 "storage_status": 1}))
    df = pd.DataFrame(rows, columns=["emp_id", "company_name", "policy_no", "card_type", "insurer", "upload_date",
                                     "email_sent", "storage_status"])
    df["insurer"] = df["insurer"].fillna("Not recorded")
    df["upload_date"] = pd.to_datetime(df["upload_date"], errors="coerce")
    return df


@st.cache_data(ttl=CACHE_TTL, show_spinner=False)
def directory_counts(scope: Optional[Tuple[str, ...]] = None) -> pd.DataFrame:
    rows = list(get_db().directory.aggregate([{"$match": _q(scope)},
                                              {"$group": {"_id": "$company_name", "n": {"$sum": 1}}}]))
    return pd.DataFrame([{"company_name": r["_id"], "in_directory": r["n"]} for r in rows],
                        columns=["company_name", "in_directory"])


@st.cache_data(ttl=CACHE_TTL, show_spinner=False)
def unassigned_frame(scope: Optional[Tuple[str, ...]] = None) -> pd.DataFrame:
    rows = list(get_db().unassigned_cards.find(_q(scope), {"_id": 0, "company_name": 1, "policy_no": 1,
                                                           "insurer": 1, "created_at": 1}))
    df = pd.DataFrame(rows, columns=["company_name", "policy_no", "insurer", "created_at"])
    df["created_at"] = pd.to_datetime(df["created_at"], errors="coerce")
    return df


@st.cache_data(ttl=CACHE_TTL, show_spinner=False)
def campaign_frame(scope_policies: Optional[Tuple[str, ...]] = None) -> pd.DataFrame:
    q = {} if scope_policies is None else {"policy_no": {"$in": list(scope_policies)}}
    rows = list(get_db().campaign_stats.find(q, {"_id": 0}))
    df = pd.DataFrame(rows, columns=["campaign_type", "policy_no", "month", "delivered", "failed"])
    return df.fillna({"delivered": 0, "failed": 0})


@st.cache_data(ttl=CACHE_TTL, show_spinner=False)
def renewals_frame(scope: Optional[Tuple[str, ...]] = None, days: int = 60) -> pd.DataFrame:
    """Policies whose members' cards run out within `days` (from 'valid up to' on the cards)."""
    rows = list(get_db().card_members.find({**_q(scope), "valid_up_to": {"$nin": [None, ""]}},
                                           {"_id": 0, "policy_no": 1, "company_name": 1, "valid_up_to": 1}))
    df = pd.DataFrame(rows, columns=["policy_no", "company_name", "valid_up_to"])
    if df.empty:
        return df
    df["valid_until"] = pd.to_datetime(df["valid_up_to"], errors="coerce", dayfirst=True)
    df = df.dropna(subset=["valid_until"])
    g = df.groupby(["company_name", "policy_no"], dropna=False)["valid_until"].min().reset_index()
    g["days_left"] = (g["valid_until"] - pd.Timestamp(datetime.utcnow().date())).dt.days
    return g[g["days_left"] <= days].sort_values("days_left")


def kpis(cards: pd.DataFrame, unassigned: pd.DataFrame, campaigns: pd.DataFrame) -> dict:
    now = datetime.utcnow()
    this_m, last_m = now.strftime("%Y-%m"), (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    month = cards["upload_date"].dt.strftime("%Y-%m") if not cards.empty else pd.Series(dtype=str)
    c = campaigns
    return {
        "cards": len(cards),
        "employees": cards["emp_id"].nunique() if not cards.empty else 0,
        "companies": cards["company_name"].nunique() if not cards.empty else 0,
        "cards_this_month": int((month == this_m).sum()),
        "cards_last_month": int((month == last_m).sum()),
        "unassigned": len(unassigned),
        "sent_this_month": int(c.loc[c["month"] == this_m, "delivered"].sum()) if not c.empty else 0,
        "sent_last_month": int(c.loc[c["month"] == last_m, "delivered"].sum()) if not c.empty else 0,
        "failed_this_month": int(c.loc[c["month"] == this_m, "failed"].sum()) if not c.empty else 0,
        "pending_storage": int((cards["storage_status"] == "PENDING").sum()) if not cards.empty else 0,
        "email_queue": int((cards["email_sent"] != True).sum()) if not cards.empty else 0,  # noqa: E712
    }


def weekly_series(cards: pd.DataFrame, weeks: int = 26) -> pd.DataFrame:
    if cards.empty:
        return pd.DataFrame(columns=["week", "cards"])
    s = cards.dropna(subset=["upload_date"]).set_index("upload_date").resample("W-MON")["emp_id"].count()
    s = s[s.index >= pd.Timestamp(datetime.utcnow() - timedelta(weeks=weeks))]
    return s.rename("cards").rename_axis("week").reset_index()


def monthly_series(cards: pd.DataFrame, months: int = 6) -> list:
    """Card counts for the last N months (oldest first), for metric sparklines."""
    if cards.empty:
        return [0] * months
    m = cards.dropna(subset=["upload_date"])["upload_date"].dt.to_period("M").value_counts()
    now = pd.Timestamp(datetime.utcnow()).to_period("M")
    return [int(m.get(now - i, 0)) for i in range(months - 1, -1, -1)]


def coverage_by_company(cards: pd.DataFrame, directory: pd.DataFrame) -> pd.DataFrame:
    if cards.empty:
        return pd.DataFrame(columns=["company_name", "with_card", "in_directory"])
    with_card = cards.groupby("company_name")["emp_id"].nunique().rename("with_card").reset_index()
    out = with_card.merge(directory, on="company_name", how="left").fillna({"in_directory": 0})
    out["in_directory"] = out[["in_directory", "with_card"]].max(axis=1)
    return out.sort_values("with_card", ascending=False).head(15)


def review_age(unassigned: pd.DataFrame) -> pd.DataFrame:
    if unassigned.empty:
        return pd.DataFrame(columns=["age", "cards"])
    days = (pd.Timestamp(datetime.utcnow()) - unassigned["created_at"]).dt.days.fillna(0)
    bins = pd.cut(days, [-1, 2, 7, 30, 10_000], labels=["0-2 days", "3-7 days", "8-30 days", "Over 30 days"])
    return bins.value_counts().reindex(["0-2 days", "3-7 days", "8-30 days", "Over 30 days"], fill_value=0) \
        .rename_axis("age").reset_index(name="cards")
