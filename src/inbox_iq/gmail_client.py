import base64
import logging
import sys
from email import message_from_bytes
from pathlib import Path

from bs4 import BeautifulSoup
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]

# Paths relative to project root (3 levels up from this file: src/inbox_iq/gmail_client.py)
_PROJECT_ROOT = Path(__file__).parent.parent.parent
TOKEN_PATH = _PROJECT_ROOT / "token.json"
CREDENTIALS_PATH = _PROJECT_ROOT / "credentials.json"

RECEIPT_QUERY_TEMPLATE = (
    '('
    'subject:(receipt OR "order confirmation" OR invoice OR "your order" OR "order #" OR shipped OR "payment received") '
    'OR ("order confirmation") OR ("payment received") OR ("order total") OR ("total charged") OR invoice'
    ") "
    "-category:promotions "
    '-subject:(sale OR deal OR newsletter OR "limited time" OR coupon) '
    "newer_than:{days}d"
)


def get_service():
    """Return an authenticated Gmail API service. Opens browser on first run."""
    creds = None
    if TOKEN_PATH.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not CREDENTIALS_PATH.exists():
                raise FileNotFoundError(
                    f"credentials.json not found at {CREDENTIALS_PATH}. "
                    "Download it from Google Cloud Console → APIs & Services → Credentials."
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_PATH), SCOPES)
            creds = flow.run_local_server(port=0)
        TOKEN_PATH.write_text(creds.to_json())
        logger.info("OAuth2 token saved to %s", TOKEN_PATH)

    return build("gmail", "v1", credentials=creds)


def search_emails(query: str, max_results: int = 20) -> list[dict]:
    """Search Gmail and return full message objects."""
    service = get_service()
    target_results = max(1, max_results)
    messages: list[dict] = []
    page_token = None

    while len(messages) < target_results:
        page_size = min(500, target_results - len(messages))
        list_call = service.users().messages().list(
            userId="me",
            q=query,
            maxResults=page_size,
            pageToken=page_token,
        )
        result = list_call.execute()
        page_messages = result.get("messages", [])
        if page_messages:
            messages.extend(page_messages)

        page_token = result.get("nextPageToken")
        if not page_token or not page_messages:
            break

    messages = messages[:target_results]
    if not messages:
        return []

    full_messages = []
    for msg in messages:
        try:
            full = (
                service.users()
                .messages()
                .get(userId="me", id=msg["id"], format="full")
                .execute()
            )
            full_messages.append(full)
        except Exception as e:
            logger.warning("Failed to fetch message %s: %s", msg["id"], e)

    return full_messages


def _decode_part(part: dict) -> str:
    """Decode a MIME part payload (base64url)."""
    data = part.get("body", {}).get("data", "")
    if not data:
        return ""
    # Gmail uses URL-safe base64
    padded = data.replace("-", "+").replace("_", "/")
    missing_padding = len(padded) % 4
    if missing_padding:
        padded += "=" * (4 - missing_padding)
    try:
        return base64.b64decode(padded).decode("utf-8", errors="replace")
    except Exception:
        return ""


def _walk_parts(payload: dict) -> tuple[str, str]:
    """Recursively walk MIME parts, returning (text_plain, text_html)."""
    mime_type = payload.get("mimeType", "")
    parts = payload.get("parts", [])

    if mime_type == "text/plain":
        return _decode_part(payload), ""
    if mime_type == "text/html":
        return "", _decode_part(payload)

    text_plain, text_html = "", ""
    for part in parts:
        p, h = _walk_parts(part)
        text_plain = text_plain or p
        text_html = text_html or h

    return text_plain, text_html


def _get_header(message: dict, name: str) -> str:
    headers = message.get("payload", {}).get("headers", [])
    return next((h["value"] for h in headers if h["name"].lower() == name.lower()), "")


def extract_email_text(message: dict) -> dict:
    """
    Decode a Gmail message into plain text and HTML.
    Returns {"subject", "body_text", "body_html", "date"}.
    """
    payload = message.get("payload", {})
    subject = _get_header(message, "Subject")
    date = _get_header(message, "Date")

    text_plain, text_html = _walk_parts(payload)

    # Prefer stripped HTML (richer structure) as body_text fallback
    if text_html and not text_plain:
        soup = BeautifulSoup(text_html, "lxml")
        text_plain = soup.get_text(separator=" ", strip=True)

    return {
        "subject": subject,
        "body_text": text_plain,
        "body_html": text_html,
        "date": date,
    }
