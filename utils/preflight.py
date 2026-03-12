"""
Preflight checks for bill-agent.
Fast, pure-Python checks that run before any Claude calls.
"""

import logging

logger = logging.getLogger(__name__)

BILL_KEYWORDS = [
    "invoice",
    "bill",
    "statement",
    "receipt",
    "payment due",
    "amount due",
    "remittance",
]


def is_wrapper_email(subject: str, sender: str, client_config: dict) -> bool:
    """
    Returns True only if BOTH conditions are met:
      - sender exactly matches wrapper_email.sender_email (case-insensitive)
      - subject contains wrapper_email.subject_keyword (case-insensitive substring)

    Logs which condition failed when returning False.
    """
    wrapper = client_config.get("wrapper_email", {})
    expected_sender = wrapper.get("sender_email", "").lower()
    subject_keyword = wrapper.get("subject_keyword", "").lower()

    sender_lower = sender.lower().strip()
    subject_lower = subject.lower().strip()

    sender_match = sender_lower == expected_sender
    subject_match = subject_keyword in subject_lower

    if not sender_match and not subject_match:
        logger.debug(
            "is_wrapper_email=False: sender mismatch (%r != %r) AND "
            "subject keyword %r not found in %r",
            sender_lower,
            expected_sender,
            subject_keyword,
            subject_lower,
        )
        return False

    if not sender_match:
        logger.debug(
            "is_wrapper_email=False: sender mismatch (%r != %r)",
            sender_lower,
            expected_sender,
        )
        return False

    if not subject_match:
        logger.debug(
            "is_wrapper_email=False: subject keyword %r not found in %r",
            subject_keyword,
            subject_lower,
        )
        return False

    logger.debug("is_wrapper_email=True for sender=%r subject=%r", sender, subject)
    return True


def quick_bill_check(subject: str, body_snippet: str) -> bool:
    """
    Returns True if subject or body_snippet contains any BILL_KEYWORDS.
    Pure string check — no Claude call.
    Logs the skip reason when returning False.
    """
    combined = (subject + " " + body_snippet).lower()
    for keyword in BILL_KEYWORDS:
        if keyword in combined:
            logger.debug("quick_bill_check=True: matched keyword %r", keyword)
            return True

    logger.debug(
        "quick_bill_check=False: no bill keywords found in subject=%r snippet=%r",
        subject[:80],
        body_snippet[:80],
    )
    return False
