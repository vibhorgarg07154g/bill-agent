"""
Bill Agent — MVP 1
L2 AI Agent: Gmail polling → .eml extraction → bill parsing → Google Sheet review queue.
"""

import argparse
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

import schedule
import time
from dotenv import load_dotenv
import anthropic

load_dotenv()

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------
LOG_DIR = Path("logs")
LOG_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(LOG_DIR / "agent.log"),
    ],
)
logger = logging.getLogger("bill_agent")

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
CLASSIFICATION_MODEL = "claude-haiku-4-5-20251001"
EXTRACTION_MODEL = "claude-sonnet-4-20250514"

# ---------------------------------------------------------------------------
# System prompt
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = """You are a bookkeeping assistant agent. Process one bill email (.eml) and extract it into the review queue.

WORKFLOW:
1. Call read_eml_content first.
2. Call classify_email to determine bill type.
3. Based on type:
   - attachment   -> save_pdf_attachment -> extract_pdf_text
   - link_no_auth -> fetch_url_as_pdf   -> extract_pdf_text
   - link_with_auth -> fetch_portal_with_login -> extract_pdf_text
   - not_a_bill   -> stop (do not write to sheet)
4. Call extract_bill_data with the extracted text.
5. Call write_to_review_sheet.
6. If any step fails, try once more. Then call flag_for_manual_review.

RULES:
- Max 10 tool calls total.
- Never invent bill data — only extract what is present in the text.
- Always end with write_to_review_sheet OR flag_for_manual_review.
"""

# ---------------------------------------------------------------------------
# Tool definitions (Anthropic tool_use format)
# ---------------------------------------------------------------------------
TOOL_DEFINITIONS = [
    {
        "name": "read_eml_content",
        "description": (
            "Parse an .eml file and return its content: subject, sender, date, "
            "body text, links, and whether it has a PDF attachment."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "eml_path": {
                    "type": "string",
                    "description": "Absolute or relative path to the .eml file.",
                }
            },
            "required": ["eml_path"],
        },
    },
    {
        "name": "save_pdf_attachment",
        "description": (
            "Save a PDF attachment from an .eml file to disk. "
            "Use when classify_email returns type=attachment."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "eml_path": {"type": "string", "description": "Path to the .eml file."},
                "attachment_index": {
                    "type": "integer",
                    "description": "Zero-based index of the PDF attachment.",
                },
                "output_path": {
                    "type": "string",
                    "description": "Path where the PDF should be saved.",
                },
            },
            "required": ["eml_path", "attachment_index", "output_path"],
        },
    },
    {
        "name": "fetch_url_as_pdf",
        "description": (
            "Render a public URL as a PDF using headless Chromium. "
            "Use when classify_email returns type=link_no_auth."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "The URL to render."},
                "output_path": {
                    "type": "string",
                    "description": "Path where the PDF should be saved.",
                },
            },
            "required": ["url", "output_path"],
        },
    },
    {
        "name": "fetch_portal_with_login",
        "description": (
            "Log into a vendor portal and download/render the invoice PDF. "
            "Use when classify_email returns type=link_with_auth."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Invoice URL on the portal."},
                "output_path": {
                    "type": "string",
                    "description": "Path where the PDF should be saved.",
                },
                "vendor_name": {
                    "type": "string",
                    "description": "Vendor name to look up in clients.json.",
                },
            },
            "required": ["url", "output_path", "vendor_name"],
        },
    },
    {
        "name": "extract_pdf_text",
        "description": "Extract text from a PDF file (up to 8000 characters).",
        "input_schema": {
            "type": "object",
            "properties": {
                "pdf_path": {
                    "type": "string",
                    "description": "Path to the PDF file.",
                }
            },
            "required": ["pdf_path"],
        },
    },
    {
        "name": "classify_email",
        "description": (
            "Classify the email to determine how to retrieve the bill. "
            "Returns type (attachment|link_no_auth|link_with_auth|not_a_bill), "
            "link (if applicable), confidence, and reasoning."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "subject": {"type": "string"},
                "sender": {"type": "string"},
                "body": {"type": "string"},
                "has_pdf_attachment": {"type": "boolean"},
            },
            "required": ["subject", "sender", "body", "has_pdf_attachment"],
        },
    },
    {
        "name": "extract_bill_data",
        "description": (
            "Extract structured bill data from PDF text. "
            "Returns vendor_name, invoice_number, bill_date, due_date, "
            "total_amount, currency, line_items, and confidence."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "PDF text content."},
                "sender": {"type": "string", "description": "Email sender."},
                "subject": {"type": "string", "description": "Email subject."},
            },
            "required": ["text", "sender", "subject"],
        },
    },
    {
        "name": "write_to_review_sheet",
        "description": (
            "Write extracted bill data to the Google Sheet review queue. "
            "Status is set to 'Pending Review'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "bill_data": {
                    "type": "object",
                    "description": "Bill data dict from extract_bill_data.",
                }
            },
            "required": ["bill_data"],
        },
    },
    {
        "name": "flag_for_manual_review",
        "description": (
            "Write a row to the Google Sheet with Status='Needs Manual Review'. "
            "Call when processing fails or the bill cannot be extracted."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "eml_path": {"type": "string"},
                "reason": {
                    "type": "string",
                    "description": "Why manual review is needed.",
                },
            },
            "required": ["eml_path", "reason"],
        },
    },
]


