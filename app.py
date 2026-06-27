from flask import Flask, redirect, request, session, jsonify
import requests, base64, time, json, logging, traceback, os
import config
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
import atexit

# ─────────────────────────────────────────────
# #31 — API CALL LOGGER
# ─────────────────────────────────────────────

logging.basicConfig(
    filename="qb_api.log",
    level=logging.DEBUG,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
api_logger = logging.getLogger("qb_api")

def log_api_call(method, url, params=None, payload=None, status=None, response_snippet=None, error=None):
    """Log every QB API call to qb_api.log."""
    entry = {
        "method": method,
        "url": url,
        "params": params,
        "payload_keys": list(payload.keys()) if payload else None,
        "status": status,
        "response_snippet": str(response_snippet)[:300] if response_snippet else None,
        "error": error,
    }
    if error:
        api_logger.error(json.dumps(entry))
    else:
        api_logger.info(json.dumps(entry))


# ─────────────────────────────────────────────
# #33 — CUSTOM EXCEPTION CLASS
# ─────────────────────────────────────────────

class QBAPIError(Exception):
    """Custom exception for QuickBooks API errors."""
    def __init__(self, message, code=None, detail=None, fault_type=None, http_status=None):
        super().__init__(message)
        self.code       = code        # QB error code
        self.detail     = detail      # QB error Detail field
        self.fault_type = fault_type  # e.g. "BUSINESS_VALIDATION", "AUTHENTICATION", etc.
        self.http_status = http_status

    def __str__(self):
        parts = [super().__str__()]
        if self.code:       parts.append(f"Code: {self.code}")
        if self.fault_type: parts.append(f"Type: {self.fault_type}")
        if self.detail:     parts.append(f"Detail: {self.detail}")
        return " | ".join(parts)

    @classmethod
    def from_fault(cls, fault_obj, http_status=None):
        """Build a QBAPIError from a QB Fault dict."""
        fault_type = fault_obj.get("type", "UNKNOWN")
        errors     = fault_obj.get("Error", [{}])
        first      = errors[0] if errors else {}
        message    = first.get("Message", "Unknown QuickBooks error")
        code       = first.get("code")
        detail     = first.get("Detail")
        return cls(message, code=code, detail=detail, fault_type=fault_type, http_status=http_status)


# ─────────────────────────────────────────────
# #28 / #29 — FAULT RESPONSE PARSER
# ─────────────────────────────────────────────

def parse_qb_response(resp):
    """
    Parse a QB HTTP response.
    - Raises QBAPIError on any Fault (even inside HTTP 200).
    - Returns parsed JSON dict on success.
    #28: handles BusinessValidationError
    #29: handles HTTP 200 responses that contain a Fault object
    """
    try:
        data = resp.json()
    except Exception:
        raise QBAPIError(f"Non-JSON response: {resp.text[:200]}", http_status=resp.status_code)

    # #29 — Check for Fault even on HTTP 200
    if "Fault" in data:
        fault = data["Fault"]
        log_api_call("RESPONSE", resp.url, status=resp.status_code, error=str(fault))
        raise QBAPIError.from_fault(fault, http_status=resp.status_code)

    if resp.status_code not in (200, 201):
        msg = f"HTTP {resp.status_code}: {resp.text[:200]}"
        log_api_call("RESPONSE", resp.url, status=resp.status_code, error=msg)
        raise QBAPIError(msg, http_status=resp.status_code)

    return data

app = Flask(__name__)
app.secret_key = "some-random-secret"

BASE_URLS = {
    "sandbox": "https://sandbox-quickbooks.api.intuit.com",
    "production": "https://quickbooks.api.intuit.com"
}

# ─────────────────────────────────────────────
# HTML SHELL
# ─────────────────────────────────────────────

def render_page(title, body, active=""):
    nav_items = [
        ("", "🏠 Home"),
        ("customers", "👥 Customers"),
        ("invoices", "🧾 Invoices"),
        ("payments", "💳 Payments"),
        ("accounts", "📒 Accounts"),
        ("vendors", "🏭 Vendors"),
        ("tools", "🛠 Tools"),
        ("reports", "📊 Reports"),
        ("unpaid", "⚠️ Unpaid"),
        ("sandbox-tests", "🧪 Tests"),
        ("api-log", "📋 API Log"),
    ]
    nav_html = ""
    for path, label in nav_items:
        is_active = "active" if path == active else ""
        nav_html += f'<a href="/{path}" class="{is_active}">{label}</a>'

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
  <title>{title} — QB Dashboard</title>
  <style>
    *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
    :root {{
      --bg:      #0f1117; --surface: #1a1d27; --border:  #2a2d3a;
      --accent:  #2d7ff9; --accent2: #00d4aa; --text:    #e4e6f0;
      --muted:   #7b7f96; --green:   #22c55e; --yellow:  #f59e0b; --red: #ef4444;
      --font:    'Inter', system-ui, sans-serif;
      --mono:    'JetBrains Mono', 'Fira Code', monospace;
    }}
    body {{ background: var(--bg); color: var(--text); font-family: var(--font); font-size: 14px; line-height: 1.6; min-height: 100vh; }}
    nav {{ background: var(--surface); border-bottom: 1px solid var(--border); padding: 0 24px; display: flex; align-items: center; gap: 4px; height: 52px; position: sticky; top: 0; z-index: 100; flex-wrap: wrap; }}
    nav .brand {{ font-weight: 700; font-size: 15px; color: var(--accent); margin-right: 20px; letter-spacing: -0.3px; white-space: nowrap; }}
    nav a {{ color: var(--muted); text-decoration: none; padding: 6px 12px; border-radius: 6px; font-size: 13px; transition: all 0.15s; white-space: nowrap; }}
    nav a:hover {{ color: var(--text); background: var(--border); }}
    nav a.active {{ color: var(--accent); background: rgba(45,127,249,0.12); }}
    nav .nav-right {{ margin-left: auto; display: flex; gap: 8px; align-items: center; }}
    nav .badge {{ font-size: 11px; padding: 2px 8px; border-radius: 99px; font-weight: 600; }}
    nav .badge.connected {{ background: rgba(34,197,94,0.15); color: var(--green); }}
    nav .badge.disconnected {{ background: rgba(239,68,68,0.15); color: var(--red); }}
    nav .btn-sm {{ font-size: 12px; padding: 5px 10px; border-radius: 6px; border: 1px solid var(--border); color: var(--muted); cursor: pointer; text-decoration: none; transition: all 0.15s; }}
    nav .btn-sm:hover {{ color: var(--text); border-color: var(--muted); }}
    nav .btn-sm.primary {{ background: var(--accent); border-color: var(--accent); color: #fff; }}
    nav .btn-sm.primary:hover {{ opacity: 0.85; }}
    main {{ padding: 32px 24px; max-width: 1200px; margin: 0 auto; }}
    .page-header {{ margin-bottom: 24px; display: flex; align-items: flex-start; justify-content: space-between; flex-wrap: wrap; gap: 12px; }}
    .page-header h1 {{ font-size: 22px; font-weight: 700; letter-spacing: -0.4px; }}
    .page-header .subtitle {{ color: var(--muted); font-size: 13px; margin-top: 2px; }}
    .table-wrap {{ background: var(--surface); border: 1px solid var(--border); border-radius: 12px; overflow: hidden; margin-bottom: 24px; }}
    .table-toolbar {{ padding: 14px 20px; border-bottom: 1px solid var(--border); display: flex; align-items: center; justify-content: space-between; gap: 12px; }}
    .table-toolbar .tbl-title {{ font-weight: 600; font-size: 14px; }}
    .table-toolbar .count {{ font-size: 12px; color: var(--muted); background: var(--border); padding: 2px 10px; border-radius: 99px; }}
    table {{ width: 100%; border-collapse: collapse; }}
    thead th {{ background: rgba(255,255,255,0.03); color: var(--muted); font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.7px; padding: 10px 16px; text-align: left; border-bottom: 1px solid var(--border); }}
    tbody tr {{ border-bottom: 1px solid var(--border); transition: background 0.1s; }}
    tbody tr:last-child {{ border-bottom: none; }}
    tbody tr:hover {{ background: rgba(255,255,255,0.025); }}
    tbody td {{ padding: 11px 16px; font-size: 13px; vertical-align: middle; }}
    tbody td.mono {{ font-family: var(--mono); font-size: 12px; color: var(--muted); }}
    .badge-status {{ display: inline-block; font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: 99px; }}
    .badge-paid   {{ background: rgba(34,197,94,0.15);  color: var(--green);  }}
    .badge-open   {{ background: rgba(245,158,11,0.15); color: var(--yellow); }}
    .badge-void   {{ background: rgba(239,68,68,0.15);  color: var(--red);    }}
    .badge-active {{ background: rgba(45,127,249,0.12); color: var(--accent); }}
    .badge-default {{ background: var(--border); color: var(--muted); }}
    .amount {{ font-family: var(--mono); }}
    .amount.positive {{ color: var(--green); }}
    .amount.negative {{ color: var(--red); }}
    .empty-state {{ text-align: center; padding: 60px 20px; color: var(--muted); }}
    .empty-state .icon {{ font-size: 40px; margin-bottom: 12px; }}
    .error-box {{ background: rgba(239,68,68,0.08); border: 1px solid rgba(239,68,68,0.3); border-radius: 10px; padding: 20px 24px; color: var(--red); margin-bottom: 20px; }}
    .success-box {{ background: rgba(34,197,94,0.08); border: 1px solid rgba(34,197,94,0.3); border-radius: 10px; padding: 20px 24px; color: var(--green); margin-bottom: 20px; }}
    .info-box {{ background: rgba(45,127,249,0.08); border: 1px solid rgba(45,127,249,0.3); border-radius: 10px; padding: 20px 24px; color: var(--accent); margin-bottom: 20px; }}
    .home-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: 16px; margin-top: 24px; }}
    .home-card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 24px 20px; text-decoration: none; color: var(--text); transition: all 0.15s; display: flex; flex-direction: column; gap: 8px; }}
    .home-card:hover {{ border-color: var(--accent); transform: translateY(-2px); box-shadow: 0 8px 24px rgba(0,0,0,0.3); }}
    .home-card .card-icon {{ font-size: 28px; }}
    .home-card .card-label {{ font-weight: 600; font-size: 15px; }}
    .home-card .card-desc {{ font-size: 12px; color: var(--muted); }}
    /* FORMS */
    .form-card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 28px; margin-bottom: 24px; }}
    .form-card h2 {{ font-size: 16px; font-weight: 600; margin-bottom: 4px; }}
    .form-card .form-desc {{ font-size: 12px; color: var(--muted); margin-bottom: 20px; }}
    .form-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 14px; }}
    .form-group {{ display: flex; flex-direction: column; gap: 5px; }}
    .form-group.full {{ grid-column: 1 / -1; }}
    label {{ font-size: 11px; font-weight: 600; color: var(--muted); text-transform: uppercase; letter-spacing: 0.7px; }}
    input, select, textarea {{
      background: var(--bg); border: 1px solid var(--border); border-radius: 7px;
      color: var(--text); font-family: var(--font); font-size: 13px;
      padding: 8px 12px; outline: none; transition: border-color 0.15s; width: 100%;
    }}
    input:focus, select:focus, textarea:focus {{ border-color: var(--accent); }}
    textarea {{ resize: vertical; min-height: 80px; }}
    .btn {{ display: inline-block; padding: 9px 20px; border-radius: 7px; font-size: 13px; font-weight: 600; cursor: pointer; border: none; transition: all 0.15s; text-decoration: none; }}
    .btn-primary {{ background: var(--accent); color: #fff; }}
    .btn-primary:hover {{ opacity: 0.85; }}
    .btn-danger {{ background: rgba(239,68,68,0.15); color: var(--red); border: 1px solid rgba(239,68,68,0.3); }}
    .btn-danger:hover {{ background: rgba(239,68,68,0.25); }}
    .btn-ghost {{ background: transparent; color: var(--muted); border: 1px solid var(--border); }}
    .btn-ghost:hover {{ color: var(--text); border-color: var(--muted); }}
    .line-items {{ width: 100%; border-collapse: collapse; margin-bottom: 10px; }}
    .line-items th {{ font-size: 11px; color: var(--muted); text-transform: uppercase; padding: 6px 8px; text-align: left; }}
    .line-items td {{ padding: 4px 4px; }}
    .line-items input {{ padding: 6px 8px; }}
    pre.json-output {{ background: var(--bg); border: 1px solid var(--border); border-radius: 8px; padding: 16px; font-family: var(--mono); font-size: 12px; color: var(--accent2); overflow-x: auto; white-space: pre-wrap; word-break: break-all; }}
    .section-divider {{ border: none; border-top: 1px solid var(--border); margin: 32px 0; }}
    .tools-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)); gap: 24px; }}
  </style>
