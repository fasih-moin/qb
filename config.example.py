CLIENT_ID     = "your_client_id_here"
CLIENT_SECRET = "your_client_secret_here"
REDIRECT_URI  = "http://localhost:8000/callback"   # must match Intuit portal exactly
ENVIRONMENT   = "sandbox"                          # or "production"

# OAuth endpoints — no changes needed
AUTH_URL      = "https://appcenter.intuit.com/connect/oauth2"
TOKEN_URL     = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
SCOPE         = "com.intuit.quickbooks.accounting"
