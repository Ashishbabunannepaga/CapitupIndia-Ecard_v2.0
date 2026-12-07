"""E-mail: SMTP sending, assets, the welcome-kit template and delivery logs."""

from __future__ import annotations

import html
import logging
import smtplib
from datetime import datetime
from email.mime.application import MIMEApplication
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Iterable, List, Optional, Tuple

import streamlit as st
from bson.binary import Binary

from .config import smtp_settings
from .db import get_db


# --- ASSET VAULT (logo, poster, claim form) ------------------------------------------------------
@st.cache_data(ttl=300, show_spinner=False)
def get_asset(asset_name):
    doc = get_db().assets.find_one({"name": asset_name})
    return bytes(doc["data"]) if doc else None


def save_asset(asset_name, binary_data):
    get_db().assets.update_one({"name": asset_name}, {"$set": {"data": Binary(binary_data)}}, upsert=True)
    get_asset.clear()


def delete_asset(asset_name):
    get_db().assets.delete_one({"name": asset_name})
    get_asset.clear()


# --- SMTP ------------------------------------------------------------------------------------------
def smtp_configured() -> bool:
    cfg = smtp_settings()
    return all(cfg.get(k) for k in ("server", "port", "username", "password", "sender_email"))


def _deliver(recipient: str, msg) -> None:
    cfg = smtp_settings()
    port = int(cfg["port"])
    if port == 465:
        with smtplib.SMTP_SSL(cfg["server"], port, timeout=25) as server:
            server.login(cfg["username"], cfg["password"])
            server.sendmail(cfg["username"], recipient, msg.as_string())
    else:
        with smtplib.SMTP(cfg["server"], port, timeout=25) as server:
            server.ehlo(); server.starttls(); server.ehlo()
            server.login(cfg["username"], cfg["password"])
            server.sendmail(cfg["username"], recipient, msg.as_string())


def send_html(recipient: str, subject: str, body_html: str,
              attachments: Iterable[Tuple[str, bytes, str]] = ()) -> Tuple[bool, Optional[str]]:
    """Plain HTML e-mail with optional (file name, bytes, subtype) attachments."""
    try:
        cfg = smtp_settings()
        msg = MIMEMultipart("mixed")
        msg["From"] = cfg["sender_email"]
        msg["To"] = recipient
        msg["Subject"] = subject
        msg.attach(MIMEText(body_html, "html"))
        for name, data, subtype in attachments:
            part = MIMEApplication(data, _subtype=subtype)
            part.add_header("Content-Disposition", "attachment", filename=name)
            msg.attach(part)
        _deliver(recipient, msg)
        return True, None
    except Exception as e:
        logging.error("E-mail to %s failed: %s", recipient, e)
        return False, str(e)


def code_email_html(title: str, code: str) -> str:
    return (f"""<div style="font-family: Arial, sans-serif; padding: 20px; border: 1px solid #C29B38; border-radius: 8px; max-width: 500px;">"""
            f"""<div style="background-color: #0B1E30; padding: 15px; text-align: center;"><h2 style="color: #ffffff; margin: 0;">{html.escape(title)}</h2></div>"""
            f"""<div style="padding: 20px; text-align: center;"><p>Your one-time security code is:</p>"""
            f"""<div style="background-color: #F4F6F8; padding: 12px; font-size: 26px; font-weight: bold; letter-spacing: 6px; color: #0B1E30; border-radius: 4px;">{code}</div>"""
            f"""<p style="color: #666; font-size: 11px; margin-top: 15px;">Valid for 5 minutes. If you did not ask for it, ignore this e-mail.</p></div></div>""")