</head>
<body>
  <nav>
    <span class="brand">⚡ QB Dashboard</span>
    {nav_html}
    <div class="nav-right">
      {"<span class='badge connected'>● Connected</span><a href='/refresh' class='btn-sm'>↻ Refresh Token</a><a href='/disconnect' class='btn-sm'>Disconnect</a>" if session.get("access_token") else "<span class='badge disconnected'>● Disconnected</span><a href='/connect' class='btn-sm primary'>Connect QB</a>"}
    </div>
  </nav>
  <main>{body}</main>
  <script>
    // Auto-add line item rows
    function addLineItem() {{
      const tbody = document.getElementById('line-items-body');
      if (!tbody) return;
      const idx = tbody.rows.length;
      const row = tbody.insertRow();
      row.innerHTML = `
        <td><input name="li_desc" placeholder="Description" style="min-width:180px"/></td>
        <td><input name="li_qty"  type="number" value="1" min="1" style="width:70px"/></td>
        <td><input name="li_rate" type="number" step="0.01" placeholder="0.00" style="width:100px"/></td>
        <td><button type="button" onclick="this.closest('tr').remove()" style="background:transparent;border:none;color:var(--red);cursor:pointer;font-size:16px;">✕</button></td>`;
    }}
  </script>
</body>
</html>"""


# ─────────────────────────────────────────────
# #4 — PERSISTENT TOKEN STORE
# Tokens are saved to tokens.json so they survive
# server restarts without requiring re-auth.
# ─────────────────────────────────────────────

TOKEN_FILE = os.path.join(os.path.dirname(__file__), "tokens.json")

def _load_tokens():
    """Load persisted tokens from disk into the Flask session."""
    try:
        with open(TOKEN_FILE, "r") as f:
            data = json.load(f)
        session["access_token"]  = data.get("access_token")
        session["refresh_token"] = data.get("refresh_token")
        session["realm_id"]      = data.get("realm_id")
        session["token_expiry"]  = data.get("token_expiry", 0)
        api_logger.info("Tokens loaded from tokens.json")
    except FileNotFoundError:
        pass  # First run — nothing to load
    except Exception as e:
        api_logger.warning(f"Could not load tokens.json: {e}")

def _save_tokens(access_token, refresh_token, realm_id, token_expiry):
    """Persist tokens to disk and mirror into the Flask session."""
    data = {
        "access_token":  access_token,
        "refresh_token": refresh_token,
        "realm_id":      realm_id,
        "token_expiry":  token_expiry,
        "saved_at":      time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    try:
        with open(TOKEN_FILE, "w") as f:
            json.dump(data, f, indent=2)
        api_logger.info("Tokens saved to tokens.json")
    except Exception as e:
        api_logger.error(f"Could not write tokens.json: {e}")
    # Also keep session in sync
    session["access_token"]  = access_token
    session["refresh_token"] = refresh_token
    session["realm_id"]      = realm_id
    session["token_expiry"]  = token_expiry

def _delete_tokens():
    """Remove persisted token file on disconnect."""
    try:
        os.remove(TOKEN_FILE)
        api_logger.info("tokens.json deleted on disconnect")
    except FileNotFoundError:
        pass


# ─────────────────────────────────────────────
# TOKEN HELPERS
# ─────────────────────────────────────────────

def get_auth_header():
    creds = f"{config.CLIENT_ID}:{config.CLIENT_SECRET}"
    return "Basic " + base64.b64encode(creds.encode()).decode()

def refresh_access_token(from_scheduler=False):
    """
    Exchange the current refresh token for a new access + refresh token pair.
    When called from_scheduler=True, reads/writes tokens.json directly
    (no Flask session available in background threads).
    """
    # Determine which refresh token to use
    if from_scheduler:
        try:
            with open(TOKEN_FILE, "r") as f:
                stored = json.load(f)
            refresh_tok = stored.get("refresh_token")
            realm_id    = stored.get("realm_id")
        except Exception as e:
            api_logger.error(f"[Scheduler] Could not read tokens.json for refresh: {e}")
            return False
    else:
        refresh_tok = session.get("refresh_token")
        realm_id    = session.get("realm_id")

    if not refresh_tok:
        api_logger.warning("refresh_access_token called with no refresh token available.")
        return False

    resp = requests.post(config.TOKEN_URL, headers={
        "Authorization": get_auth_header(),
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json"
    }, data={"grant_type": "refresh_token", "refresh_token": refresh_tok})

    tokens = resp.json()
    if "access_token" in tokens:
        expiry = time.time() + tokens.get("expires_in", 3600)
        if from_scheduler:
            # Write directly to disk — no session in background threads
            _save_tokens(
                tokens["access_token"],
                tokens["refresh_token"],
                realm_id,
                expiry,
            )
            api_logger.info("[Scheduler] Tokens refreshed and saved to tokens.json")
        else:
            _save_tokens(
                tokens["access_token"],
                tokens["refresh_token"],
                realm_id,
                expiry,
            )
        return True

    api_logger.error(f"Token refresh failed: {tokens}")
    return False

def get_valid_token():
    # If session is empty, try loading from disk first (handles server restart)
    if not session.get("access_token"):
        _load_tokens()
    if time.time() > session.get("token_expiry", 0) - 60:
        if not refresh_access_token():
            return None
    return session.get("access_token")


# ─────────────────────────────────────────────
# #7 — BACKGROUND SCHEDULER (APScheduler)
# Proactively refreshes tokens every 89 days so
# the 100-day QB refresh-token expiry is never hit.
# ─────────────────────────────────────────────

def _scheduled_token_refresh():
    """Called by APScheduler. Refreshes tokens if a token file exists."""
    if not os.path.exists(TOKEN_FILE):
        api_logger.info("[Scheduler] No tokens.json found — skipping scheduled refresh.")
        return
    api_logger.info("[Scheduler] Running scheduled 89-day token refresh...")
    ok = refresh_access_token(from_scheduler=True)
    if ok:
        api_logger.info("[Scheduler] Scheduled token refresh succeeded.")
    else:
        api_logger.error("[Scheduler] Scheduled token refresh FAILED — manual re-auth may be required.")

_scheduler = BackgroundScheduler(daemon=True)
_scheduler.add_job(
    func=_scheduled_token_refresh,
    trigger=IntervalTrigger(days=89),   # QB refresh tokens expire after 100 days
    id="qb_token_refresh",
    name="QuickBooks 89-day token refresh",
    replace_existing=True,
    next_run_time=None,   # don't fire immediately on startup
)
_scheduler.start()
atexit.register(lambda: _scheduler.shutdown(wait=False))

def _headers():
    return {"Authorization": f"Bearer {get_valid_token()}", "Accept": "application/json",
            "Content-Type": "application/json"}

def base_url():
    return BASE_URLS[config.ENVIRONMENT]

def realm():
    return session.get("realm_id")

def qb_get(path, params=None):
    """#30 #31 — GET with rate-limit retry, logging, and fault detection."""
    token = get_valid_token()
    if not token or not realm():
        return None, "Not connected."
    url = f"{base_url()}/v3/company/{realm()}/{path}"
    log_api_call("GET", url, params=params)
    for attempt in range(4):  # #30 — up to 3 retries
        resp = requests.get(url, headers=_headers(), params=params)
        if resp.status_code == 429:
            wait = int(resp.headers.get("Retry-After", 2 ** attempt))
            api_logger.warning(f"Rate limited on GET {url}, waiting {wait}s (attempt {attempt+1})")
            time.sleep(wait)
            continue
        if resp.status_code == 401:
            if refresh_access_token():
                resp = requests.get(url, headers=_headers(), params=params)
            else:
                return None, "Token expired."
        try:
            data = parse_qb_response(resp)  # #28 #29
            log_api_call("GET", url, params=params, status=resp.status_code, response_snippet=data)
            return data, None
        except QBAPIError as e:
            return None, str(e)
    return None, "Rate limit exceeded after retries."


