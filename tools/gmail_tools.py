"""
Gmail API helpers — OAuth2 authentication, email fetching, attachment
download, and label management.
"""

import base64
import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

load_dotenv()

logger = logging.getLogger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/drive.file",
]

CREDENTIALS_FILE = Path("config/gmail_credentials.json")
TOKEN_FILE = Path("config/gmail_token.json")


def get_gmail_service():
    """Authenticate via OAuth2 and return a Gmail API service object."""
    creds = None
    if TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not CREDENTIALS_FILE.exists():
                raise FileNotFoundError(
                    f"Gmail credentials not found at {CREDENTIALS_FILE}. "
                    "Download from Google Cloud Console and save there."
                )
            flow = InstalledAppFlow.from_client_secrets_file(
                str(CREDENTIALS_FILE), SCOPES
            )
            creds = flow.run_local_server(port=0)
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(creds.to_json())
        logger.info("OAuth token saved to %s", TOKEN_FILE)

    service = build("gmail", "v1", credentials=creds)
    logger.debug("Gmail service ready")
    return service


def fetch_wrapper_emails(service, client_config: dict) -> list[dict]:
    """
    Fetch unread emails from the configured sender.
    Query: is:unread from:{sender_email}
    Then filter in Python by subject_keyword.
    Returns list of full email message dicts.
    """
    wrapper = client_config.get("wrapper_email", {})
    sender_email = wrapper.get("sender_email", "")
    subject_keyword = wrapper.get("subject_keyword", "").lower()

    query = f"is:unread from:{sender_email}"
    logger.info("Gmail query: %s", query)

    result = (
        service.users()
        .messages()
        .list(userId="me", q=query, maxResults=50)
        .execute()
    )
    messages = result.get("messages", [])
    logger.info("Found %d candidate messages", len(messages))

    wrapper_emails = []
    for msg_ref in messages:
        msg = (
            service.users()
            .messages()
            .get(userId="me", id=msg_ref["id"], format="full")
            .execute()
        )
        meta = extract_email_metadata(msg)
        if subject_keyword in meta["subject"].lower():
            wrapper_emails.append(msg)
            logger.info("Matched wrapper email: %s", meta["subject"][:80])
        else:
            logger.debug(
                "Skipped (subject mismatch): %s", meta["subject"][:80]
            )

    return wrapper_emails


def extract_email_metadata(email_msg: dict) -> dict:
    """Extract id, subject, sender, date, snippet from a Gmail message dict."""
    headers = {
        h["name"]: h["value"]
        for h in email_msg.get("payload", {}).get("headers", [])
    }
    return {
        "id": email_msg.get("id", ""),
        "subject": headers.get("Subject", ""),
        "sender": headers.get("From", ""),
        "date": headers.get("Date", ""),
        "snippet": email_msg.get("snippet", ""),
    }


def _get_parts(payload: dict) -> list[dict]:
    """Recursively collect all MIME parts from a message payload."""
    parts = []
    if "parts" in payload:
        for part in payload["parts"]:
            parts.extend(_get_parts(part))
    else:
        parts.append(payload)
    return parts


def download_eml_attachments(
    service, email_msg: dict, output_dir: str
) -> list[str]:
    """
    Find and save all .eml attachments from a Gmail message.
    Saves as eml_{index}_{filename}.eml in output_dir.
    Returns list of saved file paths.
    """
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    payload = email_msg.get("payload", {})
    all_parts = []
    # Walk parts recursively
    def walk(p):
        if "parts" in p:
            for sub in p["parts"]:
                walk(sub)
        else:
            all_parts.append(p)
    # Also check top-level parts list
    if "parts" in payload:
        for part in payload["parts"]:
            walk(part)
    else:
        all_parts.append(payload)

    saved_paths = []
    eml_index = 0

    for part in all_parts:
        mime_type = part.get("mimeType", "")
        filename = part.get("filename", "") or ""
        body = part.get("body", {})
        attachment_id = body.get("attachmentId")

        is_eml = mime_type == "message/rfc822" or filename.lower().endswith(".eml")
        if not is_eml:
            continue

        # Fetch attachment data
        if attachment_id:
            att = (
                service.users()
                .messages()
                .attachments()
                .get(
                    userId="me",
                    messageId=email_msg["id"],
                    id=attachment_id,
                )
                .execute()
            )
            data = base64.urlsafe_b64decode(att["data"])
        elif body.get("data"):
            data = base64.urlsafe_b64decode(body["data"])
        else:
            logger.warning("No data for .eml part: %s", filename)
            continue

        safe_name = filename if filename else f"attachment_{eml_index}.eml"
        save_name = f"eml_{eml_index}_{safe_name}"
        if not save_name.lower().endswith(".eml"):
            save_name += ".eml"

        save_path = out / save_name
        save_path.write_bytes(data)
        saved_paths.append(str(save_path))
        logger.info("Saved .eml attachment: %s", save_path)
        eml_index += 1

    logger.info(
        "Downloaded %d .eml attachments from email %s",
        len(saved_paths),
        email_msg.get("id"),
    )
    return saved_paths


def get_or_create_label(service, label_name: str) -> str:
    """Return label ID, creating it if it doesn't exist."""
    labels = service.users().labels().list(userId="me").execute()
    for label in labels.get("labels", []):
        if label["name"] == label_name:
            return label["id"]

    # Create nested label (parent/child)
    new_label = (
        service.users()
        .labels()
        .create(
            userId="me",
            body={
                "name": label_name,
                "labelListVisibility": "labelShow",
                "messageListVisibility": "show",
            },
        )
        .execute()
    )
    logger.info("Created label: %s (id=%s)", label_name, new_label["id"])
    return new_label["id"]


def mark_as_processed(service, email_id: str, label_name: str) -> None:
    """Add processed label and remove UNREAD label from an email."""
    label_id = get_or_create_label(service, label_name)
    service.users().messages().modify(
        userId="me",
        id=email_id,
        body={
            "addLabelIds": [label_id],
            "removeLabelIds": ["UNREAD"],
        },
    ).execute()
    logger.info("Marked email %s as processed with label %s", email_id, label_name)
