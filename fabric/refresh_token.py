#!/usr/bin/env python3
"""Refresh FABRIC token via the Credential Manager API.

- If the token is valid and not expiring soon: no-op.
- If the token is expired, expiring soon, missing, or the file is corrupted: refresh/replace.
- If JSON is partially corrupted, falls back to regex extraction of refresh_token.
"""

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

TOKENS_FILE = Path(__file__).parent / "fabric_config" / "tokens.json"
CREDMGR_URL = "https://cm.fabric-testbed.net/tokens/refresh"
PROJECT_ID = "8b6dfc51-02ad-4f00-a389-6e75d8b61a26"
REFRESH_BUFFER_MINUTES = 30

# Matches "refresh_token": "<value>" with any surrounding whitespace/quotes
_REFRESH_TOKEN_RE = re.compile(r'"refresh_token"\s*:\s*"([A-Z2-7=]+)"')


def extract_refresh_token_fallback(raw: str) -> str | None:
    """Try to pull refresh_token out of a partially corrupted JSON string."""
    match = _REFRESH_TOKEN_RE.search(raw)
    return match.group(1) if match else None


def load_tokens() -> tuple[dict | None, str | None, str | None]:
    """Load and validate tokens.json.

    Returns (tokens, refresh_token, reason):
      - tokens: parsed dict, or None if unreadable/corrupted
      - refresh_token: the refresh token string (from JSON or regex fallback)
      - reason: None if token is valid and fresh; otherwise a string explaining why refresh is needed
    """
    if not TOKENS_FILE.exists():
        return None, None, "tokens.json not found"

    try:
        raw = TOKENS_FILE.read_text(encoding="utf-8")
    except OSError as e:
        return None, None, f"could not read tokens.json: {e}"

    # --- Try full JSON parse ---
    tokens = None
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            tokens = parsed
        else:
            print("WARNING: tokens.json is not a JSON object — attempting regex fallback.")
    except json.JSONDecodeError as e:
        print(f"WARNING: tokens.json has invalid JSON ({e}) — attempting regex fallback.")

    # --- Extract refresh_token ---
    if tokens is not None:
        refresh_tok = tokens.get("refresh_token") or None
    else:
        refresh_tok = extract_refresh_token_fallback(raw)
        if refresh_tok:
            print(f"Recovered refresh_token via regex fallback.")
        else:
            return None, None, "tokens.json is unreadable and refresh_token could not be recovered"

    if not refresh_tok:
        return tokens, None, "refresh_token field is missing or empty"

    # --- Check expiry (only possible with full JSON parse) ---
    if tokens is None:
        return None, refresh_tok, "file was corrupted — refreshing to replace with clean copy"

    expires_at_str = tokens.get("expires_at", "")
    if not expires_at_str:
        return tokens, refresh_tok, "expires_at field is missing — refreshing to be safe"

    try:
        expires_at = datetime.strptime(expires_at_str, "%Y-%m-%d %H:%M:%S %z")
    except ValueError:
        return tokens, refresh_tok, f"expires_at has unexpected format '{expires_at_str}'"

    now = datetime.now(timezone.utc)
    minutes_remaining = (expires_at - now).total_seconds() / 60

    if minutes_remaining <= 0:
        return tokens, refresh_tok, f"token expired {-minutes_remaining:.0f} min ago"
    if minutes_remaining <= REFRESH_BUFFER_MINUTES:
        return tokens, refresh_tok, f"token expires in {minutes_remaining:.0f} min (under {REFRESH_BUFFER_MINUTES}-min buffer)"

    return tokens, refresh_tok, None  # All good


def do_refresh(refresh_tok: str) -> dict:
    resp = requests.post(
        CREDMGR_URL,
        params={"project_id": PROJECT_ID},
        json={"refresh_token": refresh_tok},
        headers={"Content-Type": "application/json"},
        timeout=30,
    )
    if resp.status_code != 200:
        print(f"Error {resp.status_code}: {resp.text}", file=sys.stderr)
        sys.exit(1)
    return resp.json()


def save_tokens(new_tokens: dict):
    TOKENS_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKENS_FILE.write_text(json.dumps(new_tokens, indent=2), encoding="utf-8")


def main():
    tokens, refresh_tok, reason = load_tokens()

    if reason is None:
        expires_at = tokens["expires_at"]
        now = datetime.now(timezone.utc)
        minutes_remaining = (datetime.strptime(expires_at, "%Y-%m-%d %H:%M:%S %z") - now).total_seconds() / 60
        print(f"Token is valid ({minutes_remaining:.0f} min remaining). No refresh needed.")
        return

    print(f"Refresh required: {reason}")

    if not refresh_tok:
        print(
            "\nERROR: No refresh_token could be recovered. The token file is missing or too corrupted.\n"
            "Generate a new token from the FABRIC portal: https://portal.fabric-testbed.net",
            file=sys.stderr,
        )
        sys.exit(1)

    new_tokens = do_refresh(refresh_tok)
    save_tokens(new_tokens)
    print(f"Token refreshed successfully. New expires_at: {new_tokens.get('expires_at', 'unknown')}")


if __name__ == "__main__":
    main()