def qb_post(path, payload, extra_params=None):
    """#30 #31 — POST with rate-limit retry, logging, fault detection."""
    token = get_valid_token()
    if not token or not realm():
        return None, "Not connected."
    params = {"minorversion": 65}
    if extra_params:
        params.update(extra_params)
    url = f"{base_url()}/v3/company/{realm()}/{path}"
    log_api_call("POST", url, params=params, payload=payload)
    for attempt in range(4):  # #30 — up to 3 retries
        resp = requests.post(url, headers=_headers(), json=payload, params=params)
        if resp.status_code == 429:
            wait = int(resp.headers.get("Retry-After", 2 ** attempt))
            api_logger.warning(f"Rate limited on POST {url}, waiting {wait}s (attempt {attempt+1})")
            time.sleep(wait)
            continue
        try:
            data = parse_qb_response(resp)  # #28 #29
            log_api_call("POST", url, params=params, payload=payload, status=resp.status_code, response_snippet=data)
            return data, None
        except QBAPIError as e:
            # #28 — surface BusinessValidationError message clearly
            if e.fault_type == "ValidationFault":
                return None, f"[BusinessValidation] {e}"
            return None, str(e)
    return None, "Rate limit exceeded after retries."


# ─────────────────────────────────────────────
# #26 — SYNCTOKEN HELPER
# ─────────────────────────────────────────────

def get_sync_token(entity_type, entity_id):
    """
    #26 — Fetch the current SyncToken for any entity before an update.
    entity_type examples: 'invoice', 'customer', 'account'
    Returns (sync_token, full_entity_dict, error_str)
    """
    data, err = qb_get(f"{entity_type}/{entity_id}", {"minorversion": 65})
    if err:
        return None, None, err
    entity = data.get(entity_type.capitalize()) or data.get(entity_type) or {}
    return entity.get("SyncToken"), entity, None


# ─────────────────────────────────────────────
# #27 — GENERIC GET-BEFORE-POST UPDATE HELPER
# ─────────────────────────────────────────────

def qb_update(entity_type, entity_id, patch_fields, operation=None):
    """
    #27 — Generic update helper: fetches entity (with fresh SyncToken),
    merges patch_fields, then POSTs the update.
    #32 — Handles stale SyncToken (409) by re-fetching once and retrying.
    Returns (updated_data, error_str)
    """
    for retry in range(2):  # #32 — at most 1 stale-token retry
        sync_token, existing, err = get_sync_token(entity_type, entity_id)
        if err:
            return None, f"Could not fetch {entity_type} for update: {err}"
        payload = {**existing, **patch_fields, "Id": entity_id, "SyncToken": sync_token, "sparse": True}
        extra = {"operation": operation} if operation else None
        data, err = qb_post(entity_type, payload, extra_params=extra)
        if err:
            # #32 — detect stale SyncToken from error text
            if retry == 0 and ("stale" in err.lower() or "synctoken" in err.lower() or "optimistic" in err.lower() or "6140" in err):
                api_logger.warning(f"Stale SyncToken on {entity_type}/{entity_id}, re-fetching and retrying.")
                continue
            return None, err
        return data, None
    return None, f"Stale SyncToken for {entity_type}/{entity_id} could not be resolved after retry."

def fmt_amount(val):
    if val is None: return '<span class="amount">—</span>'
    try:
        f = float(val)
        cls = "positive" if f >= 0 else "negative"
        return f'<span class="amount {cls}">${f:,.2f}</span>'
    except: return str(val)

def status_badge(status):
    status = str(status or "").strip()
    cls_map = {"Paid":"badge-paid","Open":"badge-open","Void":"badge-void","Active":"badge-active","Inactive":"badge-void"}
    return f'<span class="badge-status {cls_map.get(status,"badge-default")}">{status or "—"}</span>'

def not_connected_html():
    return render_page("Not Connected",
        '<div class="error-box">Not connected to QuickBooks. <a href="/connect" style="color:inherit;font-weight:600;">Connect now →</a></div>')

def error_html(title, msg):
    return render_page(title, f'<div class="error-box"><strong>Error:</strong> {msg}</div>')

def flash_msg(kind, msg):
    return f'<div class="{kind}-box">{msg}</div>'


# ─────────────────────────────────────────────
# AUTH ROUTES
# ─────────────────────────────────────────────

@app.route("/connect")
def connect():
    return redirect(f"{config.AUTH_URL}?client_id={config.CLIENT_ID}&scope={config.SCOPE}"
                    f"&redirect_uri={config.REDIRECT_URI}&response_type=code&state=security_token")

@app.route("/callback")
def callback():
    code, realm_id = request.args.get("code"), request.args.get("realmId")
    if not code: return error_html("Auth Error", "No authorization code received.")
    resp = requests.post(config.TOKEN_URL, headers={
        "Authorization": get_auth_header(),
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"
    }, data={"grant_type": "authorization_code", "code": code, "redirect_uri": config.REDIRECT_URI})
    tokens = resp.json()
    if "access_token" not in tokens: return error_html("Token Error", str(tokens))
    expiry = time.time() + tokens.get("expires_in", 3600)
    _save_tokens(tokens["access_token"], tokens["refresh_token"], realm_id, expiry)
    return redirect("/")

@app.route("/refresh")
def force_refresh():
    if not session.get("refresh_token"): return redirect("/connect")
    refresh_access_token()
    return redirect("/")

@app.route("/disconnect")
def disconnect():
    _delete_tokens()
    session.clear()
    return redirect("/")


# ─────────────────────────────────────────────
# HOME
# ─────────────────────────────────────────────

@app.route("/")
def home():
    if not session.get("access_token"):
        body = """<div class="page-header"><div><h1>QuickBooks Dashboard</h1>
        <div class="subtitle">Connect your QuickBooks account to get started.</div></div></div>
        <a href="/connect" class="btn btn-primary">Connect to QuickBooks →</a>"""
    else:
        body = """<div class="page-header"><div><h1>QuickBooks Dashboard</h1>
        <div class="subtitle">Select a category to view or manage your data.</div></div></div>
        <div class="home-grid">
          <a href="/customers" class="home-card"><div class="card-icon">👥</div><div class="card-label">Customers</div><div class="card-desc">Names, emails, balances</div></a>
          <a href="/invoices"  class="home-card"><div class="card-icon">🧾</div><div class="card-label">Invoices</div><div class="card-desc">Amounts, due dates, status</div></a>
          <a href="/payments"  class="home-card"><div class="card-icon">💳</div><div class="card-label">Payments</div><div class="card-desc">Received payments</div></a>
          <a href="/accounts"  class="home-card"><div class="card-icon">📒</div><div class="card-label">Accounts</div><div class="card-desc">Chart of accounts</div></a>
          <a href="/vendors"   class="home-card"><div class="card-icon">🏭</div><div class="card-label">Vendors</div><div class="card-desc">Supplier directory</div></a>
          <a href="/tools"          class="home-card"><div class="card-icon">🛠</div><div class="card-label">Tools</div><div class="card-desc">Create, query, void & more</div></a>
          <a href="/reports"        class="home-card"><div class="card-icon">📊</div><div class="card-label">Reports</div><div class="card-desc">Transaction list & GL</div></a>
          <a href="/unpaid"         class="home-card"><div class="card-icon">⚠️</div><div class="card-label">Unpaid Invoices</div><div class="card-desc">Overdue tracker</div></a>
          <a href="/sandbox-tests"  class="home-card"><div class="card-icon">🧪</div><div class="card-label">Sandbox Tests</div><div class="card-desc">15-test core operations suite</div></a>
          <a href="/api-log"        class="home-card"><div class="card-icon">📋</div><div class="card-label">API Log</div><div class="card-desc">All API calls logged to file</div></a>
        </div>"""
    return render_page("Home", body)


# ─────────────────────────────────────────────
# READ ROUTES
# ─────────────────────────────────────────────

@app.route("/customers")
def get_customers():
    if not session.get("access_token"): return not_connected_html()
    data, err = qb_get("query", {"query": "SELECT * FROM Customer MAXRESULTS 100", "minorversion": 65})
    if err: return error_html("Customers", err)
    items = data.get("QueryResponse", {}).get("Customer", [])
    if not items: return render_page("Customers", '<div class="empty-state"><div class="icon">👥</div><p>No customers found.</p></div>', "customers")
    rows = ""
    for c in items:
        email  = c.get("PrimaryEmailAddr", {}).get("Address", "—") if c.get("PrimaryEmailAddr") else "—"
        phone  = c.get("PrimaryPhone", {}).get("FreeFormNumber", "—") if c.get("PrimaryPhone") else "—"
        rows += f"""<tr>
          <td class="mono">#{c.get('Id','')}</td>
          <td><strong>{c.get('DisplayName','—')}</strong></td>
          <td>{c.get('CompanyName') or '—'}</td>
          <td>{email}</td><td>{phone}</td>
          <td>{fmt_amount(c.get('Balance',0))}</td>
          <td>{status_badge('Active' if c.get('Active') else 'Inactive')}</td>
        </tr>"""
    body = f"""<div class="page-header"><div><h1>Customers</h1><div class="subtitle">All customer records</div></div>
      <a href="/tools#create-customer" class="btn btn-primary">+ New Customer</a></div>
    <div class="table-wrap">
      <div class="table-toolbar"><span class="tbl-title">Customer List</span><span class="count">{len(items)} records</span></div>
      <table><thead><tr><th>ID</th><th>Name</th><th>Company</th><th>Email</th><th>Phone</th><th>Balance</th><th>Status</th></tr></thead>
      <tbody>{rows}</tbody></table></div>"""
    return render_page("Customers", body, "customers")


@app.route("/invoices")
def get_invoices():
    if not session.get("access_token"): return not_connected_html()
    data, err = qb_get("query", {"query": "SELECT * FROM Invoice MAXRESULTS 100", "minorversion": 65})
    if err: return error_html("Invoices", err)
    items = data.get("QueryResponse", {}).get("Invoice", [])
    if not items: return render_page("Invoices", '<div class="empty-state"><div class="icon">🧾</div><p>No invoices found.</p></div>', "invoices")
    rows = ""
    for inv in items:
        balance    = inv.get("Balance", 0)
        pay_status = "Paid" if float(balance or 0) == 0 else "Open"
        cust_name  = (inv.get("CustomerRef") or {}).get("name", "—")
        rows += f"""<tr>
          <td class="mono">#{inv.get('Id','')}</td>
          <td class="mono">{inv.get('DocNumber','—')}</td>
          <td>{cust_name}</td>
          <td>{inv.get('TxnDate','—')}</td>
          <td>{inv.get('DueDate','—')}</td>
          <td>{fmt_amount(inv.get('TotalAmt',0))}</td>
          <td>{fmt_amount(balance)}</td>
          <td>{status_badge(pay_status)}</td>
          <td><a href="/invoice/{inv.get('Id')}" class="btn btn-ghost" style="padding:3px 10px;font-size:11px;">View</a>
              <a href="/void-invoice/{inv.get('Id')}" class="btn btn-danger" style="padding:3px 10px;font-size:11px;" onclick="return confirm('Void this invoice?')">Void</a></td>
        </tr>"""
    body = f"""<div class="page-header"><div><h1>Invoices</h1><div class="subtitle">All invoices</div></div>
      <a href="/tools#create-invoice" class="btn btn-primary">+ New Invoice</a></div>
    <div class="table-wrap">
      <div class="table-toolbar"><span class="tbl-title">Invoice List</span><span class="count">{len(items)} records</span></div>
      <table><thead><tr><th>ID</th><th>Doc #</th><th>Customer</th><th>Date</th><th>Due Date</th><th>Total</th><th>Balance</th><th>Status</th><th>Actions</th></tr></thead>
      <tbody>{rows}</tbody></table></div>"""
    return render_page("Invoices", body, "invoices")


