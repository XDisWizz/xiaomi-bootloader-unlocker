"""
Authentication module for Android Termux / headless Linux environments.
Supports:
  1. Importing a 30-day MIBOOT1:... session exported from PC (recommended, no 2FA needed)
  2. Interactive Xiaomi account login with SMS/email OTP 2FA
  3. Manual new_bbs_serviceToken entry
"""

import base64
import hashlib
import json
import os
import sys
from getpass import getpass
from typing import Optional
from urllib.parse import parse_qs, quote, urlparse

import requests

from session_store import (
    BASE_URL,
    SESSION_FILE,
    SID,
    USER_AGENT,
    clear_session,
    decode_session_bundle,
    load_session,
    refresh_service_token_from_pass_token,
    save_session,
)


def is_termux() -> bool:
    """Return True when running inside Android Termux."""
    return bool(os.environ.get("TERMUX_VERSION") or os.environ.get("ANDROID_ROOT"))


def _read_secret(prompt: str) -> str:
    """Read sensitive input without echoing when connected to a TTY."""
    if sys.stdin.isatty():
        return getpass(prompt).strip()
    return input(prompt).strip()


def import_session_interactive(bundle: Optional[str] = None) -> str:
    """
    Import a MIBOOT1:... session string exported from PC and persist it locally.
    """
    if bundle is None:
        print("Paste the MIBOOT1:... session string exported from PC (--export-session).")
        raw = _read_secret("Session string: ")
    else:
        raw = bundle

    data = decode_session_bundle(raw)
    uid = data.get("uid", "")
    pt = data.get("pt", "")
    st = data.get("st", "")

    if uid and pt:
        refreshed = refresh_service_token_from_pass_token(uid, pt)
        if refreshed:
            st = refreshed
            data["st"] = st

    if not st:
        raise ValueError("Could not obtain a valid service token from the imported session.")

    saved_path = save_session(data)
    print(f"✅ Session imported and saved to {saved_path} (chmod 600).\n")
    return st


def _try_identity_otp(session: requests.Session, notification_url: str) -> Optional[str]:
    """
    Attempt Xiaomi identity OTP verification (email or phone) for 2FA logins.
    Returns the final redirect location URL on success, or None if unsupported/failed.
    """
    headers = {"User-Agent": USER_AGENT}
    if notification_url.startswith("/"):
        notification_url = BASE_URL + notification_url

    try:
        resp = session.get(notification_url, headers=headers, timeout=10)
        parsed = urlparse(resp.url or notification_url)
        qs = parse_qs(parsed.query)
        context = qs.get("context", [None])[0]
        if not context:
            return None

        list_resp = session.get(
            f"{BASE_URL}/identity/list",
            params={"flag": "4", "context": context, "_json": "true"},
            headers=headers,
            timeout=10,
        )
        info = json.loads(list_resp.text[11:]) if len(list_resp.text) > 11 else {}
        options = info.get("options") or []
        if not options:
            return None

        # Prefer email or phone verification options
        chosen = None
        for opt in options:
            if opt in ("Email", "Phone"):
                chosen = opt
                break
        if chosen is None:
            return None

        send_ep = "sendEmailTicket" if chosen == "Email" else "sendPhoneTicket"
        verify_ep = "verifyEmail" if chosen == "Email" else "verifyPhone"

        ticket_resp = session.post(
            f"{BASE_URL}/identity/auth/{send_ep}",
            data={"context": context, "retry": "0"},
            headers=headers,
            timeout=10,
        )
        ticket_data = json.loads(ticket_resp.text[11:]) if len(ticket_resp.text) > 11 else {}
        if ticket_data.get("code") not in (0, None):
            return None

        target_hint = info.get("maskedEmail") if chosen == "Email" else info.get("maskedPhone")
        print(f"🔐 2FA verification code sent via {chosen} ({target_hint or 'account'}).")
        code = input("Enter verification code: ").strip()
        if not code:
            return None

        ver_resp = session.post(
            f"{BASE_URL}/identity/auth/{verify_ep}",
            data={"context": context, "ticket": code, "trust": "true"},
            headers=headers,
            timeout=10,
        )
        ver_data = json.loads(ver_resp.text[11:]) if len(ver_resp.text) > 11 else {}
        if ver_data.get("code") == 0 and ver_data.get("location"):
            return ver_data["location"]
        return None
    except Exception:
        return None