# ---------------------------------------------------------------------------
# Tool executor
# ---------------------------------------------------------------------------

def execute_tool(
    tool_name: str,
    tool_input: dict,
    client_config: dict,
    context: dict,
) -> str:
    """
    Route a tool call to the correct function.
    classify_email and extract_bill_data make nested Claude calls.
    Returns JSON string result.
    """
    try:
        if tool_name == "read_eml_content":
            from tools.eml_parser import parse_eml
            result = parse_eml(tool_input["eml_path"])
            # Don't return raw bytes — drop pdf bytes, keep metadata
            safe = {k: v for k, v in result.items() if k != "pdf_attachments"}
            safe["pdf_attachment_count"] = len(result.get("pdf_attachments", []))
            # Store parsed eml in context for later use by save_pdf_attachment
            context["_parsed_eml"] = result
            context["_eml_path"] = tool_input["eml_path"]
            return json.dumps(safe)

        elif tool_name == "save_pdf_attachment":
            from tools.pdf_tools import save_pdf_bytes
            parsed = context.get("_parsed_eml")
            if parsed is None:
                from tools.eml_parser import parse_eml
                parsed = parse_eml(tool_input["eml_path"])
                context["_parsed_eml"] = parsed
            attachments = parsed.get("pdf_attachments", [])
            idx = tool_input.get("attachment_index", 0)
            if idx >= len(attachments):
                return json.dumps({"error": f"No attachment at index {idx}"})
            saved = save_pdf_bytes(attachments[idx]["data"], tool_input["output_path"])
            context["_last_pdf_path"] = saved
            return json.dumps({"saved_path": saved})

        elif tool_name == "fetch_url_as_pdf":
            from tools.browser_tools import fetch_url_as_pdf
            saved = fetch_url_as_pdf(tool_input["url"], tool_input["output_path"])
            context["_last_pdf_path"] = saved
            return json.dumps({"saved_path": saved})

        elif tool_name == "fetch_portal_with_login":
            from tools.browser_tools import fetch_portal_with_login
            vendor_name = tool_input.get("vendor_name", "")
            vendor_cfg = {}
            for v in client_config.get("vendors", []):
                if v.get("name", "").lower() == vendor_name.lower():
                    vendor_cfg = v
                    break
            if not vendor_cfg:
                logger.warning("Vendor '%s' not found in client config", vendor_name)
            saved = fetch_portal_with_login(
                tool_input["url"], tool_input["output_path"], vendor_cfg
            )
            context["_last_pdf_path"] = saved
            return json.dumps({"saved_path": saved})

        elif tool_name == "extract_pdf_text":
            from tools.pdf_tools import extract_text_from_pdf
            text = extract_text_from_pdf(tool_input["pdf_path"])
            context["_last_pdf_text"] = text
            return json.dumps({"text": text, "char_count": len(text)})

        elif tool_name == "classify_email":
            return _classify_email_tool(tool_input, context)

        elif tool_name == "extract_bill_data":
            return _extract_bill_data_tool(tool_input, context)

        elif tool_name == "write_to_review_sheet":
            from tools.sheet_tools import append_bill_row
            bill_data = tool_input.get("bill_data", {})
            # Enrich with agent context
            bill_data["client"] = context.get("_client_name", "")
            bill_data["email_id"] = context.get("_email_id", "")
            bill_data["received_date"] = context.get("_received_date", "")
            bill_data["agent_steps"] = context.get("_step_count", 0)
            bill_data["est_token_cost"] = round(context.get("_total_cost", 0.0), 6)
            bill_data.setdefault("status", "Pending Review")
            sheet_id = os.getenv("REVIEW_SHEET_ID", "")
            row = append_bill_row(sheet_id, bill_data)
            context["_bill_result"] = bill_data
            context["_wrote_sheet"] = True
            return json.dumps({"row_number": row, "status": "Pending Review"})

        elif tool_name == "flag_for_manual_review":
            from tools.sheet_tools import append_bill_row
            sheet_id = os.getenv("REVIEW_SHEET_ID", "")
            bill_data = {
                "client": context.get("_client_name", ""),
                "email_id": context.get("_email_id", ""),
                "received_date": context.get("_received_date", ""),
                "vendor_name": tool_input.get("eml_path", ""),
                "status": "Needs Manual Review",
                "error_notes": tool_input.get("reason", ""),
                "agent_steps": context.get("_step_count", 0),
                "est_token_cost": round(context.get("_total_cost", 0.0), 6),
            }
            row = append_bill_row(sheet_id, bill_data)
            context["_bill_result"] = bill_data
            context["_wrote_sheet"] = True
            return json.dumps({"row_number": row, "status": "Needs Manual Review"})

        else:
            return json.dumps({"error": f"Unknown tool: {tool_name}"})

    except Exception as e:
        logger.exception("Tool %s failed: %s", tool_name, e)
        return json.dumps({"error": str(e)})


