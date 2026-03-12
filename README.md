# Bill Agent — MVP 1

Automated bill extraction from Gmail to Google Sheets review queue.
**MVP 1 scope: read, extract, review. No QuickBooks, no Drive upload, no approver workflow.**

---

## What This Does

1. Polls Gmail for a wrapper email (identified by sender + subject keyword)
2. Unpacks `.eml` file attachments from that wrapper email
3. For each `.eml`, runs an **L2 agentic loop** (Claude + tools, max 10 steps):
   - Reads the email content
   - Classifies the bill type (PDF attachment / public link / portal login)
   - Downloads or renders the PDF
   - Extracts structured bill data
4. Writes all extracted bills to a **Google Sheet** (Status = Pending Review)
5. Sends one **consolidated summary email** to the bookkeeper
6. Logs **token usage and cost** per run to CSV
7. Checks **daily token spend cap** before starting

---

## Architecture

```
Gmail Inbox
    |
    | (wrapper email: sender + subject match)
    v
[ Wrapper Email ]
    |
    | (download .eml attachments)
    v
[ .eml File ] x N
    |
    | quick_bill_check() -----> skip if not a bill
    v
[ L2 Agent Loop ] (claude-sonnet-4-20250514, max 10 steps)
    |
    +--[read_eml_content]
    +--[classify_email] ------> claude-haiku-4-5-20251001
    |
    +-- attachment ---------> [save_pdf_attachment]
    +-- link_no_auth -------> [fetch_url_as_pdf]      (Playwright)
    +-- link_with_auth -----> [fetch_portal_with_login] (Playwright + login)
    |
    +--[extract_pdf_text]   (pdfplumber)
    +--[extract_bill_data] --> claude-sonnet-4-20250514
    +--[write_to_review_sheet] or [flag_for_manual_review]
    |
    v
[ Google Sheet ]             [ logs/token_usage.csv ]
    |
    v
[ Bookkeeper Email Notification ]
```

### Two-Layer Processing

| Layer | Model | Purpose |
|-------|-------|---------|
| L1 (outer) | claude-sonnet-4-20250514 | Agentic reasoning loop — decides which tools to call |
| L2 (nested) | claude-haiku-4-5-20251001 | Fast email classification |
| L2 (nested) | claude-sonnet-4-20250514 | Accurate bill data extraction from PDF text |

---

## Setup

### 1. Google Cloud Console

1. Create a project at [console.cloud.google.com](https://console.cloud.google.com)
2. Enable **Gmail API** and **Google Sheets API**
3. Create **OAuth 2.0 credentials** (Desktop App type)
4. Download as `config/gmail_credentials.json`

### 2. Google Sheet

1. Create a new Google Sheet
2. Copy the Sheet ID from the URL:
   `https://docs.google.com/spreadsheets/d/YOUR_SHEET_ID/edit`
3. Set `REVIEW_SHEET_ID=YOUR_SHEET_ID` in `.env`

### 3. Configure `.env`

```bash
cp .env.template .env
# Edit .env with your values
```

| Variable | Description |
|----------|-------------|
| `ANTHROPIC_API_KEY` | From console.anthropic.com |
| `GMAIL_CLIENT_ID` | From Google Cloud Console |
| `GMAIL_CLIENT_SECRET` | From Google Cloud Console |
| `REVIEW_SHEET_ID` | Google Sheet ID |
| `NOTIFY_EMAIL` | Bookkeeper's email address |
| `DAILY_TOKEN_COST_CAP_USD` | Default: $1.00 |
| `POLL_INTERVAL_MINUTES` | Default: 60 (used with --schedule) |

### 4. Configure `config/clients.json`

Edit the template with your actual client details:

```json
{
  "clients": [{
    "name": "Your Client Name",
    "active": true,
    "wrapper_email": {
      "sender_email": "bills@youragency.com",
      "subject_keyword": "Monthly Bills"
    },
    "vendors": [{
      "name": "Vendor Name",
      "login_url": "https://portal.vendor.com/login",
      "username": "your_login",
      "password": "your_password",
      "username_selector": "#email",
      "password_selector": "#password",
      "submit_selector": "button[type=submit]",
      "download_selector": "#download-invoice",
      "wait_after_login_ms": 2000
    }]
  }]
}
```

**Finding CSS selectors:** Open the vendor portal in Chrome → right-click the
login field → Inspect → copy the CSS selector.

### 5. Install Dependencies

```bash
cd bill-agent
pip install -r requirements.txt
playwright install chromium
```

### 6. First-Run OAuth

The first `python agent.py` will open a browser for Gmail OAuth consent.
Token is saved to `config/gmail_token.json` for subsequent runs.

---

## Run Commands

```bash
# Run once manually
python agent.py

# Run on a schedule (uses POLL_INTERVAL_MINUTES from .env)
python agent.py --schedule
```

---

## Token Cost Estimates

| Operation | Model | Est. Cost per .eml |
|-----------|-------|-------------------|
| Email classification | Haiku 4.5 | ~$0.0001 |
| Bill extraction | Sonnet 4 | ~$0.005–$0.015 |
| Agent loop overhead | Sonnet 4 | ~$0.01–$0.03 |
| **Total per bill** | | **~$0.015–$0.05** |

With the default $1.00/day cap: ~20–60 bills per day.

Cost log: `logs/token_usage.csv`

---

## What MVP 2 Adds

- QuickBooks Online integration (auto-create bills)
- Google Drive PDF upload and linking
- Approver workflow (approve/reject from email)
- Multi-user access and role-based sheet permissions
- Duplicate invoice detection
- Vendor portal credential encryption
- Slack notifications
