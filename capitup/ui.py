"""Look and feel: theme CSS (with motion), reusable page pieces and Altair charts.

Everything here is CSS and Streamlit built-ins, so it costs no server memory. All motion sits
inside prefers-reduced-motion: no-preference, so users who turn animation off get none.
"""

from __future__ import annotations

import html
from typing import Iterable, Optional, Sequence

import altair as alt
import pandas as pd
import streamlit as st

NAVY = "#0B1E30"
GOLD = "#C29B38"
# Chart colours (validated: lightness band, chroma, colour-blind separation, 3:1 contrast on white)
SERIES = ["#3A6EA5", "#B8862B"]
TRACK = "#E6E2D8"          # "remaining" / background bars
CRITICAL = "#DC3C3D"       # status: failed (always with a label)
GOOD = "#0AAC23"
INK = "#1F2933"
MUTED = "#6B7280"

_CSS = f"""
<style>
:root {{ --cu-navy:{NAVY}; --cu-gold:{GOLD}; --cu-ink:{INK}; --cu-muted:{MUTED}; --cu-radius:10px; }}
[data-testid="stSidebar"] {{ background:{NAVY}; }}
[data-testid="stSidebar"] * {{ color:#E8ECF1; }}
[data-testid="stSidebar"] [data-testid="stSidebarNavLink"][aria-current="page"],
[data-testid="stSidebar"] a[aria-current="page"] {{ background:rgba(194,155,56,.18); border-left:3px solid {GOLD}; }}
[data-testid="stSidebar"] button[kind="secondary"] {{ background:transparent; border:1px solid rgba(255,255,255,.25); }}
[data-testid="stSidebar"] [data-testid="stSidebarNavSeparator"] {{ border-color:rgba(255,255,255,.15); }}
.block-container {{ padding-top:3.6rem; max-width:1280px; }}
h1, h2, h3 {{ color:{NAVY}; letter-spacing:-.01em; }}
.cu-topbar {{ display:flex; align-items:center; justify-content:space-between; gap:16px;
  border-bottom:1px solid #E6E2D8; padding:0 0 12px 0; margin-bottom:18px; }}
.cu-topbar .cu-title {{ font-size:1.55rem; font-weight:700; color:{NAVY}; line-height:1.2; }}
.cu-topbar .cu-sub {{ color:{MUTED}; font-size:.92rem; margin-top:2px; }}
.cu-pill {{ display:inline-block; padding:3px 10px; border-radius:999px; font-size:.78rem; font-weight:600;
  background:#F4EEDD; color:#6B4E12; border:1px solid #E9DDBA; margin:2px 4px 2px 0; }}
.cu-pill.blue {{ background:#E8F0F8; color:#24476D; border-color:#CFDDEC; }}
.cu-pill.red {{ background:#FBEBEB; color:#8E1F1F; border-color:#F2CACA; }}
.cu-pill.green {{ background:#E5F4E4; color:#1D5E25; border-color:#C7E6C5; }}
.cu-card {{ background:#fff; border:1px solid #ECE8DF; border-radius:var(--cu-radius); padding:16px 18px;
  box-shadow:0 1px 2px rgba(11,30,48,.04); }}
.cu-empty {{ text-align:center; padding:36px 16px; color:{MUTED}; border:1px dashed #DCD6C8; border-radius:var(--cu-radius);
  background:#FCFBF8; }}
.cu-empty .cu-empty-title {{ color:{NAVY}; font-weight:600; font-size:1.02rem; margin-bottom:4px; }}
.cu-steps {{ display:flex; gap:6px; margin:4px 0 18px 0; }}
.cu-step {{ flex:1; position:relative; padding:8px 10px 10px 10px; font-size:.82rem; color:{MUTED}; }}
.cu-step .bar {{ height:4px; border-radius:4px; background:#E6E2D8; overflow:hidden; margin-bottom:6px; }}
.cu-step .bar i {{ display:block; height:100%; width:0; background:{GOLD}; }}
.cu-step.done .bar i, .cu-step.active .bar i {{ width:100%; }}
.cu-step.active {{ color:{NAVY}; font-weight:600; }}
.cu-step.done {{ color:{INK}; }}
[data-testid="stMetric"] {{ background:#fff; border:1px solid #ECE8DF; border-radius:var(--cu-radius); padding:12px 14px; }}
[data-testid="stMetricLabel"] p {{ color:{MUTED}; font-weight:600; font-size:.8rem; text-transform:uppercase; letter-spacing:.04em; }}
.stButton > button, .stDownloadButton > button, .stLinkButton > a {{ border-radius:8px; font-weight:600; }}
.cu-foot {{ color:{MUTED}; font-size:.78rem; margin-top:28px; border-top:1px solid #ECE8DF; padding-top:10px; }}

@media (prefers-reduced-motion: no-preference) {{
  @keyframes cuRise {{ from {{ opacity:0; transform:translateY(8px); }} to {{ opacity:1; transform:none; }} }}
  @keyframes cuFill {{ from {{ width:0; }} to {{ width:100%; }} }}
  @keyframes cuShake {{ 0%,100% {{ transform:none; }} 25% {{ transform:translateX(-4px); }} 75% {{ transform:translateX(4px); }} }}
  @keyframes cuShimmer {{ from {{ background-position:-400px 0; }} to {{ background-position:400px 0; }} }}
  [data-testid="stMetric"] {{ animation:cuRise 220ms ease-out both; }}
  [data-testid="stHorizontalBlock"] > div:nth-child(2) [data-testid="stMetric"] {{ animation-delay:60ms; }}
  [data-testid="stHorizontalBlock"] > div:nth-child(3) [data-testid="stMetric"] {{ animation-delay:120ms; }}
  [data-testid="stHorizontalBlock"] > div:nth-child(4) [data-testid="stMetric"] {{ animation-delay:180ms; }}
  [data-testid="stHorizontalBlock"] > div:nth-child(5) [data-testid="stMetric"] {{ animation-delay:240ms; }}
  .cu-pill {{ animation:cuRise 180ms ease-out both; animation-delay:200ms; }}
  .cu-card, [data-testid="stMetric"], .stButton > button, .stDownloadButton > button {{
    transition:transform 150ms ease-out, box-shadow 150ms ease-out; }}
  .cu-card:hover, [data-testid="stMetric"]:hover {{ transform:translateY(-2px); box-shadow:0 6px 16px rgba(11,30,48,.08); }}
  .stButton > button:hover, .stDownloadButton > button:hover {{ transform:translateY(-1px); }}
  .cu-step.active .bar i {{ animation:cuFill 300ms ease-in-out both; }}
  .cu-shake {{ animation:cuShake 250ms ease-in-out 1; }}
  .cu-skeleton {{ height:14px; border-radius:6px; margin:8px 0;
    background:linear-gradient(90deg,#EFEBE3 0,#F8F6F1 40px,#EFEBE3 80px); background-size:800px 14px;
    animation:cuShimmer 1.2s linear infinite; }}
}}
</style>
"""