def _classify_email_tool(tool_input: dict, context: dict) -> str:
    """Nested Haiku call to classify the email type."""
    from utils.token_logger import log_token_usage

    client = anthropic.Anthropic()
    prompt = f"""Classify this email to determine how to retrieve the bill.

Subject: {tool_input.get('subject', '')}
Sender: {tool_input.get('sender', '')}
Has PDF attachment: {tool_input.get('has_pdf_attachment', False)}
Body:
{tool_input.get('body', '')[:2000]}

Respond with JSON only:
{{
  "type": "attachment|link_no_auth|link_with_auth|not_a_bill",
  "link": "URL if applicable, else null",
  "confidence": "high|medium|low",
  "reasoning": "brief explanation"
}}

Rules:
- attachment: email has a PDF attached
- link_no_auth: email body contains a direct public link to a PDF or invoice page
- link_with_auth: email contains a link to a vendor portal that requires login
- not_a_bill: this email is not a bill or invoice
"""

    response = client.messages.create(
        model=CLASSIFICATION_MODEL,
        max_tokens=512,
        messages=[{"role": "user", "content": prompt}],
    )
    cost = log_token_usage(
        email_id=context.get("_email_id", "unknown"),
        step=context.get("_step_count", 0),
        model=CLASSIFICATION_MODEL,
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
    )
    context["_total_cost"] = context.get("_total_cost", 0.0) + cost

    text = response.content[0].text.strip()
    # Strip markdown code fences if present
    if text.startswith("```"):
        text = text.split("```")[1]
        if text.startswith("json"):
            text = text[4:]
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        parsed = {"type": "not_a_bill", "link": None, "confidence": "low",
                  "reasoning": f"Could not parse response: {text[:200]}"}
    context["_classification"] = parsed
    return json.dumps(parsed)


def _extract_bill_data_tool(tool_input: dict, context: dict) -> str:
    """Nested Sonnet call to extract structured bill data from PDF text."""
    from utils.token_logger import log_token_usage

    client = anthropic.Anthropic()
    prompt = f"""Extract structured bill data from this invoice text.

Email sender: {tool_input.get('sender', '')}
Email subject: {tool_input.get('subject', '')}

Invoice text:
{tool_input.get('text', '')[:7000]}

Respond with JSON only. Use null for any field you cannot find with confidence:
{{
  "vendor_name": "string or null",
  "invoice_number": "string or null",
  "bill_date": "YYYY-MM-DD or null",
  "due_date": "YYYY-MM-DD or null",
  "total_amount": "numeric string or null",
  "currency": "USD|GBP|EUR|etc or null",
  "line_items": [{{"description": "...", "amount": "..."}}],
  "confidence": "high|medium|low"
}}

CRITICAL: Never invent data. Only extract values explicitly present in the text.
"""

    response = client.messages.create(
        model=EXTRACTION_MODEL,
        max_tokens=1024,
        messages=[{"role": "user", "content": prompt}],
    )
    cost = log_token_usage(
        email_id=context.get("_email_id", "unknown"),
        step=context.get("_step_count", 0),
        model=EXTRACTION_MODEL,
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
    )
    context["_total_cost"] = context.get("_total_cost", 0.0) + cost

    text = response.content[0].text.strip()
    if text.startswith("```"):
        text = text.split("```")[1]
        if text.startswith("json"):
            text = text[4:]
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        parsed = {
            "vendor_name": None, "invoice_number": None,
            "bill_date": None, "due_date": None,
            "total_amount": None, "currency": None,
            "line_items": [], "confidence": "low",
        }
    return json.dumps(parsed)


