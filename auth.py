"""One-time Gmail sign-in (read-only). Run: .venv/bin/python auth.py"""
from pathlib import Path
from google_auth_oauthlib.flow import InstalledAppFlow

D = Path(__file__).parent / "data"
cred = D / "credentials.json"
if not cred.exists():
    raise SystemExit(f"Put your Google OAuth client file at {cred}")
flow = InstalledAppFlow.from_client_secrets_file(str(cred), ["https://www.googleapis.com/auth/gmail.readonly"])
creds = flow.run_local_server(port=8765, open_browser=True, authorization_prompt_message="Open: {url}")
(D / "token.json").write_text(creds.to_json())
print("Signed in. Token saved.")
