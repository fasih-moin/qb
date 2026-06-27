# ⚡ QuickBooks Dashboard

A Flask web app that connects to the QuickBooks Online API via OAuth 2.0 and exposes a dark-themed dashboard for managing customers, invoices, payments, accounts, vendors, and financial reports.

Built against the full 35-item checklist of QB API operations — auth, core CRUD, SyncToken handling, error recovery, rate-limit retries, and a live sandbox test suite.

---

## Features

| Category | What's included |
|---|---|
| **Auth** | OAuth 2.0 PKCE flow, token persistence across restarts, auto-refresh on expiry, 89-day background scheduler |
| **Customers** | List, create, query (IDS), find-or-create, duplicate detection |
| **Invoices** | List, create with line items, fetch by ID, void, record payment |
| **Payments** | List received payments |
| **Sales Receipts** | Create (no prior invoice needed) |
| **Accounts** | Chart of Accounts, create new account |
| **Vendors** | Supplier directory |
| **Reports** | Transaction List (#22), General Ledger (#23) for any date range |
| **Unpaid Invoices** | Query all open invoices with days-overdue calculation |
| **Error Handling** | BusinessValidationError, HTTP-200 Fault detection, stale SyncToken retry, rate-limit backoff, custom `QBAPIError` exception |
| **Sandbox Tests** | 15-test suite covering all core operations |
| **API Log** | Every request/response logged to `qb_api.log`, viewable in-app |

---

## Prerequisites

- Python 3.9+
- A [free Intuit Developer account](https://developer.intuit.com/)
- A sandbox app created in the Intuit Developer portal

---

## Intuit Developer Setup

1. Go to [developer.intuit.com](https://developer.intuit.com/) and sign in (or create an account).
2. Click **Dashboard → Create an app** and choose **QuickBooks Online and Payments**.
3. Under **Development → Keys & OAuth**, copy your **Client ID** and **Client Secret**.
4. Under **Redirect URIs**, add exactly:
   ```
   http://localhost:8000/callback
   ```
5. Leave the environment set to **Sandbox** for development.

---

## Installation

```bash
git clone https://github.com/your-username/qb-dashboard.git
cd qb-dashboard

python -m venv venv
source venv/bin/activate      # Windows: venv\Scripts\activate

pip install -r requirements.txt
```

---

## Configuration

Copy the example config and fill in your credentials:

```bash
cp config.example.py config.py
```

Edit `config.py`:

```python
CLIENT_ID     = "your_client_id_here"
CLIENT_SECRET = "your_client_secret_here"
REDIRECT_URI  = "http://localhost:8000/callback"   # must match portal exactly
ENVIRONMENT   = "sandbox"                          # or "production"
```

> **Never commit `config.py` to git.** It is listed in `.gitignore`.

---

## Running the App

```bash
python app.py
```

Open [http://localhost:8000](http://localhost:8000) and click **Connect to QuickBooks** to start the OAuth flow.

After authorizing, your tokens are saved to `tokens.json` and reused on restart — you only need to authorize once.

---

## OAuth Flow

```
Browser → GET /connect
       → Redirect to Intuit authorization page
       → User grants access
       → Intuit redirects to GET /callback?code=...&realmId=...
       → App exchanges code for access + refresh tokens
       → Tokens saved to tokens.json
       → Redirect to /
```

On every API request, `get_valid_token()` checks expiry and silently refreshes if needed. A background scheduler (APScheduler) also proactively refreshes every 89 days so the 100-day refresh-token window is never hit.

To manually force a refresh: `GET /refresh`  
To disconnect and clear stored tokens: `GET /disconnect`

---

## Project Structure

```
qb-dashboard/
├── app.py               # Flask app — all routes, helpers, scheduler
├── config.py            # Credentials (git-ignored)
├── config.example.py    # Template — safe to commit
├── requirements.txt     # Python dependencies
├── tokens.json          # Auto-generated on first auth (git-ignored)
├── qb_api.log           # Auto-generated API call log (git-ignored)
├── .gitignore
└── README.md
```

---

## Checklist Coverage

Items from the original 35-item build checklist and where they live:

| # | Feature | Location |
|---|---|---|
| 1 | Intuit Developer account & sandbox app | This README |
| 2 | Client ID / Secret / Redirect URI | `config.py` |
| 3 | OAuth 2.0 flow (`/connect`, `/callback`) | `app.py:connect`, `app.py:callback` |
| 4 | Exchange auth code for tokens | `app.py:callback` |
| 5 | Store tokens securely (`tokens.json`) | `app.py:_save_tokens` |
| 6 | Token refresh function | `app.py:refresh_access_token` |
| 7 | Background scheduler (89-day refresh) | `app.py:_scheduler` |
| 8 | Test auth — GET /companyinfo | `app.py:home` |
| 9 | Handle auth errors | `app.py:get_valid_token`, `parse_qb_response` |
| 10 | Auth flow documentation | This README |
| 11 | GET company info | `app.py:home` |
| 12 | POST create customer | `app.py:api_create_customer` |
| 13 | GET query customers (IDS) | `app.py:api_query_customers` |
| 14 | Find-or-create customer | `app.py:api_find_or_create_customer` |
| 15 | POST create invoice with line items | `app.py:api_create_invoice` |
| 16 | GET invoice by ID | `app.py:get_invoice_by_id` |
| 17 | POST record payment | `app.py:api_record_payment` |
| 18 | POST create SalesReceipt | `app.py:api_create_sales_receipt` |
| 19 | POST void invoice | `app.py:void_invoice` |
| 20 | GET Chart of Accounts | `app.py:get_accounts` |
| 21 | POST create account | `app.py:api_create_account` |
| 22 | GET Transaction List report | `app.py:reports_page` |
| 23 | GET General Ledger report | `app.py:reports_page` |
| 24 | Query unpaid invoices (Balance > 0) | `app.py:/unpaid` |
| 25 | Unpaid invoices with days overdue | `app.py:/unpaid` |
| 26 | SyncToken — fetch before every update | `app.py:get_sync_token` |
| 27 | GET-before-POST update helper | `app.py:qb_update` |
| 28 | Handle BusinessValidationError | `app.py:parse_qb_response`, `qb_post` |
| 29 | Handle HTTP 200 with Fault object | `app.py:parse_qb_response` |
| 30 | Retry on rate-limited requests | `app.py:qb_get`, `qb_post` |
| 31 | Log all API calls to file | `app.py:log_api_call` |
| 32 | Handle stale SyncToken | `app.py:qb_update` |
| 33 | Custom `QBAPIError` exception | `app.py:QBAPIError` |
| 34 | Duplicate customer detection | `app.py:api_create_customer` |
| 35 | Sandbox test suite | `app.py:/sandbox-tests` |

---

## Environment Variables (alternative to config.py)

If you prefer not to use `config.py`, you can set environment variables instead and update `config.py` to read from them:

```python
import os
CLIENT_ID     = os.environ["QB_CLIENT_ID"]
CLIENT_SECRET = os.environ["QB_CLIENT_SECRET"]
```

Then set them in your shell:

```bash
export QB_CLIENT_ID="your_client_id"
export QB_CLIENT_SECRET="your_client_secret"
```

---

## License

MIT