# ---------------------------------------------------------------------------
# Core agent loop
# ---------------------------------------------------------------------------

def run_agent_on_eml(
    eml_path: str,
    client_config: dict,
    wrapper_email_id: str,
    received_date: str = "",
) -> dict:
    """
    Run the L2 agentic loop on a single .eml file.
    Max 10 tool calls. Returns result dict.
    """
    from utils.token_logger import log_token_usage

    context = {
        "_email_id": wrapper_email_id,
        "_client_name": client_config.get("name", ""),
        "_received_date": received_date,
        "_step_count": 0,
        "_total_cost": 0.0,
        "_wrote_sheet": False,
        "_bill_result": None,
    }

    client = anthropic.Anthropic()
    messages = [{"role": "user", "content": f"Process this bill email: {eml_path}"}]
    MAX_STEPS = 10

    logger.info("Starting agent on %s", eml_path)

    while context["_step_count"] < MAX_STEPS:
        response = client.messages.create(
            model=EXTRACTION_MODEL,
            tools=TOOL_DEFINITIONS,
            system=SYSTEM_PROMPT,
            messages=messages,
            max_tokens=1024,
        )

        cost = log_token_usage(
            email_id=wrapper_email_id,
            step=context["_step_count"],
            model=EXTRACTION_MODEL,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
        )
        context["_total_cost"] += cost

        logger.debug(
            "Step %d: stop_reason=%s content_blocks=%d",
            context["_step_count"],
            response.stop_reason,
            len(response.content),
        )

        if response.stop_reason == "end_turn":
            logger.info("Agent finished (end_turn) after %d steps", context["_step_count"])
            break

        if response.stop_reason == "tool_use":
            # Append assistant message
            messages.append({"role": "assistant", "content": response.content})

            # Execute all tool calls
            tool_results = []
            for block in response.content:
                if block.type != "tool_use":
                    continue

                logger.info("Executing tool: %s", block.name)
                context["_step_count"] += 1

                result_str = execute_tool(
                    block.name, block.input, client_config, context
                )

                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": result_str,
                })

                logger.debug("Tool %s result: %s", block.name, result_str[:200])

            messages.append({"role": "user", "content": tool_results})

        else:
            # Unexpected stop reason
            logger.warning("Unexpected stop_reason: %s", response.stop_reason)
            break

    if context["_step_count"] >= MAX_STEPS and not context["_wrote_sheet"]:
        logger.warning("Max steps reached for %s — flagging for manual review", eml_path)
        execute_tool(
            "flag_for_manual_review",
            {"eml_path": eml_path, "reason": "Max agent steps (10) reached without completion"},
            client_config,
            context,
        )

    return {
        "eml_path": eml_path,
        "steps_used": context["_step_count"],
        "total_cost": context["_total_cost"],
        "bill_result": context.get("_bill_result"),
    }


# ---------------------------------------------------------------------------
# Top-level orchestration
# ---------------------------------------------------------------------------

