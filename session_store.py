"""
Session storage and silent Xiaomi BBS token refresh module.
Works identically on desktop and Android Termux using pure Python + requests.
"""

import base64
import hashlib
import json
import os
from typing import Optional
from urllib.parse import quote

import requests

SESSION_PREFIX = "MIBOOT1:"
SESSION_FILE = os.path.expanduser("~/.miboot_session.json")
BASE_URL = "https://account.xiaomi.com"
SID = "18n_bbs_global"
USER_AGENT = "okhttp/4.12.0"


def encode_session_bundle(user_id: str, pass_token: str, service_token: str = "") -> str:
    """
    Encode Xiaomi session credentials into a compact MIBOOT1:... transfer string.
    """
    payload = {
        "v": 1,
        "uid": user_id.strip(),
        "pt": pass_token.strip(),
        "st": service_token.strip(),
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{SESSION_PREFIX}{encoded}"


def decode_session_bundle(bundle: str) -> dict:
    """
    Decode and validate a MIBOOT1:... transfer string.

    Raises:
        ValueError: If the bundle format or payload is invalid.
    """
    cleaned = "".join(bundle.split())
    if not cleaned.startswith(SESSION_PREFIX):
        raise ValueError(f"Session string must start with '{SESSION_PREFIX}'.")

    b64_part = cleaned[len(SESSION_PREFIX):]
    if not b64_part:
        raise ValueError("Session string payload is empty.")

    padding = "=" * (-len(b64_part) % 4)
    try:
        raw = base64.urlsafe_b64decode(b64_part + padding)
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"Could not decode session bundle: {exc}") from exc

    if not isinstance(data, dict):
        raise ValueError("Invalid session payload type.")

    has_st = bool(str(data.get("st", "")).strip())
    has_pt_uid = bool(str(data.get("uid", "")).strip()) and bool(str(data.get("pt", "")).strip())
    if not (has_st or has_pt_uid):
        raise ValueError("Session bundle is missing valid tokens.")

    return {
        "v": int(data.get("v", 1)),
        "uid": str(data.get("uid", "")).strip(),
        "pt": str(data.get("pt", "")).strip(),
        "st": str(data.get("st", "")).strip(),
    }


def save_session(data: dict, path: str = SESSION_FILE) -> str:
    """
    Persist session dictionary to JSON with owner-only permissions (chmod 600).
    """
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)

    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)

    try:
        os.chmod(path, 0o600)
    except OSError:
        pass

    return path


def load_session(path: str = SESSION_FILE) -> Optional[dict]:
    """
    Load persisted session dictionary from disk, or return None if missing/invalid.
    """
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def clear_session(path: str = SESSION_FILE) -> None:
    """Delete persisted session file if it exists."""
    try:
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


def refresh_service_token_from_pass_token(user_id: str, pass_token: str) -> Optional[str]:
    """
    Silently obtain a fresh new_bbs_serviceToken using Xiaomi's 30-day passToken.
    """
    if not user_id or not pass_token:
        return None

    headers = {"User-Agent": USER_AGENT}
    try:
        resp = requests.get(
            f"{BASE_URL}/pass/serviceLogin",
            params={"sid": SID, "_json": "true"},
            headers=headers,
            cookies={"passToken": pass_token, "userId": user_id},
            timeout=10,
        )
        if not resp.text or len(resp.text) <= 11:
            return None

        data = json.loads(resp.text[11:])
        nonce = data.get("nonce")
        ssecurity = data.get("ssecurity")
        location = data.get("location")
        if not (nonce and ssecurity and location):
            return None

        raw_sign = f"nonce={nonce}&{ssecurity}".encode("utf-8")
        client_sign = base64.b64encode(hashlib.sha1(raw_sign).digest()).decode("ascii")
        separator = "&" if "?" in location else "?"
        final_resp = requests.get(
            f"{location}{separator}clientSign={quote(client_sign)}",
            headers=headers,
            timeout=10,
        )
        token = final_resp.cookies.get("new_bbs_serviceToken", "").strip()
        return token or None
    except Exception:
        return None