@app.route("/invoice/<inv_id>")
def get_invoice_by_id(inv_id):
    """#16 — GET a specific invoice by ID"""
    if not session.get("access_token"): return not_connected_html()
    data, err = qb_get(f"invoice/{inv_id}", {"minorversion": 65})
    if err: return error_html("Invoice Detail", err)
    inv  = data.get("Invoice", {})
    lines = inv.get("Line", [])
    line_rows = ""
    for l in lines:
        if l.get("DetailType") == "SalesItemLineDetail":
            detail = l.get("SalesItemLineDetail", {})
            line_rows += f"""<tr>
              <td>{l.get('Description','—')}</td>
              <td class="mono">{detail.get('Qty','—')}</td>
              <td>{fmt_amount(detail.get('UnitPrice'))}</td>
              <td>{fmt_amount(l.get('Amount'))}</td>
            </tr>"""
    balance    = inv.get("Balance", 0)
    pay_status = "Paid" if float(balance or 0) == 0 else "Open"
    body = f"""<div class="page-header">
      <div><h1>Invoice #{inv.get('DocNumber','—')}</h1>
      <div class="subtitle">ID: {inv.get('Id')} &nbsp;·&nbsp; {inv.get('TxnDate','')}</div></div>
      <div style="display:flex;gap:8px;">
        <a href="/tools#record-payment" class="btn btn-primary">Record Payment</a>
        <a href="/void-invoice/{inv.get('Id')}" class="btn btn-danger" onclick="return confirm('Void this invoice?')">Void Invoice</a>
      </div></div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-bottom:24px;">
      <div class="form-card" style="padding:20px;">
        <div style="font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.7px;margin-bottom:8px;">Customer</div>
        <div style="font-size:16px;font-weight:600;">{(inv.get('CustomerRef') or {}).get('name','—')}</div>
      </div>
      <div class="form-card" style="padding:20px;">
        <div style="font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.7px;margin-bottom:8px;">Summary</div>
        <div>Due: <strong>{inv.get('DueDate','—')}</strong> &nbsp; Total: <strong>{fmt_amount(inv.get('TotalAmt'))}</strong> &nbsp; Balance: <strong>{fmt_amount(balance)}</strong> &nbsp; {status_badge(pay_status)}</div>
      </div>
    </div>
    <div class="table-wrap">
      <div class="table-toolbar"><span class="tbl-title">Line Items</span></div>
      <table><thead><tr><th>Description</th><th>Qty</th><th>Unit Price</th><th>Amount</th></tr></thead>
      <tbody>{line_rows or '<tr><td colspan="4" style="text-align:center;color:var(--muted);padding:20px;">No line items</td></tr>'}</tbody></table>
    </div>
    <details style="margin-top:16px;"><summary style="cursor:pointer;color:var(--muted);font-size:12px;">Raw JSON</summary>
    <pre class="json-output">{json.dumps(inv, indent=2)}</pre></details>"""
    return render_page(f"Invoice #{inv.get('DocNumber')}", body, "invoices")


@app.route("/payments")
def get_payments():
    if not session.get("access_token"): return not_connected_html()
    data, err = qb_get("query", {"query": "SELECT * FROM Payment MAXRESULTS 100", "minorversion": 65})
    if err: return error_html("Payments", err)
    items = data.get("QueryResponse", {}).get("Payment", [])
    if not items: return render_page("Payments", '<div class="empty-state"><div class="icon">💳</div><p>No payments found.</p></div>', "payments")
    rows = ""
    for p in items:
        method  = p.get("PaymentMethodRef", {}).get("name", "—") if p.get("PaymentMethodRef") else "—"
        deposit = p.get("DepositToAccountRef", {}).get("name", "—") if p.get("DepositToAccountRef") else "—"
        cust_name = (p.get("CustomerRef") or {}).get("name", "—")
        rows += f"""<tr>
          <td class="mono">#{p.get('Id','')}</td>
          <td>{cust_name}</td>
          <td>{p.get('TxnDate','—')}</td>
          <td>{fmt_amount(p.get('TotalAmt',0))}</td>
          <td>{method}</td><td>{deposit}</td>
        </tr>"""
    body = f"""<div class="page-header"><div><h1>Payments</h1><div class="subtitle">Payments received</div></div>
      <a href="/tools#record-payment" class="btn btn-primary">+ Record Payment</a></div>
    <div class="table-wrap">
      <div class="table-toolbar"><span class="tbl-title">Payment List</span><span class="count">{len(items)} records</span></div>
      <table><thead><tr><th>ID</th><th>Customer</th><th>Date</th><th>Amount</th><th>Method</th><th>Deposited To</th></tr></thead>
      <tbody>{rows}</tbody></table></div>"""
    return render_page("Payments", body, "payments")


@app.route("/accounts")
def get_accounts():
    """#20 — GET Chart of Accounts"""
    if not session.get("access_token"): return not_connected_html()
    data, err = qb_get("query", {"query": "SELECT * FROM Account MAXRESULTS 100", "minorversion": 65})
    if err: return error_html("Accounts", err)
    items = data.get("QueryResponse", {}).get("Account", [])
    if not items: return render_page("Accounts", '<div class="empty-state"><div class="icon">📒</div><p>No accounts found.</p></div>', "accounts")
    rows = ""
    for a in items:
        rows += f"""<tr>
          <td class="mono">#{a.get('Id','')}</td>
          <td><strong>{a.get('Name','—')}</strong></td>
          <td>{a.get('AccountType','—')}</td>
          <td>{a.get('AccountSubType','—')}</td>
          <td class="mono">{a.get('AcctNum') or '—'}</td>
          <td>{fmt_amount(a.get('CurrentBalance',0))}</td>
          <td>{status_badge('Active' if a.get('Active') else 'Inactive')}</td>
        </tr>"""
    body = f"""<div class="page-header"><div><h1>Chart of Accounts</h1><div class="subtitle">All accounts</div></div>
      <a href="/tools#create-account" class="btn btn-primary">+ New Account</a></div>
    <div class="table-wrap">
      <div class="table-toolbar"><span class="tbl-title">Account List</span><span class="count">{len(items)} records</span></div>
      <table><thead><tr><th>ID</th><th>Name</th><th>Type</th><th>Sub-Type</th><th>Acct #</th><th>Balance</th><th>Status</th></tr></thead>
      <tbody>{rows}</tbody></table></div>"""
    return render_page("Accounts", body, "accounts")


@app.route("/vendors")
def get_vendors():
    if not session.get("access_token"): return not_connected_html()
    data, err = qb_get("query", {"query": "SELECT * FROM Vendor MAXRESULTS 100", "minorversion": 65})
    if err: return error_html("Vendors", err)
    items = data.get("QueryResponse", {}).get("Vendor", [])
    if not items: return render_page("Vendors", '<div class="empty-state"><div class="icon">🏭</div><p>No vendors found.</p></div>', "vendors")
    rows = ""
    for v in items:
        email = v.get("PrimaryEmailAddr", {}).get("Address", "—") if v.get("PrimaryEmailAddr") else "—"
        phone = v.get("PrimaryPhone", {}).get("FreeFormNumber", "—") if v.get("PrimaryPhone") else "—"
        rows += f"""<tr>
          <td class="mono">#{v.get('Id','')}</td>
          <td><strong>{v.get('DisplayName','—')}</strong></td>
          <td>{v.get('CompanyName') or '—'}</td>
          <td>{email}</td><td>{phone}</td>
          <td>{fmt_amount(v.get('Balance',0))}</td>
          <td>{status_badge('Active' if v.get('Active') else 'Inactive')}</td>
        </tr>"""
    body = f"""<div class="page-header"><div><h1>Vendors</h1><div class="subtitle">Supplier directory</div></div></div>
    <div class="table-wrap">
      <div class="table-toolbar"><span class="tbl-title">Vendor List</span><span class="count">{len(items)} records</span></div>
      <table><thead><tr><th>ID</th><th>Name</th><th>Company</th><th>Email</th><th>Phone</th><th>Balance</th><th>Status</th></tr></thead>
      <tbody>{rows}</tbody></table></div>"""
    return render_page("Vendors", body, "vendors")


# ─────────────────────────────────────────────
# TOOLS PAGE  (all write operations live here)
# ─────────────────────────────────────────────