def apply_theme() -> None:
    st.html(_CSS)


def page_header(title: str, subtitle: str = "", right_html: str = "") -> None:
    st.html(f"""<div class="cu-topbar"><div><div class="cu-title">{html.escape(title)}</div>
<div class="cu-sub">{html.escape(subtitle)}</div></div><div>{right_html}</div></div>""")


def pills(items: Iterable[str], tone: str = "") -> str:
    return "".join(f'<span class="cu-pill {tone}">{html.escape(str(i))}</span>' for i in items)


def show_pills(items: Iterable[str], tone: str = "") -> None:
    items = list(items)
    if items:
        st.html(f"<div>{pills(items, tone)}</div>")


def stepper(steps: Sequence[str], current: int) -> None:
    """A step header. current = index of the active step (len(steps) = all done)."""
    parts = []
    for i, s in enumerate(steps):
        cls = "done" if i < current else ("active" if i == current else "")
        parts.append(f'<div class="cu-step {cls}"><div class="bar"><i></i></div>{i + 1}. {html.escape(s)}</div>')
    st.html(f'<div class="cu-steps">{"".join(parts)}</div>')


def empty_state(title: str, hint: str = "") -> None:
    st.html(f'<div class="cu-empty"><div class="cu-empty-title">{html.escape(title)}</div>'
            f'<div>{html.escape(hint)}</div></div>')