def send_multi_ecard_email(recipient_email, subject, body_html, cards_list):
    try:
        cfg = smtp_settings()
        msg = MIMEMultipart('mixed')
        msg['From'] = cfg["sender_email"]
        msg['To'] = recipient_email
        msg['Subject'] = subject
        msg_related = MIMEMultipart('related')
        msg.attach(msg_related)

        poster_bytes = get_asset("poster")
        if poster_bytes:
            poster_tag = """<tr><td align="center" style="padding: 0 40px 30px 40px;"><img src="cid:poster_image" alt="Mediclaim Summary Poster" style="width: 100%; max-width: 520px; height: auto; border-radius: 6px; display: block;" /></td></tr>"""
            body_html = body_html.replace("<!-- FOOTER -->", poster_tag + "\n<!-- FOOTER -->")

        msg_related.attach(MIMEText(body_html, 'html'))
        logo_bytes = get_asset("logo")
        if logo_bytes:
            msg_logo = MIMEImage(logo_bytes)
            msg_logo.add_header('Content-ID', '<logo_image>')
            msg_logo.add_header('Content-Disposition', 'inline', filename="logo.png")
            msg_related.attach(msg_logo)
        if poster_bytes:
            msg_img = MIMEImage(poster_bytes)
            msg_img.add_header('Content-ID', '<poster_image>')
            msg_img.add_header('Content-Disposition', 'inline', filename="poster.png")
            msg_related.attach(msg_img)

        for card in cards_list:
            attachment = MIMEApplication(bytes(card["pdf_data"]), _subtype="pdf")
            attachment.add_header('Content-Disposition', 'attachment', filename=f"HealthCard_{card['card_type']}.pdf")
            msg.attach(attachment)

        claim_bytes = get_asset("claim_form")
        if claim_bytes:
            claim_attachment = MIMEApplication(claim_bytes, _subtype="pdf")
            claim_attachment.add_header('Content-Disposition', 'attachment', filename="Reimbursement_Claim_Form.pdf")
            msg.attach(claim_attachment)
        _deliver(recipient_email, msg)
        return True, None
    except Exception as e:
        return False, str(e)


# --- DELIVERY LOGS ---------------------------------------------------------------------------------
def log_email_dispatch(emp_id, name, recipient_email, policy_no, status, error_reason=None, campaign_type="WELCOME_KIT"):
    """Per-e-mail log (kept 7 days) plus a permanent monthly counter per campaign and policy."""
    try:
        db = get_db()
        db.email_logs.insert_one({
            "emp_id": str(emp_id).strip().upper(), "name": str(name).strip(),
            "recipient_email": str(recipient_email).strip().lower(), "policy_no": str(policy_no).strip().upper(),
            "status": status, "campaign_type": campaign_type, "error_reason": str(error_reason) if error_reason else None,
            "dispatched_by": st.session_state.get("username", "SYSTEM"), "timestamp": datetime.utcnow()
        })
        db.campaign_stats.update_one(
            {"campaign_type": campaign_type, "policy_no": str(policy_no).strip().upper(),
             "month": datetime.utcnow().strftime("%Y-%m")},
            {"$inc": {"delivered" if status == "DELIVERED" else "failed": 1},
             "$set": {"updated_at": datetime.utcnow()}}, upsert=True)
    except Exception as e:
        logging.error(f"Log dispatch error: {e}")



