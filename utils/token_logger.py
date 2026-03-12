"""
Token usage logging and daily spend cap enforcement.
"""

import csv
import logging
import os
from datetime import date, datetime
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

LOG_DIR = Path("logs")
TOKEN_LOG_FILE = LOG_DIR / "token_usage.csv"

CSV_COLUMNS = [
    "timestamp",
    "email_id",
    "step",
    "model",
    "input_tokens",
    "output_tokens",
    "est_cost_usd",
]

# Cost rates per 1k tokens (input, output)
MODEL_RATES = {
    # Haiku 4.5
    "claude-haiku-4-5-20251001": (0.00025, 0.00125),
    "claude-haiku-4-5": (0.00025, 0.00125),
    # Sonnet 4 (2025-05-14)
    "claude-sonnet-4-20250514": (0.003, 0.015),
    "claude-sonnet-4": (0.003, 0.015),
    # Fallback — treat unknown models as Sonnet pricing
}
DEFAULT_RATE = (0.003, 0.015)


def _calc_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    rate_in, rate_out = MODEL_RATES.get(model, DEFAULT_RATE)
    return (input_tokens / 1000) * rate_in + (output_tokens / 1000) * rate_out


def _ensure_log_file():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if not TOKEN_LOG_FILE.exists():
        with open(TOKEN_LOG_FILE, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
            writer.writeheader()


def log_token_usage(
    email_id: str,
    step: int,
    model: str,
    input_tokens: int,
    output_tokens: int,
) -> float:
    """Append one row to logs/token_usage.csv. Returns estimated cost."""
    _ensure_log_file()
    cost = _calc_cost(model, input_tokens, output_tokens)
    row = {
        "timestamp": datetime.utcnow().isoformat(),
        "email_id": email_id,
        "step": step,
        "model": model,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "est_cost_usd": round(cost, 6),
    }
    with open(TOKEN_LOG_FILE, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writerow(row)
    logger.debug("Token usage logged: %s", row)
    return cost


def get_daily_total_cost() -> float:
    """Sum est_cost_usd for today's date. Returns 0.0 if file missing."""
    if not TOKEN_LOG_FILE.exists():
        return 0.0
    today_str = date.today().isoformat()
    total = 0.0
    try:
        with open(TOKEN_LOG_FILE, newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                if row.get("timestamp", "").startswith(today_str):
                    try:
                        total += float(row.get("est_cost_usd", 0))
                    except (ValueError, TypeError):
                        pass
    except Exception as e:
        logger.warning("Could not read token log: %s", e)
    return total


def check_daily_cap() -> bool:
    """
    Returns True if today's spend is under the cap.
    Reads DAILY_TOKEN_COST_CAP_USD from env (default 1.00).
    """
    cap = float(os.getenv("DAILY_TOKEN_COST_CAP_USD", "1.00"))
    daily_total = get_daily_total_cost()
    under = daily_total < cap
    if not under:
        logger.warning(
            "Daily token cap exceeded: $%.4f spent, cap=$%.2f", daily_total, cap
        )
    else:
        logger.debug("Daily cap OK: $%.4f / $%.2f", daily_total, cap)
    return under