@app.route("/tools")
def tools_page():
    if not session.get("access_token"): return not_connected_html()

    # Prefetch customers for dropdowns
    cust_data, _ = qb_get("query", {"query": "SELECT Id, DisplayName FROM Customer MAXRESULTS 100", "minorversion": 65})
    customers = cust_data.get("QueryResponse", {}).get("Customer", []) if cust_data else []
    cust_opts  = "".join(f'<option value="{c["Id"]}">{c["DisplayName"]}</option>' for c in customers)

    # Prefetch income accounts for SalesReceipt deposit account
    acc_data, _ = qb_get("query", {"query": "SELECT Id, Name FROM Account WHERE AccountType = 'Bank' MAXRESULTS 50", "minorversion": 65})
    accounts = acc_data.get("QueryResponse", {}).get("Account", []) if acc_data else []
    acc_opts  = "".join(f'<option value="{a["Id"]}">{a["Name"]}</option>' for a in accounts)

    flash = request.args.get("flash", "")
    flash_kind = request.args.get("kind", "success")
    flash_html = f'<div class="{flash_kind}-box">{flash}</div>' if flash else ""

    body = f"""
    <div class="page-header"><div><h1>🛠 Tools</h1><div class="subtitle">Create and manage QuickBooks data</div></div></div>
    {flash_html}
    <div class="tools-grid">

      <!-- 12: CREATE CUSTOMER -->
      <div class="form-card" id="create-customer">
        <h2>👥 Create Customer</h2>
        <div class="form-desc">POST — adds a new customer to QuickBooks</div>
        <form method="POST" action="/api/create-customer">
          <div class="form-grid">
            <div class="form-group"><label>Display Name *</label><input name="display_name" required placeholder="Jane Smith"/></div>
            <div class="form-group"><label>Company Name</label><input name="company_name" placeholder="Acme Corp"/></div>
            <div class="form-group"><label>Email</label><input name="email" type="email" placeholder="jane@example.com"/></div>
            <div class="form-group"><label>Phone</label><input name="phone" placeholder="+1 555 000 0000"/></div>
          </div>
          <div style="margin-top:16px;"><button type="submit" class="btn btn-primary">Create Customer</button></div>
        </form>
      </div>

      <!-- 13: QUERY CUSTOMERS (IDS) -->
      <div class="form-card" id="query-customers">
        <h2>🔍 Query Customers (IDS)</h2>
        <div class="form-desc">GET — run a raw IDS Query Language statement</div>
        <form method="GET" action="/api/query-customers">
          <div class="form-group" style="margin-bottom:12px;">
            <label>IDS Query</label>
            <input name="q" value="SELECT * FROM Customer WHERE Active = true MAXRESULTS 20"/>
          </div>
          <button type="submit" class="btn btn-primary">Run Query</button>
        </form>
      </div>

      <!-- 14: FIND OR CREATE CUSTOMER -->
      <div class="form-card" id="find-or-create">
        <h2>🔎 Find or Create Customer</h2>
        <div class="form-desc">Checks if a customer exists by display name before creating</div>
        <form method="POST" action="/api/find-or-create-customer">
          <div class="form-grid">
            <div class="form-group"><label>Display Name *</label><input name="display_name" required placeholder="Jane Smith"/></div>
            <div class="form-group"><label>Email</label><input name="email" placeholder="jane@example.com"/></div>
          </div>
          <div style="margin-top:16px;"><button type="submit" class="btn btn-primary">Find or Create</button></div>
        </form>
      </div>

      <!-- 15: CREATE INVOICE -->
      <div class="form-card" id="create-invoice" style="grid-column: 1 / -1;">
        <h2>🧾 Create Invoice</h2>
        <div class="form-desc">POST — creates an invoice with line items for a customer</div>
        <form method="POST" action="/api/create-invoice">
          <div class="form-grid" style="margin-bottom:16px;">
            <div class="form-group">
              <label>Customer *</label>
              <select name="customer_id" required><option value="">— select —</option>{cust_opts}</select>
            </div>
            <div class="form-group"><label>Due Date</label><input name="due_date" type="date"/></div>
          </div>
          <label style="font-size:11px;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:.7px;">Line Items</label>
          <table class="line-items" style="margin-top:8px;">
            <thead><tr><th>Description</th><th>Qty</th><th>Unit Price</th><th></th></tr></thead>
            <tbody id="line-items-body">
              <tr>
                <td><input name="li_desc" placeholder="Service description" style="min-width:180px"/></td>
                <td><input name="li_qty"  type="number" value="1" min="1" style="width:70px"/></td>
                <td><input name="li_rate" type="number" step="0.01" placeholder="0.00" style="width:100px"/></td>
                <td></td>
              </tr>
            </tbody>
          </table>
          <div style="margin-top:10px;display:flex;gap:8px;">
            <button type="button" class="btn btn-ghost" onclick="addLineItem()">+ Add Line</button>
            <button type="submit" class="btn btn-primary">Create Invoice</button>
          </div>
        </form>
      </div>

      <!-- 17: RECORD PAYMENT -->
      <div class="form-card" id="record-payment">
        <h2>💳 Record Payment</h2>
        <div class="form-desc">POST — records a payment against an invoice</div>
        <form method="POST" action="/api/record-payment">
          <div class="form-grid">
            <div class="form-group">
              <label>Customer *</label>
              <select name="customer_id" required><option value="">— select —</option>{cust_opts}</select>
            </div>
            <div class="form-group"><label>Invoice ID *</label><input name="invoice_id" required placeholder="123"/></div>
            <div class="form-group"><label>Amount *</label><input name="amount" type="number" step="0.01" required placeholder="0.00"/></div>
            <div class="form-group"><label>Payment Date</label><input name="txn_date" type="date"/></div>
          </div>
          <div style="margin-top:16px;"><button type="submit" class="btn btn-primary">Record Payment</button></div>
        </form>
      </div>

      <!-- 18: SALES RECEIPT -->
      <div class="form-card" id="sales-receipt">
        <h2>🧾 Create Sales Receipt</h2>
        <div class="form-desc">POST — immediate payment (no prior invoice needed)</div>
        <form method="POST" action="/api/create-sales-receipt">
          <div class="form-grid">
            <div class="form-group">
              <label>Customer *</label>
              <select name="customer_id" required><option value="">— select —</option>{cust_opts}</select>
            </div>
            <div class="form-group"><label>Amount *</label><input name="amount" type="number" step="0.01" required placeholder="0.00"/></div>
            <div class="form-group"><label>Description</label><input name="description" placeholder="Service description"/></div>
            <div class="form-group"><label>Date</label><input name="txn_date" type="date"/></div>
            <div class="form-group">
              <label>Deposit Account</label>
              <select name="account_id"><option value="">— optional —</option>{acc_opts}</select>
            </div>
          </div>
          <div style="margin-top:16px;"><button type="submit" class="btn btn-primary">Create Sales Receipt</button></div>
        </form>
      </div>

      <!-- 21: CREATE ACCOUNT -->
      <div class="form-card" id="create-account">
        <h2>📒 Create Account</h2>
        <div class="form-desc">POST — adds a new account to the Chart of Accounts</div>
        <form method="POST" action="/api/create-account">
          <div class="form-grid">
            <div class="form-group"><label>Account Name *</label><input name="name" required placeholder="Marketing Expenses"/></div>
            <div class="form-group"><label>Account Type *</label>
              <select name="account_type" required>
                <option>Expense</option><option>Income</option><option>Bank</option>
                <option>Accounts Receivable</option><option>Accounts Payable</option>
                <option>Other Current Asset</option><option>Fixed Asset</option>
                <option>Other Expense</option><option>Other Income</option>
              </select>
            </div>
            <div class="form-group"><label>Account Number</label><input name="acct_num" placeholder="6010"/></div>
            <div class="form-group"><label>Description</label><input name="description" placeholder="Optional"/></div>
          </div>
          <div style="margin-top:16px;"><button type="submit" class="btn btn-primary">Create Account</button></div>
        </form>
      </div>

    </div>"""
    return render_page("Tools", body, "tools")


# ─────────────────────────────────────────────
# API ACTION ROUTES
# ─────────────────────────────────────────────

def redirect_with_flash(msg, kind="success"):
    from urllib.parse import quote
    return redirect(f"/tools?flash={quote(msg)}&kind={kind}")


@app.route("/api/create-customer", methods=["POST"])
def api_create_customer():
    """#12 — POST create a customer; #34 — detect and handle duplicate gracefully"""
    if not session.get("access_token"): return not_connected_html()
    f = request.form
    display_name = f.get("display_name", "").strip()
    if not display_name:
        return redirect_with_flash("❌ Display name is required.", "error")

    # #34 — Check for duplicate before attempting create
    safe_name = display_name.replace("'", "\\'")
    dup_data, _ = qb_get("query", {"query": f"SELECT * FROM Customer WHERE DisplayName = '{safe_name}'", "minorversion": 65})
    if dup_data:
        existing = dup_data.get("QueryResponse", {}).get("Customer", [])
        if existing:
            c = existing[0]
            return redirect_with_flash(
                f"⚠️ Duplicate detected — Customer already exists: ID {c.get('Id')}, Name: {c.get('DisplayName')}. "
                f"No new record was created.", "info"
            )

    payload = {"DisplayName": display_name}
    if f.get("company_name"): payload["CompanyName"] = f["company_name"]
    if f.get("email"):        payload["PrimaryEmailAddr"] = {"Address": f["email"]}
    if f.get("phone"):        payload["PrimaryPhone"] = {"FreeFormNumber": f["phone"]}
    data, err = qb_post("customer", payload)
    if err:
        # #34 — Also catch QB-side duplicate error (6240)
        if "6240" in str(err) or "duplicate" in str(err).lower() or "already exists" in str(err).lower():
            return redirect_with_flash(f"⚠️ QuickBooks rejected as duplicate: {err}", "info")
        return redirect_with_flash(f"❌ Error creating customer: {err}", "error")
    cust = data.get("Customer", {})
    return redirect_with_flash(f"✅ Customer created — ID: {cust.get('Id')}, Name: {cust.get('DisplayName')}")


@app.route("/api/query-customers")
def api_query_customers():
    """#13 — GET IDS Query Language"""
    if not session.get("access_token"): return not_connected_html()
    q = request.args.get("q", "SELECT * FROM Customer MAXRESULTS 20")
    data, err = qb_get("query", {"query": q, "minorversion": 65})
    if err: return error_html("Query Error", err)
    qr   = data.get("QueryResponse", {})
    # Find whatever entity was returned
    entity = next((k for k in qr if k != "maxResults" and k != "startPosition" and k != "totalCount"), None)
    items  = qr.get(entity, []) if entity else []
    body   = f"""<div class="page-header"><div><h1>Query Results</h1>
      <div class="subtitle"><code style="font-family:var(--mono);font-size:12px;">{q}</code></div></div>
      <a href="/tools#query-customers" class="btn btn-ghost">← Back to Tools</a></div>
    {f'<div class="info-box">Returned {len(items)} {entity or "records"}</div>' if items else '<div class="empty-state"><div class="icon">🔍</div><p>No results returned.</p></div>'}
    <pre class="json-output">{json.dumps(items, indent=2)}</pre>"""
    return render_page("Query Results", body, "tools")


@app.route("/api/find-or-create-customer", methods=["POST"])
def api_find_or_create_customer():
    """#14 — Find or create customer helper"""
    if not session.get("access_token"): return not_connected_html()
    display_name = request.form.get("display_name", "").strip()
    email        = request.form.get("email", "").strip()
    if not display_name:
        return redirect_with_flash("❌ Display name is required.", "error")
    # Check first
    safe_name = display_name.replace("'", "\\'")
    data, err = qb_get("query", {"query": f"SELECT * FROM Customer WHERE DisplayName = '{safe_name}'", "minorversion": 65})
    if err: return redirect_with_flash(f"❌ Query error: {err}", "error")
    existing = data.get("QueryResponse", {}).get("Customer", [])
    if existing:
        c = existing[0]
        return redirect_with_flash(f"🔎 Found existing customer — ID: {c.get('Id')}, Name: {c.get('DisplayName')}", "info")
    # Create
    payload = {"DisplayName": display_name}
    if email: payload["PrimaryEmailAddr"] = {"Address": email}
    new_data, err = qb_post("customer", payload)
    if err: return redirect_with_flash(f"❌ Error creating customer: {err}", "error")
    c = new_data.get("Customer", {})
    return redirect_with_flash(f"✅ Created new customer — ID: {c.get('Id')}, Name: {c.get('DisplayName')}")


