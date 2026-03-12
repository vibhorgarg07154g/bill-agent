"""
Parse .eml files using only Python's built-in email library.
No third-party dependencies.
"""

import email
import logging
import re
from email import policy
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# URL filter patterns — skip tracking/unsubscribe links
_FILTER_PATTERNS = re.compile(
    r"unsubscribe|pixel|track|open\.php|click\.php|list-unsubscribe",
    re.IGNORECASE,
)
_URL_PATTERN = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)


def _extract_urls(text: str) -> list[str]:
    """Extract https?:// URLs from text, filtering noise URLs."""
    raw = _URL_PATTERN.findall(text or "")
    cleaned = []
    seen = set()
    for url in raw:
        # Strip trailing punctuation that isn't part of the URL
        url = url.rstrip(".,;)")
        if url in seen:
            continue
        seen.add(url)
        if not _FILTER_PATTERNS.search(url):
            cleaned.append(url)
    return cleaned


def _decode_payload(part) -> str:
    """Decode a message part payload to a string, ignoring encoding errors."""
    payload = part.get_payload(decode=True)
    if payload is None:
        return ""
    charset = part.get_content_charset() or "utf-8"
    return payload.decode(charset, errors="ignore")


def parse_eml(eml_path: str) -> dict[str, Any]:
    """
    Parse an .eml file and return structured data.

    Returns:
        {
            subject: str,
            sender: str,
            date: str,
            body_text: str,       # plain text preferred over HTML
            body_html: str,
            pdf_attachments: [{"filename": str, "data": bytes}],
            links: [str],         # filtered URLs
            has_pdf_attachment: bool,
        }
    """
    result: dict[str, Any] = {
        "subject": "",
        "sender": "",
        "date": "",
        "body_text": "",
        "body_html": "",
        "pdf_attachments": [],
        "links": [],
        "has_pdf_attachment": False,
    }

    path = Path(eml_path)
    try:
        raw_bytes = path.read_bytes()
    except Exception as e:
        logger.error("Cannot read .eml file %s: %s", eml_path, e)
        return result

    try:
        msg = email.message_from_bytes(raw_bytes, policy=policy.compat32)
    except Exception as e:
        logger.error("Cannot parse .eml file %s: %s", eml_path, e)
        return result

    result["subject"] = msg.get("Subject", "") or ""
    result["sender"] = msg.get("From", "") or ""
    result["date"] = msg.get("Date", "") or ""

    body_text_parts: list[str] = []
    body_html_parts: list[str] = []

    for part in msg.walk():
        content_type = part.get_content_type()
        disposition = str(part.get("Content-Disposition", ""))
        filename = part.get_filename() or ""

        # PDF attachment
        if content_type == "application/pdf" or (
            filename.lower().endswith(".pdf")
        ):
            try:
                data = part.get_payload(decode=True)
                if data:
                    result["pdf_attachments"].append(
                        {"filename": filename or "attachment.pdf", "data": data}
                    )
                    logger.debug("Found PDF attachment: %s", filename)
            except Exception as e:
                logger.warning("Could not read PDF attachment %s: %s", filename, e)
            continue

        # Skip other attachments
        if "attachment" in disposition.lower() and filename:
            continue

        if content_type == "text/plain":
            body_text_parts.append(_decode_payload(part))
        elif content_type == "text/html":
            body_html_parts.append(_decode_payload(part))

    result["body_text"] = "\n".join(body_text_parts).strip()
    result["body_html"] = "\n".join(body_html_parts).strip()
    result["has_pdf_attachment"] = len(result["pdf_attachments"]) > 0

    # Extract URLs from both text and HTML bodies
    all_text = result["body_text"] + " " + result["body_html"]
    result["links"] = _extract_urls(all_text)

    logger.debug(
        "Parsed %s: subject=%r, pdfs=%d, links=%d",
        eml_path,
        result["subject"][:60],
        len(result["pdf_attachments"]),
        len(result["links"]),
    )
    return result