def skeleton(lines: int = 3) -> None:
    st.html("".join('<div class="cu-skeleton"></div>' for _ in range(lines)))


def footer(version: str) -> None:
    st.html(f'<div class="cu-foot">CapitUp India · E-Card Platform v{html.escape(version)}</div>')


def mask_email(email: str) -> str:
    if not email or "@" not in email:
        return email or ""
    user, dom = email.split("@", 1)
    return (user[:2] + "•" * max(1, len(user) - 2)) + "@" + dom


# --- CHARTS ------------------------------------------------------------------------------------------
def _base(chart: alt.Chart) -> alt.Chart:
    return (chart
            .configure_view(strokeWidth=0)
            .configure_axis(grid=True, gridColor="#EFECE5", domain=False, tickColor="#E6E2D8",
                            labelColor=MUTED, titleColor=MUTED, labelFontSize=11, titleFontSize=11)
            .configure_legend(labelColor=INK, titleColor=MUTED, orient="top", symbolType="square"))


def _show(chart: alt.Chart, height: int) -> None:
    """Theme and draw a chart. Streamlit treats the spec's height as a hint, so the full height is passed here."""
    st.altair_chart(_base(chart), width="stretch", height=int(height))


def hbar(df: pd.DataFrame, cat: str, val: str, cat_title: str, val_title: str, color: str = SERIES[0],
         height: Optional[int] = None) -> None:
    if df.empty:
        empty_state("No data yet", "This chart fills in as cards are ingested.")
        return
    h = height or 70 + 32 * len(df)
    c = alt.Chart(df).mark_bar(cornerRadiusEnd=4, height={"band": 0.62}, color=color).encode(
        y=alt.Y(f"{cat}:N", sort="-x", title=None, axis=alt.Axis(labelLimit=150)),
        x=alt.X(f"{val}:Q", title=val_title),
        tooltip=[alt.Tooltip(f"{cat}:N", title=cat_title), alt.Tooltip(f"{val}:Q", title=val_title, format=",")],
    )
    _show(c, h)


def area_over_time(df: pd.DataFrame, x: str, y: str, x_title: str, y_title: str) -> None:
    if df.empty or df[y].sum() == 0:
        empty_state("No cards in this period", "Weekly totals appear after the first batch.")
        return
    hover = alt.selection_point(fields=[x], nearest=True, on="pointerover", empty=False)
    base = alt.Chart(df).encode(x=alt.X(f"{x}:T", title=x_title))
    area = base.mark_area(line={"color": SERIES[0], "strokeWidth": 2}, color=alt.Gradient(
        gradient="linear", stops=[alt.GradientStop(color="#FFFFFF", offset=0),
                                  alt.GradientStop(color="#C9D9EA", offset=1)], x1=1, x2=1, y1=1, y2=0),
        interpolate="monotone").encode(y=alt.Y(f"{y}:Q", title=y_title))
    rule = base.mark_rule(color="#9CA3AF").encode(
        opacity=alt.condition(hover, alt.value(1), alt.value(0)),
        tooltip=[alt.Tooltip(f"{x}:T", title="Week of", format="%d %b %Y"), alt.Tooltip(f"{y}:Q", title=y_title)],
    ).add_params(hover)
    dots = base.mark_circle(size=64, color=SERIES[0]).encode(
        y=f"{y}:Q", opacity=alt.condition(hover, alt.value(1), alt.value(0)))
    _show(alt.layer(area, rule, dots), 290)