def _login_with_password_and_2fa() -> Optional[str]:
    """
    Authenticate directly in terminal with Xiaomi credentials and optional OTP 2FA.
    """
    headers = {"User-Agent": USER_AGENT}
    username = input("Xiaomi account (email or phone): ").strip()
    password = _read_secret("Password: ")
    if not username or not password:
        print("❌ Account or password cannot be empty.\n")
        return None

    hashed_password = hashlib.md5(password.encode("utf-8")).hexdigest().upper()
    sess = requests.Session()

    try:
        r1 = sess.get(
            f"{BASE_URL}/pass/serviceLogin",
            params={"sid": SID, "_json": True},
            headers=headers,
            timeout=10,
        )
        p1 = json.loads(r1.text[11:])
        data = {k: v[0] for k, v in parse_qs(urlparse(p1["location"]).query).items()}
        data.update({"user": username, "hash": hashed_password})

        r2 = sess.post(
            f"{BASE_URL}/pass/serviceLoginAuth2",
            data=data,
            headers=headers,
            timeout=10,
        )
        result = json.loads(r2.text[11:])

        if result.get("code") == 70016:
            print("❌ Incorrect username or password.\n")
            return None

        if "notificationUrl" in result:
            print("⚠️ Xiaomi requested extra verification (2FA).")
            next_loc = _try_identity_otp(sess, result["notificationUrl"])
            if not next_loc:
                print(
                    "⚠️ This 2FA/CAPTCHA challenge cannot be completed directly in terminal.\n"
                    "   Recommended: run 'python main.py --export-session' on PC and import it here\n"
                    "   with 'miboot --import', or paste new_bbs_serviceToken manually.\n"
                )
                return None

            r3 = sess.get(next_loc, headers=headers, timeout=10)
            if len(r3.text) > 11 and r3.text.startswith("&&&START&&&"):
                result = json.loads(r3.text[11:])
            else:
                token = sess.cookies.get("new_bbs_serviceToken", "").strip()
                if token:
                    save_session({
                        "v": 1,
                        "uid": str(sess.cookies.get("userId", "")),
                        "pt": str(sess.cookies.get("passToken", "")),
                        "st": token,
                    })
                    print("✅ Login successful.\n")
                    return token
                return None

        nonce = result["nonce"]
        ssecurity = result["ssecurity"]
        client_sign = base64.b64encode(
            hashlib.sha1(f"nonce={nonce}&{ssecurity}".encode("utf-8")).digest()
        ).decode("ascii")
        sep = "&" if "?" in result["location"] else "?"
        sess.get(
            f"{result['location']}{sep}clientSign={quote(client_sign)}",
            headers=headers,
            timeout=10,
        )

        token = sess.cookies.get("new_bbs_serviceToken", "").strip()
        if not token:
            print("❌ Login did not return new_bbs_serviceToken.\n")
            return None

        save_session({
            "v": 1,
            "uid": str(result.get("userId") or sess.cookies.get("userId", "")),
            "pt": str(sess.cookies.get("passToken", "")),
            "st": token,
        })
        print("✅ Login successful.\n")
        return token
    except Exception as exc:
        print(f"[Auth Error] {exc}\n")
        return None


def authenticate_termux(fresh: bool = False) -> str:
    """
    Authenticate user on Termux/Linux using saved session refresh or interactive setup.
    """
    if fresh:
        clear_session()

    saved = load_session()
    if saved:
        uid = str(saved.get("uid", "")).strip()
        pt = str(saved.get("pt", "")).strip()
        st = str(saved.get("st", "")).strip()

        if uid and pt:
            refreshed = refresh_service_token_from_pass_token(uid, pt)
            if refreshed:
                saved["st"] = refreshed
                save_session(saved)
                print("✅ Session refreshed automatically from saved 30-day passToken.\n")
                return refreshed

        if st:
            print(f"✅ Using saved session token from {SESSION_FILE}.\n")
            return st

    while True:
        print("📱 Termux Authentication")
        print("  1) Import session exported from PC (MIBOOT1:... — recommended, skips 2FA)")
        print("  2) Login with Xiaomi account + password (SMS/email 2FA)")
        print("  3) Paste new_bbs_serviceToken cookie manually\n")
        choice = input("Select option [1/2/3] (default 1): ").strip() or "1"

        if choice == "1":
            try:
                return import_session_interactive()
            except Exception as exc:
                print(f"❌ Import failed: {exc}\n")
        elif choice == "2":
            token = _login_with_password_and_2fa()
            if token:
                return token
        elif choice == "3":
            token = _read_secret("Paste new_bbs_serviceToken value: ")
            if len(token) > 10:
                save_session({"v": 1, "uid": "", "pt": "", "st": token})
                print(f"✅ Token saved to {SESSION_FILE} (chmod 600).\n")
                return token
            print("❌ Token looks too short.\n")
        else:
            print("⚠️ Enter 1, 2, or 3.\n")