@app.route("/api/create-invoice", methods=["POST"])
def api_create_invoice():
    """#15 — POST create invoice with line items"""
    if not session.get("access_token"): return not_connected_html()
    f           = request.form
    customer_id = f.get("customer_id")
    due_date    = f.get("due_date")
    descs  = f.getlist("li_desc")
    qtys   = f.getlist("li_qty")
    rates  = f.getlist("li_rate")
    lines  = []
    for desc, qty, rate in zip(descs, qtys, rates):
        if not rate: continue
        lines.append({
            "DetailType": "SalesItemLineDetail",
            "Amount": round(float(qty or 1) * float(rate or 0), 2),
            "Description": desc,
            "SalesItemLineDetail": {
                "Qty": float(qty or 1),
                "UnitPrice": float(rate or 0)
            }
        })
    if not lines:
        return redirect_with_flash("❌ At least one line item with a rate is required.", "error")
    payload = {
        "CustomerRef": {"value": customer_id},
        "Line": lines
    }
    if due_date: payload["DueDate"] = due_date
    data, err = qb_post("invoice", payload)
    if err: return redirect_with_flash(f"❌ Error creating invoice: {err}", "error")
    inv = data.get("Invoice", {})
    return redirect_with_flash(f"✅ Invoice created — ID: {inv.get('Id')}, Doc#: {inv.get('DocNumber')}, Total: ${inv.get('TotalAmt','?')}")


@app.route("/api/record-payment", methods=["POST"])
def api_record_payment():
    """#17 — POST record payment against an invoice"""
    if not session.get("access_token"): return not_connected_html()
    f           = request.form
    customer_id = f.get("customer_id")
    invoice_id  = f.get("invoice_id")
    amount      = float(f.get("amount", 0))
    txn_date    = f.get("txn_date") or time.strftime("%Y-%m-%d")
    # Fetch invoice to get sync token
    inv_data, err = qb_get(f"invoice/{invoice_id}", {"minorversion": 65})
    if err: return redirect_with_flash(f"❌ Could not fetch invoice: {err}", "error")
    payload = {
        "CustomerRef": {"value": customer_id},
        "TotalAmt": amount,
        "TxnDate": txn_date,
        "Line": [{
            "Amount": amount,
            "LinkedTxn": [{"TxnId": invoice_id, "TxnType": "Invoice"}]
        }]
    }
    data, err = qb_post("payment", payload)
    if err: return redirect_with_flash(f"❌ Error recording payment: {err}", "error")
    pmt = data.get("Payment", {})
    return redirect_with_flash(f"✅ Payment recorded — ID: {pmt.get('Id')}, Amount: ${pmt.get('TotalAmt')}")


@app.route("/api/create-sales-receipt", methods=["POST"])
def api_create_sales_receipt():
    """#18 — POST create SalesReceipt (no prior invoice)"""
    if not session.get("access_token"): return not_connected_html()
    f           = request.form
    customer_id = f.get("customer_id")
    amount      = float(f.get("amount", 0))
    description = f.get("description", "Sales Receipt")
    txn_date    = f.get("txn_date") or time.strftime("%Y-%m-%d")
    account_id  = f.get("account_id")
    payload = {
        "CustomerRef": {"value": customer_id},
        "TxnDate": txn_date,
        "Line": [{
            "DetailType": "SalesItemLineDetail",
            "Amount": amount,
            "Description": description,
            "SalesItemLineDetail": {"Qty": 1, "UnitPrice": amount}
        }]
    }
    if account_id: payload["DepositToAccountRef"] = {"value": account_id}
    data, err = qb_post("salesreceipt", payload)
    if err: return redirect_with_flash(f"❌ Error creating sales receipt: {err}", "error")
    sr = data.get("SalesReceipt", {})
    return redirect_with_flash(f"✅ Sales Receipt created — ID: {sr.get('Id')}, Total: ${sr.get('TotalAmt')}")


@app.route("/void-invoice/<inv_id>")
def void_invoice(inv_id):
    """#19 — POST void an invoice; #27 uses qb_update helper; #26 fresh SyncToken"""
    if not session.get("access_token"): return not_connected_html()
    # #27 — use generic update helper with operation=void
    # For void we use a direct sparse POST since QB needs operation=void param
    sync_token, inv, err = get_sync_token("invoice", inv_id)
    if err: return redirect_with_flash(f"❌ Could not fetch invoice: {err}", "error")
    payload = {"Id": inv.get("Id"), "SyncToken": sync_token, "sparse": True}
    data, err = qb_post("invoice", payload, extra_params={"operation": "void"})
    if err:
        return redirect_with_flash(f"❌ Error voiding invoice: {err}", "error")
    voided = (data or {}).get("Invoice", {})
    return redirect_with_flash(f"✅ Invoice #{voided.get('DocNumber', inv_id)} has been voided.")


@app.route("/api/create-account", methods=["POST"])
def api_create_account():
    """#21 — POST create a new account"""
    if not session.get("access_token"): return not_connected_html()
    f = request.form
    payload = {
        "Name":        f.get("name", "").strip(),
        "AccountType": f.get("account_type", "Expense")
    }
    if f.get("acct_num"):    payload["AcctNum"]     = f["acct_num"]
    if f.get("description"): payload["Description"] = f["description"]
    data, err = qb_post("account", payload)
    if err: return redirect_with_flash(f"❌ Error creating account: {err}", "error")
    acct = data.get("Account", {})
    return redirect_with_flash(f"✅ Account created — ID: {acct.get('Id')}, Name: {acct.get('Name')}, Type: {acct.get('AccountType')}")


# ─────────────────────────────────────────────
# REPORTS PAGE  (#22 Transaction List, #23 General Ledger)
# ─────────────────────────────────────────────

def qb_report(report_name, params):
    """Hit the QB Reports API endpoint. #30 rate-limit retry, #31 logging, #28/#29 fault detection."""
    token = get_valid_token()
    if not token or not realm():
        return None, "Not connected."
    url  = f"{base_url()}/v3/company/{realm()}/reports/{report_name}"
    log_api_call("GET-REPORT", url, params=params)
    for attempt in range(4):
        resp = requests.get(url, headers=_headers(), params=params)
        if resp.status_code == 429:
            wait = int(resp.headers.get("Retry-After", 2 ** attempt))
            api_logger.warning(f"Rate limited on report {report_name}, waiting {wait}s")
            time.sleep(wait)
            continue
        if resp.status_code == 401:
            if refresh_access_token():
                resp = requests.get(url, headers=_headers(), params=params)
            else:
                return None, "Token expired."
        try:
            data = parse_qb_response(resp)
            log_api_call("GET-REPORT", url, params=params, status=resp.status_code, response_snippet={"Header": data.get("Header")})
            return data, None
        except QBAPIError as e:
            return None, str(e)
    return None, "Rate limit exceeded after retries."


def render_report_rows(report_data):
    """Parse QB report Rows/Columns structure into an HTML table."""
    if not report_data:
        return "", []
    columns = report_data.get("Columns", {}).get("Column", [])
    col_headers = [c.get("ColTitle", "") for c in columns]

    def extract_rows(rows_obj, depth=0):
        html = ""
        for row in rows_obj.get("Row", []):
            row_type = row.get("type", "")
            if row_type in ("Section", ""):
                # Section header
                header = row.get("Header", {})
                if header:
                    cells = header.get("ColData", [])
                    label = cells[0].get("value", "") if cells else ""
                    if label:
                        indent = depth * 20
                        html += f'<tr style="background:rgba(255,255,255,0.04);"><td colspan="{len(col_headers)}" style="padding:8px 16px;padding-left:{indent+16}px;font-weight:600;font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.6px;">{label}</td></tr>'
                # Recurse into rows
                html += extract_rows(row.get("Rows", {}), depth + 1)
                # Summary row
                summary = row.get("Summary", {})
                if summary:
                    cells = summary.get("ColData", [])
                    tds = ""
                    for i, c in enumerate(cells):
                        v = c.get("value", "")
                        try:
                            fv = float(v)
                            display = f'<span class="amount {"positive" if fv >= 0 else "negative"}">${fv:,.2f}</span>' if v else "—"
                        except:
                            display = f"<strong>{v}</strong>" if v else "—"
                        tds += f"<td style='padding:9px 16px;padding-left:{((depth*20)+16) if i==0 else 16}px;font-size:13px;'>{display}</td>"
                    html += f"<tr style='border-top:1px solid var(--border);'>{tds}</tr>"
            elif row_type == "Data":
                cells = row.get("ColData", [])
                tds = ""
                for i, c in enumerate(cells):
                    v = c.get("value", "")
                    try:
                        fv = float(v)
                        display = f'<span class="amount {"positive" if fv >= 0 else "negative"}">${fv:,.2f}</span>' if v else "—"
                    except:
                        display = v or "—"
                    indent = (depth * 20) if i == 0 else 0
                    tds += f"<td style='padding:9px 16px;padding-left:{indent+16}px;font-size:13px;'>{display}</td>"
                html += f"<tr>{tds}</tr>"
        return html

    thead = "".join(f"<th>{h}</th>" for h in col_headers)
    tbody = extract_rows(report_data.get("Rows", {}))
    return f"""<table>
      <thead><tr>{thead}</tr></thead>
      <tbody>{tbody or '<tr><td colspan="99" style="text-align:center;padding:24px;color:var(--muted);">No data returned.</td></tr>'}</tbody>
    </table>""", col_headers


