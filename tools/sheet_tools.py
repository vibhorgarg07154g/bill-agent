"""
Google Sheets integration via gspread.
Authenticates using the same OAuth token as Gmail.
"""

import logging
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from google.oauth2.credentials import Credentials

load_dotenv()

logger = logging.getLogger(__name__)

TOKEN_FILE = Path("config/gmail_token.json")
WORKSHEET_NAME = "Bills"

HEADER_ROW = [
    "Client",
    "Email ID",
    "Received Date",
    "Vendor Name",
    "Invoice #",
    "Bill Date",
    "Due Date",
    "Amount",
    "Currency",
    "Confidence",
    "PDF Path",
    "Status",
    "Reviewer Notes",
    "Agent Steps",
    "Est. Token Cost ($)",
    "Error Notes",
]

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.file",
]


def _get_gspread_client():
    """Build a gspread client using the stored OAuth token."""
    import gspread

    if not TOKEN_FILE.exists():
        raise FileNotFoundError(
            f"Gmail OAuth token not found at {TOKEN_FILE}. "
            "Run the agent once to authenticate."
        )

    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
    client = gspread.authorize(creds)
    return client


def get_or_create_sheet(sheet_id: str):
    """
    Open the spreadsheet by ID and get (or create) the 'Bills' worksheet.
    If the worksheet is new, writes the header row.
    Returns the worksheet object.
    """
    client = _get_gspread_client()
    spreadsheet = client.open_by_key(sheet_id)

    try:
        worksheet = spreadsheet.worksheet(WORKSHEET_NAME)
        logger.debug("Opened existing worksheet: %s", WORKSHEET_NAME)
    except Exception:
        worksheet = spreadsheet.add_worksheet(
            title=WORKSHEET_NAME, rows=1000, cols=len(HEADER_ROW)
        )
        worksheet.append_row(HEADER_ROW)
        logger.info("Created new worksheet '%s' with headers", WORKSHEET_NAME)

    return worksheet


def append_bill_row(sheet_id: str, bill_data: dict[str, Any]) -> int:
    """
    Append a bill row to the Google Sheet.
    Status defaults to 'Pending Review'.
    Returns the row number of the appended row.
    """
    worksheet = get_or_create_sheet(sheet_id)

    row = [
        bill_data.get("client", ""),
        bill_data.get("email_id", ""),
        bill_data.get("received_date", ""),
        bill_data.get("vendor_name", ""),
        bill_data.get("invoice_number", ""),
        bill_data.get("bill_date", ""),
        bill_data.get("due_date", ""),
        bill_data.get("total_amount", ""),
        bill_data.get("currency", ""),
        bill_data.get("confidence", ""),
        bill_data.get("pdf_path", ""),
        bill_data.get("status", "Pending Review"),
        bill_data.get("reviewer_notes", ""),
        bill_data.get("agent_steps", ""),
        bill_data.get("est_token_cost", ""),
        bill_data.get("error_notes", ""),
    ]

    result = worksheet.append_row(row)
    # gspread returns updates dict; compute row number from range
    try:
        updated_range = result.get("updates", {}).get("updatedRange", "")
        # e.g. "Bills!A5:P5" -> row 5
        row_num = int(updated_range.split("!")[1].split(":")[0].lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ"))
    except Exception:
        row_num = -1

    logger.info(
        "Appended bill row for vendor=%s invoice=%s (row ~%d)",
        bill_data.get("vendor_name"),
        bill_data.get("invoice_number"),
        row_num,
    )
    return row_num