# --- WELCOME KIT E-MAIL (IndusInd General Insurance) ---
WELCOME_KIT_TEMPLATE = """<div style="font-family: 'Segoe UI', Arial, sans-serif; color: #333; line-height: 1.6; max-width: 650px; margin: 0 auto; border: 1px solid #C29B38; border-radius: 12px; overflow: hidden; box-shadow: 0 4px 15px rgba(0,0,0,0.05); background-color: #ffffff;">
  <div style="background-color: #0B1E30; padding: 28px 24px; text-align: center; border-bottom: 3px solid #C29B38;">
    <!-- LOGO -->
    <h2 style="color: #ffffff; margin: 0; font-size: 22px; letter-spacing: 1px; font-weight: 800; text-transform: uppercase;">CAPITUP INDIA</h2>
    <p style="color: #C29B38; margin: 5px 0 0 0; font-size: 11px; font-weight: bold; letter-spacing: 2px;">YOUR SECURE EMPLOYEE BENEFITS PARTNER</p>
  </div>
  <div style="background-color: #7A1F2B; padding: 10px 24px; text-align: center;">
    <p style="margin: 0; color: #ffffff; font-size: 12px; letter-spacing: 1px;">GROUP HEALTH INSURANCE &nbsp;|&nbsp; INSURED BY <strong>INDUSIND GENERAL INSURANCE</strong></p>
  </div>
  <div style="padding: 32px 24px;">
    <p style="font-size: 15px; margin-top: 0;">Dear <strong>{{name}}</strong>,</p>
    <p style="font-size: 14px;">Welcome to your Group Health Insurance cover, arranged by <strong>CapitUp India</strong> for <strong>{{company_name}}</strong>. Your policy is with <strong>IndusInd General Insurance Company Limited</strong> (formerly Reliance General Insurance) and is active for the period <strong>{{policy_period}}</strong>.</p>
    <p style="font-size: 14px;">Your Health Card / E-Card is attached. Please save it on your phone and keep a copy handy: you will need it at the hospital for cashless treatment.</p>
    <div style="background-color: #F4F6F8; border-left: 4px solid #C29B38; padding: 14px; margin: 20px 0; border-radius: 4px;">
      <table style="width: 100%; border-collapse: collapse; font-size: 13px;">
        <tr><td style="width: 40%; font-weight: bold; color: #0B1E30; padding: 3px 0;">Employee ID:</td><td style="color: #333;">{{emp_id}}</td></tr>
        <tr><td style="font-weight: bold; color: #0B1E30; padding: 3px 0;">Company:</td><td style="color: #333;">{{company_name}}</td></tr>
        <tr><td style="font-weight: bold; color: #0B1E30; padding: 3px 0;">Insurer:</td><td style="color: #333;">IndusInd General Insurance</td></tr>
        <tr><td style="font-weight: bold; color: #0B1E30; padding: 3px 0;">Policy Number:</td><td style="color: #333;">{{policy_no}}</td></tr>
        <tr><td style="font-weight: bold; color: #0B1E30; padding: 3px 0;">Policy Period:</td><td style="color: #333;">{{policy_period}}</td></tr>
      </table>
    </div>

    <h3 style="color: #0B1E30; font-size: 15px; margin: 26px 0 8px 0; border-bottom: 2px solid #C29B38; padding-bottom: 4px;">How to use your cover</h3>
    <table style="width: 100%; border-collapse: collapse; font-size: 13px;">
      <tr>
        <td style="vertical-align: top; padding: 8px 10px 8px 0; width: 50%;">
          <p style="margin: 0 0 4px 0; font-weight: bold; color: #7A1F2B;">🏥 Cashless (network hospital)</p>
          <p style="margin: 0; color: #444;">Show your e-card and a photo ID at the hospital's insurance / TPA desk. For a planned admission, inform the insurer <strong>at least 48 hours before</strong>. In an emergency, inform the insurer <strong>within 24 hours</strong> of admission. {{tpa_line}} If you need help, call CapitUp (details below).</p>
        </td>
        <td style="vertical-align: top; padding: 8px 0 8px 10px; width: 50%;">
          <p style="margin: 0 0 4px 0; font-weight: bold; color: #7A1F2B;">🧾 Reimbursement</p>
          <p style="margin: 0; color: #444;">If you are treated at a non-network hospital, pay the bills and submit the attached <strong>Claim Form</strong> with the original bills, discharge summary and reports, within the time limit in your policy terms. Write to us if you need help with it.</p>
        </td>
      </tr>
    </table>
    <p style="font-size: 13px; margin: 10px 0 0 0;">Find a network hospital near you: <a href="https://www.indusindinsurance.com/about-us/our-network-hospitals/" style="color: #7A1F2B; font-weight: bold;">IndusInd network hospital locator</a></p>

    <h3 style="color: #0B1E30; font-size: 15px; margin: 26px 0 8px 0; border-bottom: 2px solid #C29B38; padding-bottom: 4px;">Need help? Contact CapitUp</h3>
    <table style="width: 100%; border-collapse: collapse; font-size: 13px;">
      <tr><td style="width: 40%; font-weight: bold; color: #0B1E30; padding: 4px 0; vertical-align: top;">📞 Call us:</td><td style="color: #333;">+91 99638 03876 (Uday)</td></tr>
      <tr><td style="font-weight: bold; color: #0B1E30; padding: 4px 0; vertical-align: top;">✉️ Email us:</td><td style="color: #333;"><a href="mailto:syamala.g@capitupindia.com" style="color: #7A1F2B;">syamala.g@capitupindia.com</a> &nbsp;|&nbsp; <a href="mailto:info@capitupindia.com" style="color: #7A1F2B;">info@capitupindia.com</a></td></tr>
      <tr><td style="font-weight: bold; color: #0B1E30; padding: 4px 0; vertical-align: top;">📍 Visit us:</td><td style="color: #333;">4th Floor, HUDA Techno Enclave, HITEC City, Hyderabad-500081</td></tr>
    </table>
    <p style="font-size: 13px; font-weight: bold; color: #0B1E30; margin: 18px 0 6px 0;">Escalation matrix (if your query is not resolved)</p>
    <table style="width: 100%; border-collapse: collapse; font-size: 13px; border: 1px solid #e5e7eb;">
      <tr style="background-color: #0B1E30; color: #ffffff;"><td style="padding: 6px 10px; font-weight: bold;">Level</td><td style="padding: 6px 10px; font-weight: bold;">Contact</td><td style="padding: 6px 10px; font-weight: bold;">Phone</td></tr>
      <tr><td style="padding: 6px 10px; border-top: 1px solid #e5e7eb;">Level 1</td><td style="padding: 6px 10px; border-top: 1px solid #e5e7eb;">Uday</td><td style="padding: 6px 10px; border-top: 1px solid #e5e7eb;">+91 99638 03876</td></tr>
      <tr style="background-color: #F4F6F8;"><td style="padding: 6px 10px; border-top: 1px solid #e5e7eb;">Level 2</td><td style="padding: 6px 10px; border-top: 1px solid #e5e7eb;">Syamala G</td><td style="padding: 6px 10px; border-top: 1px solid #e5e7eb;">+91 94945 46630</td></tr>
      <tr><td style="padding: 6px 10px; border-top: 1px solid #e5e7eb;">Level 3</td><td style="padding: 6px 10px; border-top: 1px solid #e5e7eb;">Sravani</td><td style="padding: 6px 10px; border-top: 1px solid #e5e7eb;">+91 93811 34800</td></tr>
    </table>

    <!-- Correction Form Button with Dynamic URL-encoded parameters -->
    <div style="text-align: center; margin: 30px 0 0 0;">
      <p style="font-size: 13px; margin: 0 0 10px 0;">Is your name, date of birth or a dependant wrong on the e-card? Tell us before the window closes.</p>
      <a href="{{correction_url}}" style="background-color: #23C2A9; color: #ffffff; padding: 12px 26px; text-decoration: none; font-size: 13px; font-weight: bold; border-radius: 6px; display: inline-block;">📝 Request E-Card Correction</a>
      <p style="color: #C29B38; font-size: 11px; font-weight: bold; margin-top: 8px;">⏱️ Correction Form Window Closes On: {{deadline}}</p>
    </div>
  </div>
  <!-- FOOTER -->
  <div style="background-color: #F4F6F8; padding: 24px; text-align: center; border-top: 1px solid #e5e7eb;">
    <p style="margin: 0; font-size: 12px; color: #0B1E30; font-weight: bold;">Thank you for being part of the CapitUp Family</p>
    <p style="margin: 4px 0 0 0; font-size: 10px; color: #888;">CapitUp India Pvt. Ltd. | 4th Floor, HUDA Techno Enclave, HITEC City, Hyderabad-500081</p>
    <p style="margin: 6px 0 0 0; font-size: 9px; color: #999;">Insurance is underwritten by IndusInd General Insurance Company Limited (formerly Reliance General Insurance Company Limited), IRDAI Reg. No. 103. Cover is subject to the terms, conditions and exclusions of your group policy.</p>
  </div>
</div>"""


def render_welcome_body(template_html, name, emp_id, company_name, policy_no, deadline, correction_url, policy_period, tpa_desk=""):
    """Fill the welcome-kit placeholders. Values typed in the UI are HTML-escaped."""
    tpa_desk = (tpa_desk or "").strip()
    if tpa_desk:
        tpa_line = f"Your claims desk / TPA: <strong>{html.escape(tpa_desk)}</strong>."
    else:
        tpa_line = "For cashless approval, call the claims helpline printed on your e-card."
    return template_html.replace("{{name}}", str(name))\
                        .replace("{{emp_id}}", str(emp_id))\
                        .replace("{{company_name}}", str(company_name))\
                        .replace("{{policy_no}}", str(policy_no))\
                        .replace("{{policy_period}}", html.escape(str(policy_period or "").strip()))\
                        .replace("{{tpa_line}}", tpa_line)\
                        .replace("{{deadline}}", str(deadline))\
                        .replace("{{correction_url}}", str(correction_url))
