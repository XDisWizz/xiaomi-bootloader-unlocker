"""
Bootloader unlock module.
Handles the main unlock application logic with pre-warmed keep-alive connections,
Windows 1ms timer resolution, pre-spawned threads, and sub-millisecond scheduling.
"""

from contextlib import contextmanager
import ctypes
import gc
import json
import shutil
import statistics
import subprocess
import sys
import threading
import time
from typing import Optional

from colorama import Fore, Style, init

from device import generate_device_id
from http_session import HTTP11Session
from status_checker import check_unlock_status
from time_sync import (
    ClockAnchor,
    get_beijing_now,
    get_next_beijing_midnight,
    sleep_until_perf,
    sync_beijing_time,
)

init(autoreset=True)

APPLY_URL = "https://sgp-api.buy.mi.com/bbs/api/global/apply/bl-auth"
PREWARM_URL = "https://sgp-api.buy.mi.com/bbs/api/global/user/bl-switch/state"
BURST_COUNT = 30
RESYNC_BEFORE_SEC = 30.0
PREWARM_BEFORE_SEC = 4.5
SPAWN_BEFORE_SEC = 1.0


def build_burst_offsets() -> list[float]:
    """
    Build sniper 30-thread fire offsets in milliseconds relative to burst start t0.
    2 early scouts (0..10ms), 26 dense sniper threads (18..105.5ms @ 3.5ms),
    and 2 late scouts (112..120ms). Total span: 120ms, core center: +61.75ms.
    """
    early = [0.0, 10.0]
    core = [round(18.0 + i * 3.5, 2) for i in range(26)]
    late = [112.0, 120.0]
    return early + core + late


def compute_auto_delay(warm_rtt_ms: Optional[float], warm_conns: int) -> float:
    """
    Compute optimal burst start delay before Beijing midnight in milliseconds.
    Scales by one-way warm transit (warm_rtt / 2) + empirically calibrated
    midnight congestion ramp (+253ms) + sniper core center (+62ms).
    """
    if warm_conns >= 10 and warm_rtt_ms is not None:
        delay = round(warm_rtt_ms / 2.0 + 315.0, 1)
        return max(280.0, min(650.0, delay))
    return 550.0


@contextmanager
def _high_res_timer():
    """Request 1ms Windows system timer resolution for the duration of the wait."""
    enabled = False
    if sys.platform == "win32":
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
            enabled = True
        except Exception:
            pass
    try:
        yield
    finally:
        if enabled:
            try:
                ctypes.windll.winmm.timeEndPeriod(1)
            except Exception:
                pass


