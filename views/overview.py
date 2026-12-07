"""Overview dashboard: what is stored, what is waiting and how e-mails are going."""

import streamlit as st

from capitup import analytics, auth, ui


def _delta(now, before):
    if not before:
        return None
    return f"{(now - before) / before:+.0%} vs last month"


def render():
    scope = auth.company_scope()
    key = tuple(scope) if scope is not None else None
    ui.page_header("Overview", "Cards, coverage and e-mail delivery" + (f" for {', '.join(scope)}" if scope else
                                                                         " across all clients"))
    with st.spinner("Loading numbers…"):
        cards = analytics.cards_frame(key)
        unassigned = analytics.unassigned_frame(key)
        pols = tuple(sorted(cards["policy_no"].dropna().unique())) if scope is not None else None
        campaigns = analytics.campaign_frame(pols)
        k = analytics.kpis(cards, unassigned, campaigns)

    if not k["cards"] and not k["unassigned"]:
        ui.empty_state("No cards yet", "Ingest your first insurer booklet and this page fills in.")
        return

    m = st.columns(5)
    m[0].metric("Cards stored", f"{k['cards']:,}", delta=_delta(k["cards_this_month"], k["cards_last_month"]),
                chart_data=analytics.monthly_series(cards), chart_type="bar",
                help="New cards this month against last month; the bars show the last 6 months.")
    m[1].metric("Employees covered", f"{k['employees']:,}", help=f"Across {k['companies']} companies")
    m[2].metric("Waiting for review", f"{k['unassigned']:,}", delta=None,
                help="Cards that print no Employee ID. Assign them in the Review queue.")
    m[3].metric("E-mails sent this month", f"{k['sent_this_month']:,}",
                delta=_delta(k["sent_this_month"], k["sent_last_month"]))
    m[4].metric("Failed e-mails this month", f"{k['failed_this_month']:,}", delta_color="inverse",
                help="Re-queue them on the Welcome kit page.")
    if k["pending_storage"]:
        st.warning(f"{k['pending_storage']} card(s) are waiting to upload to cloud storage. They are safe and retried "
                   "automatically; System health can retry now.", icon=":material/cloud_upload:")

    c1, c2 = st.columns([1.25, 1])
    with c1, st.container(border=True):
        st.markdown("**Cards ingested per week** · last 6 months")
        ui.area_over_time(analytics.weekly_series(cards), "week", "cards", "Week", "Cards")
    with c2, st.container(border=True):
        st.markdown("**Cards by insurer**")
        by_ins = cards.groupby("insurer").size().reset_index(name="cards").sort_values("cards", ascending=False).head(10)
        ui.hbar(by_ins, "insurer", "cards", "Insurer", "Cards", height=240)

    c3, c4 = st.columns([1.25, 1])
    with c3, st.container(border=True):
        st.markdown("**Coverage by company** · employees with a card against the directory")
        ui.coverage_bars(analytics.coverage_by_company(cards, analytics.directory_counts(key)))
    with c4, st.container(border=True):
        st.markdown("**Welcome-kit e-mails** · last 6 months")
        ui.delivery_bars(campaigns[campaigns["campaign_type"] == "WELCOME_KIT"] if not campaigns.empty else campaigns)

    c5, c6 = st.columns([1, 1.25])
    with c5, st.container(border=True):
        st.markdown("**Review queue by days waiting**")
        ui.column_bars(analytics.review_age(unassigned), "age", "cards", "Cards")
    with c6, st.container(border=True):
        st.markdown("**Renewals due** · cards that run out within 60 days")
        ren = analytics.renewals_frame(key)
        if ren.empty:
            ui.empty_state("No renewals due", "Policies whose cards expire within 60 days appear here.")
        else:
            ren = ren.assign(Status=ren["days_left"].map(lambda d: "Expired" if d < 0 else ("Due in 30 days" if d <= 30
                                                                                            else "Due in 60 days")))
            st.dataframe(ren.rename(columns={"company_name": "Company", "policy_no": "Policy",
                                             "valid_until": "Cards valid until", "days_left": "Days left"})
                         [["Company", "Policy", "Cards valid until", "Days left", "Status"]],
                         hide_index=True, width="stretch",
                         column_config={"Cards valid until": st.column_config.DateColumn(format="DD MMM YYYY")})
    st.caption("Numbers refresh every 5 minutes.")