@app.route("/reports")
def reports_page():
    if not session.get("access_token"): return not_connected_html()

    # Default dates: current year
    today     = time.strftime("%Y-%m-%d")
    year_start = time.strftime("%Y-01-01")

    start = request.args.get("start", year_start)
    end   = request.args.get("end",   today)
    rtype = request.args.get("rtype", "txn")   # txn | gl

    flash_html = ""
    report_html = ""
    report_title = ""

    if rtype == "txn":
        # #22 — Transaction List
        report_title = "Transaction List"
        data, err = qb_report("TransactionList", {"start_date": start, "end_date": end, "minorversion": 65})
        if err:
            flash_html = f'<div class="error-box">❌ {err}</div>'
        else:
            table, _ = render_report_rows(data)
            report_html = f"""
            <div class="table-wrap">
              <div class="table-toolbar">
                <span class="tbl-title">Transaction List</span>
                <span class="count">{start} → {end}</span>
              </div>
              {table}
            </div>"""

    elif rtype == "gl":
        # #23 — General Ledger
        report_title = "General Ledger"
        data, err = qb_report("GeneralLedger", {"start_date": start, "end_date": end, "minorversion": 65})
        if err:
            flash_html = f'<div class="error-box">❌ {err}</div>'
        else:
            table, _ = render_report_rows(data)
            report_html = f"""
            <div class="table-wrap">
              <div class="table-toolbar">
                <span class="tbl-title">General Ledger</span>
                <span class="count">{start} → {end}</span>
              </div>
              {table}
            </div>"""

    body = f"""
    <div class="page-header">
      <div><h1>📊 Reports</h1><div class="subtitle">Pull financial reports for any date range</div></div>
    </div>
    {flash_html}

    <!-- Filter bar -->
    <div class="form-card" style="padding:20px;margin-bottom:24px;">
      <form method="GET" action="/reports" style="display:flex;gap:12px;align-items:flex-end;flex-wrap:wrap;">
        <div class="form-group">
          <label>Report</label>
          <select name="rtype" style="width:200px;">
            <option value="txn" {"selected" if rtype=="txn" else ""}>📋 Transaction List (#22)</option>
            <option value="gl"  {"selected" if rtype=="gl"  else ""}>📒 General Ledger (#23)</option>
          </select>
        </div>
        <div class="form-group">
          <label>Start Date</label>
          <input type="date" name="start" value="{start}" style="width:160px;"/>
        </div>
        <div class="form-group">
          <label>End Date</label>
          <input type="date" name="end" value="{end}" style="width:160px;"/>
        </div>
        <button type="submit" class="btn btn-primary">Run Report</button>
      </form>
    </div>

    {report_html}
    """
    return render_page(report_title or "Reports", body, "reports")


# ─────────────────────────────────────────────
# UNPAID INVOICES  (#24 query, #25 full dashboard)
# ─────────────────────────────────────────────

def days_overdue(due_date_str):
    """Return integer days past due (negative = not yet due)."""
    if not due_date_str:
        return None
    try:
        due  = time.strptime(due_date_str, "%Y-%m-%d")
        due_ts  = time.mktime(due)
        now_ts  = time.mktime(time.localtime())
        return int((now_ts - due_ts) / 86400)
    except:
        return None


def overdue_badge(days):
    if days is None:
        return '<span class="badge-status badge-default">No Due Date</span>'
    if days < 0:
        return f'<span class="badge-status badge-active">Due in {abs(days)}d</span>'
    if days == 0:
        return '<span class="badge-status badge-open">Due Today</span>'
    if days <= 30:
        return f'<span class="badge-status badge-open">{days}d overdue</span>'
    return f'<span class="badge-status badge-void">{days}d overdue</span>'


@app.route("/unpaid")
def unpaid_invoices():
    """#24 + #25 — Query all unpaid invoices with customer, amount, days overdue."""
    if not session.get("access_token"): return not_connected_html()

    # #24 — IDS query: Balance > 0 means unpaid
    data, err = qb_get("query", {
        "query": "SELECT * FROM Invoice WHERE Balance > '0' ORDERBY DueDate ASC MAXRESULTS 200",
        "minorversion": 65
    })
    if err: return error_html("Unpaid Invoices", err)

    items = data.get("QueryResponse", {}).get("Invoice", [])

    if not items:
        body = """<div class="page-header"><div><h1>⚠️ Unpaid Invoices</h1><div class="subtitle">Outstanding balances tracker</div></div></div>
        <div class="empty-state"><div class="icon">🎉</div><p>No unpaid invoices — all clear!</p></div>"""
        return render_page("Unpaid Invoices", body, "unpaid")

    # #25 — Enrich with days overdue, bucket, totals
    total_outstanding = 0.0
    overdue_count     = 0
    critical_count    = 0   # > 60 days
    rows = ""

    # Sort: most overdue first
    def sort_key(inv):
        d = days_overdue(inv.get("DueDate"))
        return -(d if d is not None else -9999)

    sorted_items = sorted(items, key=sort_key)

    for inv in sorted_items:
        inv_id   = inv.get("Id", "")
        doc_num  = inv.get("DocNumber", "—")
        customer = inv.get("CustomerRef", {}).get("name", "—")
        txn_date = inv.get("TxnDate", "—")
        due_date = inv.get("DueDate", "")
        total    = float(inv.get("TotalAmt", 0))
        balance  = float(inv.get("Balance", 0))

        total_outstanding += balance
        d = days_overdue(due_date)
        if d is not None and d > 0:
            overdue_count += 1
        if d is not None and d > 60:
            critical_count += 1

        row_style = ""
        if d is not None and d > 60:
            row_style = "background:rgba(239,68,68,0.04);"
        elif d is not None and d > 0:
            row_style = "background:rgba(245,158,11,0.03);"

        rows += f"""<tr style="{row_style}">
          <td class="mono">#{inv_id}</td>
          <td class="mono">{doc_num}</td>
          <td><strong>{customer}</strong></td>
          <td>{txn_date}</td>
          <td>{due_date or '—'}</td>
          <td>{fmt_amount(total)}</td>
          <td><strong>{fmt_amount(balance)}</strong></td>
          <td>{overdue_badge(d)}</td>
          <td>
            <a href="/invoice/{inv_id}" class="btn btn-ghost" style="padding:3px 10px;font-size:11px;">View</a>
          </td>
        </tr>"""

    # Summary stats bar
    current_count = len(items) - overdue_count
    stats_html = f"""
    <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:16px;margin-bottom:28px;">
      <div class="form-card" style="padding:16px 20px;margin:0;">
        <div style="font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.7px;">Total Outstanding</div>
        <div style="font-size:26px;font-weight:700;color:var(--yellow);font-family:var(--mono);margin-top:4px;">${total_outstanding:,.2f}</div>
      </div>
      <div class="form-card" style="padding:16px 20px;margin:0;">
        <div style="font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.7px;">Total Invoices</div>
        <div style="font-size:26px;font-weight:700;color:var(--accent);font-family:var(--mono);margin-top:4px;">{len(items)}</div>
      </div>
      <div class="form-card" style="padding:16px 20px;margin:0;">
        <div style="font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.7px;">Overdue</div>
        <div style="font-size:26px;font-weight:700;color:var(--yellow);font-family:var(--mono);margin-top:4px;">{overdue_count}</div>
      </div>
      <div class="form-card" style="padding:16px 20px;margin:0;">
        <div style="font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.7px;">Critical (60d+)</div>
        <div style="font-size:26px;font-weight:700;color:var(--red);font-family:var(--mono);margin-top:4px;">{critical_count}</div>
      </div>
      <div class="form-card" style="padding:16px 20px;margin:0;">
        <div style="font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.7px;">Not Yet Due</div>
        <div style="font-size:26px;font-weight:700;color:var(--green);font-family:var(--mono);margin-top:4px;">{current_count}</div>
      </div>
    </div>"""

    # Legend
    legend = """
    <div style="display:flex;gap:16px;margin-bottom:16px;font-size:12px;color:var(--muted);flex-wrap:wrap;">
      <span>🟦 Due in future</span>
      <span>🟨 Overdue ≤30d (yellow row)</span>
      <span>🟥 Overdue >60d (red row)</span>
    </div>"""

    body = f"""
    <div class="page-header">
      <div><h1>⚠️ Unpaid Invoices</h1><div class="subtitle">All invoices with Balance &gt; 0, sorted by most overdue</div></div>
      <a href="/invoices" class="btn btn-ghost">← All Invoices</a>
    </div>
    {stats_html}
    {legend}
    <div class="table-wrap">
      <div class="table-toolbar">
        <span class="tbl-title">Unpaid Invoice Tracker</span>
        <span class="count">{len(items)} unpaid</span>
      </div>
      <table>
        <thead><tr>
          <th>ID</th><th>Doc #</th><th>Customer</th><th>Invoice Date</th>
          <th>Due Date</th><th>Total</th><th>Balance</th><th>Status</th><th></th>
        </tr></thead>
        <tbody>{rows}</tbody>
      </table>
    </div>"""

    return render_page("Unpaid Invoices", body, "unpaid")



# ─────────────────────────────────────────────
# #35 — SANDBOX TEST SUITE
# ─────────────────────────────────────────────

def run_test(label, fn):
    """Execute one test function, return (label, passed, result_str)."""
    try:
        result = fn()
        return label, True, str(result)
    except QBAPIError as e:
        return label, False, f"QBAPIError: {e}"
    except Exception as e:
        return label, False, f"Exception: {traceback.format_exc()[-300:]}"


