"""
Authentication module for Xiaomi account login.
Opens a Helium browser window via CDP so the user can sign in (including 2FA)
and extracts the new_bbs_serviceToken cookie automatically.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Optional

from auth_termux import authenticate_termux, is_termux
from session_store import (
    clear_session,
    encode_session_bundle,
    load_session,
    refresh_service_token_from_pass_token,
    save_session,
)

LOGIN_URL = "https://sgp-api.buy.mi.com/bbs/api/global/user/login-in?callbackurl=https%3A%2F%2Fc.mi.com%2Fglobal%2F"
TOKEN_COOKIE_NAME = "new_bbs_serviceToken"
PROFILE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".helium_profile")


def find_helium_executable(custom_path: Optional[str] = None) -> str:
    """
    Locate the Helium browser executable.

    Args:
        custom_path: Optional explicit path to the Helium executable.

    Returns:
        str: Full path to the Helium executable.

    Raises:
        FileNotFoundError: If no valid Helium executable could be found.
    """
    if custom_path:
        expanded = os.path.expanduser(custom_path)
        if os.path.isfile(expanded):
            return expanded
        raise FileNotFoundError(f"Helium executable not found at custom path: {custom_path}")

    env_path = os.environ.get("HELIUM_PATH")
    if env_path and os.path.isfile(env_path):
        return env_path

    local_app_data = os.environ.get("LOCALAPPDATA", "")
    program_files = os.environ.get("ProgramFiles", "")
    candidates = [
        os.path.join(local_app_data, "imput", "Helium", "Application", "chrome.exe"),
        os.path.join(local_app_data, "imput", "Helium", "Application", "helium.exe"),
        os.path.join(program_files, "imput", "Helium", "Application", "chrome.exe"),
        os.path.join(program_files, "Helium", "Application", "chrome.exe"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path

    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe",
            ) as key:
                reg_path, _ = winreg.QueryValueEx(key, "")
                if reg_path and "helium" in reg_path.lower() and os.path.isfile(reg_path):
                    return reg_path
        except OSError:
            pass

    raise FileNotFoundError(
        "Helium browser executable not found. Pass its path via --browser PATH "
        "or set the HELIUM_PATH environment variable."
    )


def _find_free_port() -> int:
    """Bind an ephemeral localhost TCP port and return its number."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_for_cdp(port: int, proc: subprocess.Popen, timeout: float = 15.0) -> tuple[str, str]:
    """
    Wait for Helium's CDP endpoints and return (browser_ws_url, page_ws_url).
    """
    deadline = time.monotonic() + timeout
    version_url = f"http://127.0.0.1:{port}/json/version"
    targets_url = f"http://127.0.0.1:{port}/json"

    while time.monotonic() < deadline:
        if proc.poll() is not None and proc.returncode != 0:
            if proc.returncode == 21:
                raise RuntimeError(
                    "Helium login profile is already in use (exit code 21). "
                    "Please close any open MiBoot Helium login window and try again."
                )
            raise RuntimeError(f"Helium exited unexpectedly (code {proc.returncode}) before CDP was ready.")

        try:
            with urllib.request.urlopen(version_url, timeout=1.0) as resp:
                version_info = json.loads(resp.read().decode("utf-8"))
            with urllib.request.urlopen(targets_url, timeout=1.0) as resp:
                targets = json.loads(resp.read().decode("utf-8"))

            browser_ws_url = version_info.get("webSocketDebuggerUrl")
            page_targets = [
                t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")
            ]
            if browser_ws_url and page_targets:
                return browser_ws_url, page_targets[0]["webSocketDebuggerUrl"]
        except (urllib.error.URLError, json.JSONDecodeError, OSError):
            pass

        time.sleep(0.2)

    raise TimeoutError(f"Timed out waiting for Helium CDP on port {port}.")


def _cdp_call(ws, req_id: int, method: str, params: Optional[dict] = None) -> dict:
    """
    Send a synchronous CDP command and return its result dictionary.
    """
    payload = {"id": req_id, "method": method, "params": params or {}}
    ws.send(json.dumps(payload))

    while True:
        raw = ws.recv()
        msg = json.loads(raw)
        if msg.get("id") != req_id:
            continue
        if "error" in msg:
            raise RuntimeError(f"CDP error in {method}: {msg['error']}")
        return msg.get("result", {})


def _extract_service_token(cookies: list[dict]) -> Optional[str]:
    """
    Extract a valid new_bbs_serviceToken cookie value from CDP cookies.
    Prefers cookies scoped to sgp-api.buy.mi.com or buy.mi.com.
    """
    matches = [
        c for c in cookies
        if c.get("name") == TOKEN_COOKIE_NAME and len(c.get("value", "").strip()) > 10
    ]
    if not matches:
        return None

    for preferred_domain in ("sgp-api.buy.mi.com", "buy.mi.com"):
        for cookie in matches:
            if preferred_domain in cookie.get("domain", ""):
                return cookie["value"].strip()

    return matches[0]["value"].strip()


def _close_browser(proc: subprocess.Popen, browser_ws=None) -> None:
    """Gracefully close Helium via CDP, falling back to terminate/kill."""
    if proc.poll() is not None:
        return

    if browser_ws is not None:
        try:
            _cdp_call(browser_ws, 999999, "Browser.close")
        except Exception:
            pass

    try:
        proc.wait(timeout=5)
        return
    except subprocess.TimeoutExpired:
        pass

    try:
        proc.terminate()
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=3)
    except Exception:
        pass