def coverage_bars(df: pd.DataFrame) -> None:
    """Employees with a card (blue) against everyone in the directory (track)."""
    if df.empty:
        empty_state("No coverage data yet", "Upload cards and sync the employee directory to see coverage.")
        return
    d = df.copy()
    d["in_directory"] = d[["in_directory", "with_card"]].max(axis=1)
    d["pct"] = (d["with_card"] / d["in_directory"].where(d["in_directory"] > 0)).fillna(0)
    order = d.sort_values("in_directory", ascending=False)["company_name"].tolist()
    y = alt.Y("company_name:N", sort=order, title=None, axis=alt.Axis(labelLimit=150))
    legend = alt.Color("series:N", title=None, scale=alt.Scale(domain=["In directory", "Has a card"],
                                                                range=[TRACK, SERIES[0]]))
    tip = [alt.Tooltip("company_name:N", title="Company"), alt.Tooltip("with_card:Q", title="Has a card", format=","),
           alt.Tooltip("in_directory:Q", title="In directory", format=","),
           alt.Tooltip("pct:Q", title="Coverage", format=".0%")]
    base = alt.Chart(d).encode(y=y, tooltip=tip)
    track = base.transform_calculate(series="'In directory'").mark_bar(
        cornerRadiusEnd=4, height={"band": 0.62}).encode(x=alt.X("in_directory:Q", title="Employees"), color=legend)
    fill = base.transform_calculate(series="'Has a card'").mark_bar(
        cornerRadiusEnd=4, height={"band": 0.62}).encode(x="with_card:Q", color=legend)
    _show(alt.layer(track, fill), 90 + 36 * len(d))


def delivery_bars(df: pd.DataFrame) -> None:
    """E-mails delivered (blue) and failed (red, status) per month."""
    if df.empty:
        empty_state("No e-mails sent yet", "Monthly delivery appears after the first welcome-kit batch.")
        return
    m = df.groupby("month")[["delivered", "failed"]].sum().reset_index().tail(6)
    long = m.melt(id_vars="month", var_name="status", value_name="n")
    long["status"] = long["status"].map({"delivered": "Delivered", "failed": "Failed"})
    c = alt.Chart(long).mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4, width={"band": 0.36}).encode(
        x=alt.X("month:O", title=None, axis=alt.Axis(labelAngle=0)),
        xOffset="status:N",
        y=alt.Y("n:Q", title="E-mails"),
        color=alt.Color("status:N", title=None, scale=alt.Scale(domain=["Delivered", "Failed"],
                                                                 range=[SERIES[0], CRITICAL])),
        tooltip=[alt.Tooltip("month:O", title="Month"), alt.Tooltip("status:N", title="Status"),
                 alt.Tooltip("n:Q", title="E-mails", format=",")],
    )
    _show(c, 300)


def column_bars(df: pd.DataFrame, cat: str, val: str, val_title: str, color: str = SERIES[1]) -> None:
    if df.empty or df[val].sum() == 0:
        empty_state("Nothing waiting", "Cards without an Employee ID will show here by how long they have waited.")
        return
    c = alt.Chart(df).mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4, width={"band": 0.5}, color=color).encode(
        x=alt.X(f"{cat}:N", sort=None, title=None), y=alt.Y(f"{val}:Q", title=val_title),
        tooltip=[alt.Tooltip(f"{cat}:N", title="Waiting"), alt.Tooltip(f"{val}:Q", title=val_title)],
    )
    _show(c, 260)


def html_frame(content: str, height: int = 450) -> None:
    """Render a full HTML e-mail preview (st.iframe on current Streamlit, the old component otherwise)."""
    if hasattr(st, "iframe"):
        st.iframe(content, height=height)
    else:  # Streamlit before st.iframe existed
        import streamlit.components.v1 as components
        components.html(content, height=height, scrolling=True)