@contextmanager
def _android_wake_lock():
    """Acquire Termux CPU wake-lock on Android so countdown/burst is not throttled."""
    acquired = False
    if shutil.which("termux-wake-lock"):
        try:
            subprocess.run(
                ["termux-wake-lock"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            acquired = True
            print(Fore.CYAN + "[Android] " + Fore.WHITE + "Termux wake-lock acquired.")
        except Exception:
            pass
    try:
        yield
    finally:
        if acquired:
            try:
                subprocess.run(
                    ["termux-wake-unlock"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            except Exception:
                pass


def print_header() -> None:
    """Print the application header."""
    print(Style.BRIGHT + Fore.CYAN + "=" * 64)
    print(Style.BRIGHT + Fore.CYAN + "             Xiaomi Bootloader Unlock Tool")
    print(Style.BRIGHT + Fore.CYAN + f"   BURST MODE - {BURST_COUNT} Threads (Pre-Warmed & Precision Sync)")
    print(Style.BRIGHT + Fore.CYAN + "=" * 64 + Style.RESET_ALL)
    print()


def request_worker(
    session: HTTP11Session,
    url: str,
    headers: dict,
    anchor: ClockAnchor,
    trigger_event: threading.Event,
    fire_perf: float,
    index: int,
    results: list[Optional[dict]],
    method: str = "POST",
) -> None:
    """
    Pre-spawned worker thread: blocks on trigger_event with zero CPU/GIL load,
    sends request immediately upon wakeup, and stores outcome in results[index].
    """
    entry: dict = {
        "thread_id": index + 1,
        "fire_perf": fire_perf,
        "send_perf": None,
        "sent_beijing": None,
        "recv_beijing": None,
        "rtt_ms": None,
        "code": None,
        "apply_result": None,
        "deadline": "",
        "status": "error",
        "error": "",
    }
    try:
        trigger_event.wait()
        t_send_perf = time.perf_counter()
        sent_beijing = get_beijing_now(anchor)
        entry["send_perf"] = t_send_perf
        entry["sent_beijing"] = sent_beijing

        response = session.make_request(method, url, headers=headers)
        if response is None:
            entry["recv_beijing"] = get_beijing_now(anchor)
            entry["rtt_ms"] = (time.perf_counter() - t_send_perf) * 1000.0
            entry["status"] = "conn_error"
            results[index] = entry
            return

        response_data = response.data
        response.release_conn()
        t_recv_perf = time.perf_counter()
        entry["recv_beijing"] = get_beijing_now(anchor)
        entry["rtt_ms"] = (t_recv_perf - t_send_perf) * 1000.0

        json_response = json.loads(response_data.decode("utf-8"))
        code = json_response.get("code")
        data = json_response.get("data") or {}
        apply_result = data.get("apply_result") if isinstance(data, dict) else None
        deadline = data.get("deadline_format", "") if isinstance(data, dict) else ""

        entry["code"] = code
        entry["apply_result"] = apply_result
        entry["deadline"] = deadline

        if code == 0:
            if apply_result == 1:
                entry["status"] = "approved"
            elif apply_result == 3:
                entry["status"] = "quota_full"
            elif apply_result == 4:
                entry["status"] = "blocked"
            else:
                entry["status"] = "unknown_apply_result"
        elif code == 100001:
            entry["status"] = "request_error"
        elif code == 100003:
            entry["status"] = "possibly_approved"
        elif code is not None:
            entry["status"] = "unknown_code"
        else:
            entry["status"] = "no_code"
    except Exception as exc:
        if entry["recv_beijing"] is None:
            entry["recv_beijing"] = get_beijing_now(anchor)
        if entry["send_perf"] is not None and entry["rtt_ms"] is None:
            entry["rtt_ms"] = (time.perf_counter() - entry["send_perf"]) * 1000.0
        entry["status"] = "exception"
        entry["error"] = str(exc)

    results[index] = entry


def _format_outcome(entry: dict) -> tuple[str, str]:
    """Return (color, human_readable_message) for a worker result."""
    status = entry["status"]
    deadline = entry.get("deadline") or "?"
    if status == "approved":
        return Style.BRIGHT + Fore.GREEN, "APPROVED!"
    if status == "possibly_approved":
        return Fore.GREEN, "Possibly approved (code 100003)"
    if status == "quota_full":
        return Fore.YELLOW, f"Quota full (try {deadline})"
    if status == "blocked":
        return Fore.YELLOW, f"Blocked until {deadline}"
    if status == "request_error":
        return Fore.RED, "Request error (100001)"
    if status == "conn_error":
        return Fore.RED, "Connection error"
    if status == "unknown_apply_result":
        return Fore.YELLOW, f"Unknown apply_result: {entry.get('apply_result')}"
    if status == "unknown_code":
        return Fore.YELLOW, f"Unknown code: {entry.get('code')}"
    if status == "no_code":
        return Fore.RED, "No response code"
    return Fore.RED, f"Error: {entry.get('error') or status}"


def _print_burst_report(results: list[Optional[dict]], midnight_dt) -> None:
    """Print sorted per-thread timing & result table plus calibration summary."""
    print(Style.BRIGHT + Fore.CYAN + "\n" + "=" * 64)
    print("Thread   Sent            Recv            RTT      Result")
    print("-" * 64 + Style.RESET_ALL)

    valid = [r for r in results if r is not None]
    rtts = [r["rtt_ms"] for r in valid if r.get("rtt_ms") is not None]
    today_prefix = midnight_dt.strftime("%m/%d")

    approved_count = 0
    early_count = 0
    late_count = 0
    error_count = 0

    for entry in valid:
        tid = f"T-{entry['thread_id']:02d}"
        sent_str = entry["sent_beijing"].strftime("%H:%M:%S.%f")[:-3] if entry["sent_beijing"] else "---"
        recv_str = entry["recv_beijing"].strftime("%H:%M:%S.%f")[:-3] if entry["recv_beijing"] else "---"
        rtt_str = f"{entry['rtt_ms']:6.1f}ms" if entry["rtt_ms"] is not None else "   N/A  "
        color, msg = _format_outcome(entry)
        print(f"{tid:<8} {sent_str:<15} {recv_str:<15} {rtt_str:<8} {color}{msg}{Style.RESET_ALL}")

        status = entry["status"]
        if status in ("approved", "possibly_approved"):
            approved_count += 1
        elif status == "quota_full":
            if entry.get("deadline", "").startswith(today_prefix):
                early_count += 1
            else:
                late_count += 1
        elif status != "blocked":
            error_count += 1

    print(Style.BRIGHT + Fore.CYAN + "-" * 64 + Style.RESET_ALL)
    jitters = [
        (r["send_perf"] - r["fire_perf"]) * 1000.0
        for r in valid
        if r.get("send_perf") is not None and r.get("fire_perf") is not None
    ]
    rtt_summary = (
        f"min {min(rtts):.1f}ms | med {statistics.median(rtts):.1f}ms"
        if rtts else "N/A"
    )
    jitter_summary = f" | jitter max {max(jitters):.2f}ms" if jitters else ""
    print(
        f"[Summary] approved/possible={approved_count} | early({today_prefix})={early_count} "
        f"| late={late_count} | errors={error_count} | RTT: {rtt_summary}{jitter_summary}"
    )


def dispatch_burst(
    session: HTTP11Session,
    url: str,
    headers: dict,
    anchor: ClockAnchor,
    fire_perfs: list[float],
    results: list[Optional[dict]],
    method: str = "POST",
) -> None:
    """
    Pre-spawn all worker threads blocked on Events and release each from a single
    precision dispatcher loop to eliminate multi-thread GIL contention.
    """
    events = [threading.Event() for _ in fire_perfs]
    threads: list[threading.Thread] = []
    for idx, fp in enumerate(fire_perfs):
        t = threading.Thread(
            target=request_worker,
            args=(session, url, headers, anchor, events[idx], fp, idx, results, method),
        )
        t.start()
        threads.append(t)

    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        for idx, fp in enumerate(fire_perfs):
            sleep_until_perf(fp)
            events[idx].set()
    finally:
        if gc_was_enabled:
            gc.enable()

    for t in threads:
        t.join()


def run_bootloader_unlock(
    cookie_value: str,
    feed_time_shift: Optional[float],
    session: Optional[HTTP11Session] = None,
    device_id: Optional[str] = None,
) -> None:
    """
    Run the bootloader unlock process with pre-warmed BURST mode.

    Args:
        cookie_value: The authentication token.
        feed_time_shift: Custom delay in ms before midnight, or None for AUTO calibration.
        session: Optional existing HTTP11Session.
        device_id: Optional pre-generated device ID.
    """
    print_header()

    if session is None or device_id is None:
        device_id = device_id or generate_device_id()
        session = session or HTTP11Session()
        if not check_unlock_status(session, cookie_value, device_id):
            return

    anchor = sync_beijing_time()
    if anchor is None:
        print(Fore.RED + "[Error] " + Fore.WHITE + "Could not get Beijing time.")
        input("\nPress Enter to exit...")
        return

    midnight_dt, midnight_perf = get_next_beijing_midnight(anchor)
    mode_desc = "AUTO (live warm-RTT calibration)" if feed_time_shift is None else f"{feed_time_shift:.1f} ms before midnight"
    print(Fore.CYAN + "\n[Scheduler] " + Fore.WHITE + f"Target Beijing midnight: {midnight_dt.strftime('%Y-%m-%d %H:%M:%S')}")
    print(Fore.CYAN + "[Config] " + Fore.WHITE + f"Delay mode: {mode_desc}")
    print(Fore.YELLOW + "\n⏳ Waiting... Do not close this window.\n")

    headers = {
        "Cookie": f"new_bbs_serviceToken={cookie_value};versionCode=500411;versionName=5.4.11;deviceId={device_id};"
    }
    offsets = build_burst_offsets()
    results: list[Optional[dict]] = [None] * BURST_COUNT

    with _high_res_timer(), _android_wake_lock():
        if midnight_perf - time.perf_counter() > RESYNC_BEFORE_SEC + 5.0:
            sleep_until_perf(midnight_perf - RESYNC_BEFORE_SEC, spin_window=0.05)
            print(Fore.CYAN + "[Scheduler] " + Fore.WHITE + "Running T-30s NTP precision re-sync...")
            new_anchor = sync_beijing_time(quiet=False)
            if new_anchor is not None:
                if new_anchor.best_delay_ms <= anchor.best_delay_ms + 30.0:
                    anchor = new_anchor
                    midnight_perf = anchor.perf_at_anchor + (midnight_dt.timestamp() - anchor.utc_at_anchor)
                else:
                    print(
                        Fore.YELLOW + "[Sync] " + Fore.WHITE
                        + f"Keeping earlier NTP anchor (better delay: {anchor.best_delay_ms:.1f}ms "
                        + f"vs {new_anchor.best_delay_ms:.1f}ms)"
                    )

        if midnight_perf - time.perf_counter() > PREWARM_BEFORE_SEC:
            sleep_until_perf(midnight_perf - PREWARM_BEFORE_SEC, spin_window=0.05)

        warm_conns = session.prewarm_pool(PREWARM_URL, count=BURST_COUNT)
        warm_rtt = session.measure_warm_rtt(PREWARM_URL, samples=1)

        if feed_time_shift is not None:
            effective_delay_ms = feed_time_shift
        else:
            effective_delay_ms = compute_auto_delay(warm_rtt, warm_conns)

        warm_rtt_str = f"{warm_rtt:.1f} ms" if warm_rtt is not None else "N/A"
        print(
            Fore.GREEN + "[Pre-Warm] " + Fore.WHITE
            + f"{warm_conns}/{BURST_COUNT} TLS connections ready | warm RTT: {warm_rtt_str} "
            + f"| burst start: -{effective_delay_ms:.1f} ms"
        )

        t0_perf = midnight_perf - (effective_delay_ms / 1000.0)
        fire_perfs = [t0_perf + off / 1000.0 for off in offsets]

        if t0_perf - time.perf_counter() > SPAWN_BEFORE_SEC:
            sleep_until_perf(t0_perf - SPAWN_BEFORE_SEC, spin_window=0.05)

        print(Style.BRIGHT + Fore.YELLOW + f"\n🔥 Pre-spawning {BURST_COUNT} burst threads..." + Style.RESET_ALL)
        dispatch_burst(session, APPLY_URL, headers, anchor, fire_perfs, results, method="POST")

    _print_burst_report(results, midnight_dt)

    print(Fore.CYAN + "\n[Status] " + Fore.WHITE + "Checking final account status...")
    time.sleep(1.5)
    check_unlock_status(session, cookie_value, device_id, exit_on_terminal_state=False)

    print(Style.BRIGHT + Fore.CYAN + "\n" + "=" * 64)
    print("Done. Check the results above.")
    print("Your application may be approved even if some threads reported quota full or errors.")
    print("You can re-verify anytime with: python main.py --check")
    print("=" * 64 + Style.RESET_ALL)
    input("\nPress Enter to exit...")