def _pick_cookie(cookies: list[dict], name: str, domain_substr: str) -> str:
    """Return the first non-empty cookie matching name and domain substring."""
    for cookie in cookies:
        if (
            cookie.get("name") == name
            and domain_substr in cookie.get("domain", "")
            and cookie.get("value")
        ):
            return str(cookie["value"]).strip()
    return ""


def export_session_from_helium(browser_path: Optional[str] = None) -> str:
    """
    Read Xiaomi session cookies from the local Helium profile and encode them
    as a MIBOOT1:... transfer string for Termux import.
    """
    if not os.path.isdir(PROFILE_DIR):
        raise RuntimeError(
            "Helium login profile not found. Run 'python main.py --check' once first to sign in."
        )

    from websockets.sync.client import connect

    exe = find_helium_executable(browser_path)
    port = _find_free_port()
    proc = subprocess.Popen(
        [
            exe,
            "--headless=new",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={PROFILE_DIR}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    browser_ws = None
    try:
        browser_ws_url, _ = _wait_for_cdp(port, proc)
        browser_ws = connect(browser_ws_url, open_timeout=5, close_timeout=2, max_size=None)
        cookies = _cdp_call(browser_ws, 1, "Storage.getCookies").get("cookies", [])
    finally:
        try:
            _close_browser(proc, browser_ws)
        finally:
            if browser_ws is not None:
                try:
                    browser_ws.close()
                except Exception:
                    pass

    pass_token = _pick_cookie(cookies, "passToken", "account.xiaomi.com")
    user_id = _pick_cookie(cookies, "userId", "account.xiaomi.com")
    service_token = _extract_service_token(cookies) or ""

    if not (pass_token and user_id):
        raise RuntimeError(
            "Saved Helium profile does not contain an active Xiaomi account session. "
            "Run 'python main.py --check' once first to sign in."
        )

    return encode_session_bundle(user_id, pass_token, service_token)


def authenticate_user(
    browser_path: Optional[str] = None,
    fresh: bool = False,
    timeout: int = 300,
) -> str:
    """
    Authenticate user via Helium on desktop or Termux auth on Android.

    Args:
        browser_path: Optional custom path to the Helium executable.
        fresh: Clear saved login profile before opening browser / prompting.
        timeout: Maximum seconds to wait for login completion.

    Returns:
        str: The new_bbs_serviceToken for the authenticated session.
    """
    if is_termux():
        return authenticate_termux(fresh=fresh)

    try:
        exe = find_helium_executable(browser_path)
    except FileNotFoundError:
        if sys.platform != "win32" and browser_path is None:
            return authenticate_termux(fresh=fresh)
        raise

    if fresh:
        clear_session()
        if os.path.isdir(PROFILE_DIR):
            shutil.rmtree(PROFILE_DIR, ignore_errors=True)
    else:
        saved = load_session()
        if saved and saved.get("uid") and saved.get("pt"):
            refreshed = refresh_service_token_from_pass_token(
                str(saved["uid"]), str(saved["pt"])
            )
            if refreshed:
                saved["st"] = refreshed
                save_session(saved)
                print("✅ Session refreshed automatically from saved 30-day passToken.\n")
                return refreshed

    from websockets.sync.client import connect

    port = _find_free_port()

    print("🌐 Opening Helium browser for Xiaomi account login (2FA supported)...")
    print("   Sign in in the opened window; it will close automatically once login succeeds.\n")

    proc = subprocess.Popen(
        [
            exe,
            f"--remote-debugging-port={port}",
            f"--user-data-dir={PROFILE_DIR}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--window-size=520,760",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    browser_ws = None
    try:
        browser_ws_url, page_ws_url = _wait_for_cdp(port, proc)

        # Clear any stale service token while keeping Xiaomi's trusted session cookies,
        # then navigate the tab to the official login page.
        with connect(page_ws_url, open_timeout=5, close_timeout=2, max_size=None) as page_ws:
            req_id = 1
            existing = _cdp_call(page_ws, req_id, "Storage.getCookies").get("cookies", [])
            for cookie in existing:
                if cookie.get("name") == TOKEN_COOKIE_NAME:
                    req_id += 1
                    _cdp_call(
                        page_ws,
                        req_id,
                        "Network.deleteCookies",
                        {
                            "name": cookie["name"],
                            "domain": cookie.get("domain", ""),
                            "path": cookie.get("path", "/"),
                        },
                    )
            for _ in range(5):
                req_id += 1
                nav_res = _cdp_call(page_ws, req_id, "Page.navigate", {"url": LOGIN_URL})
                if not nav_res.get("errorText"):
                    break
                time.sleep(0.5)

        browser_ws = connect(browser_ws_url, open_timeout=5, close_timeout=2, max_size=None)
        deadline = time.monotonic() + timeout
        req_id = 100

        while time.monotonic() < deadline:
            req_id += 1
            try:
                result = _cdp_call(browser_ws, req_id, "Storage.getCookies")
            except Exception:
                print("❌ Helium browser was closed before login completed.\n")
                sys.exit(1)

            cookies = result.get("cookies", [])
            token = _extract_service_token(cookies)
            if token:
                uid = _pick_cookie(cookies, "userId", "account.xiaomi.com")
                pt = _pick_cookie(cookies, "passToken", "account.xiaomi.com")
                if uid and pt:
                    save_session({"v": 1, "uid": uid, "pt": pt, "st": token})
                print("✅ Login successful.\n")
                _close_browser(proc, browser_ws)
                return token

            time.sleep(0.5)

        print("❌ Timed out waiting for Xiaomi login in Helium.\n")
        sys.exit(1)

    finally:
        try:
            _close_browser(proc, browser_ws)
        finally:
            if browser_ws is not None:
                try:
                    browser_ws.close()
                except Exception:
                    pass
