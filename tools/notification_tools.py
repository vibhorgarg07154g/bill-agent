"""
Email notification tools using Gmail API.
Sends review summaries and cap alerts.
"""

import base64
import logging
import os
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)


def _build_gmail_service():
    """Import and return a Gmail service (avoids circular import)."""
    from tools.gmail_tools import get_gmail_service
    return get_gmail_service()


def _send_message(service, to: str, subject: str, body_html: str = "", body_text: str = "") -> None:
    """Send an email via Gmail API."""
    msg = MIMEMultipart("alternative")
    msg["To"] = to
    msg["Subject"] = subject

    if body_text:
        msg.attach(MIMEText(body_text, "plain"))
    if body_html:
        msg.attach(MIMEText(body_html, "html"))

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    service.users().messages().send(userId="me", body={"raw": raw}).execute()
    logger.info("Sent email to %s: %s", to, subject)


def send_review_email(
    to_email: str,
    client_name: str,
    bills: list[dict],
    sheet_url: str,
) -> None:
    """
    Send a consolidated HTML review email listing extracted bills.
    Subject: [ClientName] - N bill(s) ready for review
    """
    service = _build_gmail_service()
    count = len(bills)
    subject = f"[{client_name}] - {count} bill(s) ready for review"

    # Build table rows
    rows = ""
    for bill in bills:
        vendor = bill.get("vendor_name", "Unknown")
        invoice = bill.get("invoice_number", "—")
        amount = bill.get("total_amount", "—")
        currency = bill.get("currency", "")
        due = bill.get("due_date", "—")
        confidence = bill.get("confidence", "—")
        status = bill.get("status", "Pending Review")
        rows += f"""
        <tr>
          <td style="padding:6px 10px;border:1px solid #ddd;">{vendor}</td>
          <td style="padding:6px 10px;border:1px solid #ddd;">{invoice}</td>
          <td style="padding:6px 10px;border:1px solid #ddd;">{currency} {amount}</td>
          <td style="padding:6px 10px;border:1px solid #ddd;">{due}</td>
          <td style="padding:6px 10px;border:1px solid #ddd;">{confidence}</td>
          <td style="padding:6px 10px;border:1px solid #ddd;">{status}</td>
        </tr>"""

    body_html = f"""
    <html><body style="font-family:Arial,sans-serif;color:#333;">
    <h2 style="color:#2c5f8a;">{client_name} — Bill Review Queue</h2>
    <p>{count} bill(s) have been extracted and are ready for your review.</p>
    <table style="border-collapse:collapse;width:100%;font-size:14px;">
      <thead>
        <tr style="background:#2c5f8a;color:white;">
          <th style="padding:8px 10px;text-align:left;">Vendor</th>
          <th style="padding:8px 10px;text-align:left;">Invoice #</th>
          <th style="padding:8px 10px;text-align:left;">Amount</th>
          <th style="padding:8px 10px;text-align:left;">Due Date</th>
          <th style="padding:8px 10px;text-align:left;">Confidence</th>
          <th style="padding:8px 10px;text-align:left;">Status</th>
        </tr>
      </thead>
      <tbody>{rows}</tbody>
    </table>
    <br>
    <p>
      <a href="{sheet_url}" style="background:#2c5f8a;color:white;padding:10px 18px;
         text-decoration:none;border-radius:4px;display:inline-block;">
        Open Review Sheet
      </a>
    </p>
    <p style="color:#888;font-size:12px;">
      Sent by Bill Agent (MVP 1) &mdash; automated bill extraction.
    </p>
    </body></html>"""

    _send_message(service, to_email, subject, body_html=body_html)


def send_cap_alert_email(to_email: str, daily_total: float, cap: float) -> None:
    """
    Send a plain-text alert when the daily token cost cap is reached.
    Subject: Bill Agent - Daily token cap reached
    """
    service = _build_gmail_service()
    subject = "Bill Agent - Daily token cap reached"
    body_text = (
        f"Bill Agent has halted processing.\n\n"
        f"Today's estimated token cost: ${daily_total:.4f}\n"
        f"Daily cap: ${cap:.2f}\n\n"
        f"To resume processing, either wait until tomorrow or increase "
        f"DAILY_TOKEN_COST_CAP_USD in your .env file.\n\n"
        f"-- Bill Agent"
    )
    _send_message(service, to_email, subject, body_text=body_text)