def run_once() -> None:
    """Main entry point for one processing run."""
    from utils.token_logger import check_daily_cap, get_daily_total_cost
    from tools.gmail_tools import (
        get_gmail_service,
        fetch_wrapper_emails,
        extract_email_metadata,
        download_eml_attachments,
        mark_as_processed,
    )
    from tools.eml_parser import parse_eml
    from tools.notification_tools import send_review_email, send_cap_alert_email
    from utils.preflight import is_wrapper_email, quick_bill_check

    logger.info("=" * 60)
    logger.info("Bill Agent run started: %s", datetime.utcnow().isoformat())

    # 1. Check daily spend cap
    if not check_daily_cap():
        daily_total = get_daily_total_cost()
        cap = float(os.getenv("DAILY_TOKEN_COST_CAP_USD", "1.00"))
        notify_email = os.getenv("NOTIFY_EMAIL", "")
        logger.warning("Daily cap exceeded ($%.4f / $%.2f). Sending alert.", daily_total, cap)
        if notify_email:
            try:
                send_cap_alert_email(notify_email, daily_total, cap)
            except Exception as e:
                logger.error("Failed to send cap alert: %s", e)
        return

    # 2. Load clients
    clients_path = Path("config/clients.json")
    if not clients_path.exists():
        logger.error("config/clients.json not found")
        return
    with open(clients_path) as f:
        clients_data = json.load(f)
    active_clients = [c for c in clients_data.get("clients", []) if c.get("active")]
    logger.info("Active clients: %d", len(active_clients))

    # 3. Gmail service
    service = get_gmail_service()

    notify_email = os.getenv("NOTIFY_EMAIL", "")
    pdf_output_dir = os.getenv("PDF_OUTPUT_DIR", "output/pdfs")
    processed_label = os.getenv("PROCESSED_LABEL", "BillAgent/Processed")
    sheet_id = os.getenv("REVIEW_SHEET_ID", "")
    sheet_url = f"https://docs.google.com/spreadsheets/d/{sheet_id}" if sheet_id else ""

    # 4. Process each client
    for client_cfg in active_clients:
        client_name = client_cfg.get("name", "Unknown")
        logger.info("Processing client: %s", client_name)

        wrapper_emails = fetch_wrapper_emails(service, client_cfg)
        all_bill_results = []

        for wrapper_email in wrapper_emails:
            meta = extract_email_metadata(wrapper_email)
            email_id = meta["id"]
            subject = meta["subject"]
            sender = meta["sender"]

            # Validate it's really a wrapper email
            if not is_wrapper_email(subject, sender, client_cfg):
                logger.info("Skipping non-wrapper email: %s", subject[:80])
                continue

            logger.info("Processing wrapper email: %s (id=%s)", subject[:60], email_id)

            eml_dir = Path(pdf_output_dir) / "emls" / email_id
            eml_paths = download_eml_attachments(service, wrapper_email, str(eml_dir))

            if not eml_paths:
                logger.warning("No .eml attachments found in email %s", email_id)

            for eml_path in eml_paths:
                try:
                    parsed = parse_eml(eml_path)
                    eml_subject = parsed.get("subject", "")
                    eml_body = parsed.get("body_text", "")[:500]

                    if not quick_bill_check(eml_subject, eml_body):
                        logger.info("Skipping non-bill .eml: %s", eml_path)
                        continue

                    result = run_agent_on_eml(
                        eml_path, client_cfg, email_id, meta.get("date", "")
                    )
                    all_bill_results.append(result)
                    logger.info(
                        "Processed %s: steps=%d cost=$%.4f",
                        eml_path,
                        result["steps_used"],
                        result["total_cost"],
                    )

                except Exception as e:
                    logger.exception("Error processing %s: %s", eml_path, e)
                    all_bill_results.append({
                        "eml_path": eml_path,
                        "steps_used": 0,
                        "total_cost": 0.0,
                        "bill_result": {"status": "Needs Manual Review", "error_notes": str(e)},
                    })

            # Mark wrapper email as processed
            try:
                mark_as_processed(service, email_id, processed_label)
            except Exception as e:
                logger.error("Failed to mark email %s as processed: %s", email_id, e)

        # 5. Send review email
        if all_bill_results and notify_email:
            bills_for_notify = [
                r["bill_result"] for r in all_bill_results if r.get("bill_result")
            ]
            if bills_for_notify:
                try:
                    send_review_email(notify_email, client_name, bills_for_notify, sheet_url)
                except Exception as e:
                    logger.error("Failed to send review email: %s", e)

        total_run_cost = sum(r.get("total_cost", 0) for r in all_bill_results)
        logger.info(
            "Client %s: processed %d .emls, total cost $%.4f",
            client_name,
            len(all_bill_results),
            total_run_cost,
        )

    logger.info("Bill Agent run complete: %s", datetime.utcnow().isoformat())
    logger.info("=" * 60)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Bill Agent MVP 1")
    parser.add_argument(
        "--schedule",
        action="store_true",
        help="Run on a schedule defined by POLL_INTERVAL_MINUTES",
    )
    args = parser.parse_args()

    interval = int(os.getenv("POLL_INTERVAL_MINUTES", "60"))

    if args.schedule:
        logger.info("Scheduled mode: running now, then every %d minutes", interval)
        run_once()
        schedule.every(interval).minutes.do(run_once)
        while True:
            schedule.run_pending()
            time.sleep(30)
    else:
        run_once()


if __name__ == "__main__":
    main()