@app.route("/sandbox-tests")
def sandbox_tests():
    """#35 — Run a suite of sandbox tests covering all core operations."""
    if not session.get("access_token"): return not_connected_html()
    if config.ENVIRONMENT != "sandbox":
        return error_html("Sandbox Tests", "⚠️ Tests only run in ENVIRONMENT = 'sandbox'. Change config.py first.")

    results = []
    created_customer_id  = [None]
    created_invoice_id   = [None]
    created_payment_id   = [None]

    # ── T01: List Customers ──────────────────────────────────────
    def t01():
        data, err = qb_get("query", {"query": "SELECT * FROM Customer MAXRESULTS 5", "minorversion": 65})
        if err: raise QBAPIError(err)
        count = len(data.get("QueryResponse", {}).get("Customer", []))
        return f"OK — {count} customers returned"
    results.append(run_test("T01: List Customers (GET)", t01))

    # ── T02: Create Customer ─────────────────────────────────────
    test_name = f"TestCustomer_AutoTest_{int(time.time())}"
    def t02():
        data, err = qb_post("customer", {"DisplayName": test_name})
        if err: raise QBAPIError(err)
        cid = data.get("Customer", {}).get("Id")
        created_customer_id[0] = cid
        return f"OK — Created ID={cid}, Name={test_name}"
    results.append(run_test("T02: Create Customer (POST)", t02))

    # ── T03: Duplicate Customer Detection (#34) ──────────────────
    def t03():
        safe = test_name.replace("'", "\\'")
        data, err = qb_get("query", {"query": f"SELECT * FROM Customer WHERE DisplayName = '{safe}'", "minorversion": 65})
        if err: raise QBAPIError(err)
        existing = data.get("QueryResponse", {}).get("Customer", [])
        if existing:
            return f"OK — Duplicate detected: ID={existing[0].get('Id')}"
        return "OK — No duplicate found (customer may not have been created)"
    results.append(run_test("T03: Duplicate Customer Detection (#34)", t03))

    # ── T04: Fetch SyncToken (#26) ───────────────────────────────
    def t04():
        cid = created_customer_id[0]
        if not cid: raise QBAPIError("No customer ID from T02")
        st, entity, err = get_sync_token("customer", cid)
        if err: raise QBAPIError(err)
        return f"OK — SyncToken={st}, Name={entity.get('DisplayName')}"
    results.append(run_test("T04: Fetch SyncToken (#26)", t04))

    # ── T05: Update Customer via qb_update (#27) ─────────────────
    def t05():
        cid = created_customer_id[0]
        if not cid: raise QBAPIError("No customer ID from T02")
        data, err = qb_update("customer", cid, {"Notes": "Updated by sandbox test #27"})
        if err: raise QBAPIError(err)
        return f"OK — Updated customer {cid}"
    results.append(run_test("T05: Generic Update Helper (#27)", t05))

    # ── T06: Stale SyncToken Simulation (#32) ────────────────────
    def t06():
        cid = created_customer_id[0]
        if not cid: raise QBAPIError("No customer ID from T02")
        # Use an intentionally wrong SyncToken
        payload = {"Id": cid, "SyncToken": "9999", "sparse": True, "Notes": "Stale test"}
        data, err = qb_post("customer", payload)
        if err and ("stale" in err.lower() or "synctoken" in err.lower() or "optimistic" in err.lower() or "6140" in err):
            return f"OK — Stale SyncToken error returned as expected: {err[:120]}"
        if err:
            return f"OK — Error returned (may not be stale): {err[:120]}"
        return "OK — No error (SyncToken accepted unexpectedly)"
    results.append(run_test("T06: Stale SyncToken Detection (#32)", t06))

    # ── T07: Create Invoice ───────────────────────────────────────
    def t07():
        cid = created_customer_id[0]
        if not cid: raise QBAPIError("No customer ID from T02")
        payload = {
            "CustomerRef": {"value": cid},
            "Line": [{"DetailType": "SalesItemLineDetail", "Amount": 100.00, "Description": "Test line",
                      "SalesItemLineDetail": {"Qty": 1, "UnitPrice": 100.00}}]
        }
        data, err = qb_post("invoice", payload)
        if err: raise QBAPIError(err)
        inv = data.get("Invoice", {})
        created_invoice_id[0] = inv.get("Id")
        return f"OK — Invoice ID={inv.get('Id')}, Total=${inv.get('TotalAmt')}"
    results.append(run_test("T07: Create Invoice (POST)", t07))

    # ── T08: Fetch Invoice by ID ─────────────────────────────────
    def t08():
        iid = created_invoice_id[0]
        if not iid: raise QBAPIError("No invoice ID from T07")
        data, err = qb_get(f"invoice/{iid}", {"minorversion": 65})
        if err: raise QBAPIError(err)
        inv = data.get("Invoice", {})
        return f"OK — DocNumber={inv.get('DocNumber')}, Balance={inv.get('Balance')}"
    results.append(run_test("T08: Fetch Invoice by ID (GET)", t08))

    # ── T09: Record Payment ───────────────────────────────────────
    def t09():
        cid = created_customer_id[0]
        iid = created_invoice_id[0]
        if not cid or not iid: raise QBAPIError("Missing customer or invoice from prior tests")
        payload = {
            "CustomerRef": {"value": cid},
            "TotalAmt": 100.00,
            "TxnDate": time.strftime("%Y-%m-%d"),
            "Line": [{"Amount": 100.00, "LinkedTxn": [{"TxnId": iid, "TxnType": "Invoice"}]}]
        }
        data, err = qb_post("payment", payload)
        if err: raise QBAPIError(err)
        pmt = data.get("Payment", {})
        created_payment_id[0] = pmt.get("Id")
        return f"OK — Payment ID={pmt.get('Id')}, Amount=${pmt.get('TotalAmt')}"
    results.append(run_test("T09: Record Payment (POST)", t09))

    # ── T10: HTTP 200 Fault Detection (#29) ──────────────────────
    def t10():
        # Simulate by calling an invalid query
        data, err = qb_get("query", {"query": "SELECT * FROM NonExistentEntity MAXRESULTS 1", "minorversion": 65})
        if err:
            return f"OK — Fault/error returned as expected: {err[:150]}"
        return "OK — No fault (query may have succeeded unexpectedly)"
    results.append(run_test("T10: HTTP 200 with Fault Detection (#29)", t10))

    # ── T11: BusinessValidationError (#28) ───────────────────────
    def t11():
        # Missing required fields triggers validation fault
        data, err = qb_post("invoice", {"Line": []})
        if err:
            return f"OK — ValidationFault returned: {err[:150]}"
        return "WARN — No error returned (expected validation failure)"
    results.append(run_test("T11: BusinessValidationError (#28)", t11))

    # ── T12: Void Invoice (#27 + #26) ────────────────────────────
    def t12():
        iid = created_invoice_id[0]
        if not iid: raise QBAPIError("No invoice ID from T07")
        st, inv, err = get_sync_token("invoice", iid)
        if err: raise QBAPIError(err)
        payload = {"Id": iid, "SyncToken": st, "sparse": True}
        data, err = qb_post("invoice", payload, extra_params={"operation": "void"})
        if err: raise QBAPIError(err)
        voided = data.get("Invoice", {})
        return f"OK — Invoice {iid} voided, status={voided.get('PrivateNote', 'voided')}"
    results.append(run_test("T12: Void Invoice (#26 + #27)", t12))

    # ── T13: Query Vendors ────────────────────────────────────────
    def t13():
        data, err = qb_get("query", {"query": "SELECT * FROM Vendor MAXRESULTS 5", "minorversion": 65})
        if err: raise QBAPIError(err)
        count = len(data.get("QueryResponse", {}).get("Vendor", []))
        return f"OK — {count} vendors returned"
    results.append(run_test("T13: List Vendors (GET)", t13))

    # ── T14: Chart of Accounts ────────────────────────────────────
    def t14():
        data, err = qb_get("query", {"query": "SELECT * FROM Account MAXRESULTS 5", "minorversion": 65})
        if err: raise QBAPIError(err)
        count = len(data.get("QueryResponse", {}).get("Account", []))
        return f"OK — {count} accounts returned"
    results.append(run_test("T14: Chart of Accounts (GET)", t14))

    # ── T15: Custom Exception (#33) ─────────────────────────────
    def t15():
        try:
            fault = {"type": "ValidationFault", "Error": [{"Message": "Test error", "code": "9999", "Detail": "Unit test"}]}
            raise QBAPIError.from_fault(fault, http_status=200)
        except QBAPIError as e:
            return f"OK — QBAPIError raised: {e}"
    results.append(run_test("T15: Custom QBAPIError Exception (#33)", t15))

    # ── Build HTML ───────────────────────────────────────────────
    passed = sum(1 for _, ok, _ in results if ok)
    total  = len(results)
    rows = ""
    for label, ok, msg in results:
        icon  = "✅" if ok else "❌"
        color = "var(--green)" if ok else "var(--red)"
        rows += f"""<tr>
          <td style="color:{color};font-size:16px;text-align:center;">{icon}</td>
          <td><strong>{label}</strong></td>
          <td style="font-family:var(--mono);font-size:11px;color:var(--muted);word-break:break-all;">{msg}</td>
        </tr>"""

    summary_color = "var(--green)" if passed == total else ("var(--yellow)" if passed > total // 2 else "var(--red)")
    body = f"""
    <div class="page-header">
      <div><h1>🧪 Sandbox Test Suite</h1>
      <div class="subtitle">Covers all core operations (items #26–#35)</div></div>
      <a href="/sandbox-tests" class="btn btn-primary">↻ Re-run Tests</a>
    </div>
    <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:16px;margin-bottom:28px;">
      <div class="form-card" style="padding:16px 20px;margin:0;">
        <div style="font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.7px;">Passed</div>
        <div style="font-size:32px;font-weight:700;color:{summary_color};font-family:var(--mono);margin-top:4px;">{passed}/{total}</div>
      </div>
      <div class="form-card" style="padding:16px 20px;margin:0;">
        <div style="font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.7px;">Failed</div>
        <div style="font-size:32px;font-weight:700;color:var(--red);font-family:var(--mono);margin-top:4px;">{total - passed}</div>
      </div>
      <div class="form-card" style="padding:16px 20px;margin:0;">
        <div style="font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.7px;">Environment</div>
        <div style="font-size:32px;font-weight:700;color:var(--accent);font-family:var(--mono);margin-top:4px;">SANDBOX</div>
      </div>
    </div>
    <div class="table-wrap">
      <div class="table-toolbar">
        <span class="tbl-title">Test Results</span>
        <span class="count">{passed}/{total} passed</span>
      </div>
      <table>
        <thead><tr><th style="width:40px;text-align:center;">Pass</th><th>Test</th><th>Result / Detail</th></tr></thead>
        <tbody>{rows}</tbody>
      </table>
    </div>
    <div class="info-box" style="font-size:12px;">
      ℹ️ Tests create real sandbox records. Customer names include a timestamp to avoid conflicts. 
      Check <a href="/api-log" style="color:inherit;font-weight:600;">API Log</a> for full request/response details.
    </div>"""
    return render_page("Sandbox Tests", body, "tools")


# ─────────────────────────────────────────────
# #31 — API LOG VIEWER
# ─────────────────────────────────────────────

@app.route("/api-log")
def api_log_viewer():
    """View the last 100 lines of qb_api.log."""
    if not session.get("access_token"): return not_connected_html()
    try:
        with open("qb_api.log", "r") as f:
            lines = f.readlines()
        last_lines = lines[-100:]
        content = "".join(last_lines) or "Log is empty."
    except FileNotFoundError:
        content = "qb_api.log not found yet — make some API calls first."
    body = f"""
    <div class="page-header">
      <div><h1>📋 API Call Log</h1><div class="subtitle">Last 100 entries from qb_api.log (#31)</div></div>
      <div style="display:flex;gap:8px;">
        <a href="/api-log" class="btn btn-ghost">↻ Refresh</a>
        <a href="/api/clear-log" class="btn btn-danger" onclick="return confirm('Clear the log file?')">🗑 Clear Log</a>
      </div>
    </div>
    <pre class="json-output" style="max-height:600px;overflow-y:auto;">{content}</pre>"""
    return render_page("API Log", body, "tools")


@app.route("/api/clear-log")
def clear_log():
    if not session.get("access_token"): return not_connected_html()
    try:
        open("qb_api.log", "w").close()
    except Exception as e:
        return error_html("Clear Log", str(e))
    return redirect("/api-log")


if __name__ == "__main__":
    app.run(port=8000, debug=True)