"""
Time synchronization module.
Provides high-precision Beijing time synchronization using multi-server NTP
and a monotonic perf_counter clock anchor.
"""

import statistics
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

import ntplib
import pytz
from colorama import Fore

NTP_SERVERS = [
    "pool.ntp.org",
    "time.cloudflare.com",
    "time.google.com",
    "ntp0.ntp-servers.net",
    "ntp1.ntp-servers.net",
    "ntp2.ntp-servers.net",
    "ntp3.ntp-servers.net",
]

BEIJING_TZ = pytz.timezone("Asia/Shanghai")


@dataclass
class ClockAnchor:
    """Monotonic clock anchor bound to true UTC epoch seconds from NTP."""

    utc_at_anchor: float
    perf_at_anchor: float
    offset_sec: float
    best_delay_ms: float
    samples_used: int


def sync_beijing_time(max_samples: int = 4, quiet: bool = False) -> Optional[ClockAnchor]:
    """
    Synchronize with multiple NTP servers and return a monotonic ClockAnchor.

    Args:
        max_samples: Maximum number of successful NTP responses to collect.
        quiet: Suppress console output when True.

    Returns:
        ClockAnchor if at least one server responded, None otherwise.
    """
    client = ntplib.NTPClient()
    samples: list[tuple[float, float, float, float]] = []

    if not quiet:
        print(Fore.YELLOW + "\n[Sync] " + Fore.WHITE + "Synchronizing time via NTP servers...")

    for server in NTP_SERVERS:
        if len(samples) >= max_samples:
            break
        try:
            response = client.request(server, version=3, timeout=2)
            now_perf = time.perf_counter()
            now_sys = time.time()
            sample_utc = now_sys + response.offset
            samples.append((response.delay, response.offset, sample_utc, now_perf))
        except Exception as e:
            if not quiet:
                print(Fore.RED + "[Sync] " + Fore.WHITE + f"{server} failed: {e}")

    if not samples:
        print(Fore.RED + "[Error] " + Fore.WHITE + "Could not connect to any NTP server.")
        return None

    samples.sort(key=lambda s: s[0])
    top = samples[:3]

    anchor_perf = time.perf_counter()
    utc_projs = [sample_utc + (anchor_perf - sample_perf) for _, _, sample_utc, sample_perf in top]
    utc_at_anchor = statistics.median(utc_projs)
    offset_sec = statistics.median(offset for _, offset, _, _ in top)
    best_delay_ms = top[0][0] * 1000.0

    anchor = ClockAnchor(
        utc_at_anchor=utc_at_anchor,
        perf_at_anchor=anchor_perf,
        offset_sec=offset_sec,
        best_delay_ms=best_delay_ms,
        samples_used=len(top),
    )

    if not quiet:
        beijing_now = get_beijing_now(anchor)
        print(
            Fore.GREEN + "[Sync] " + Fore.WHITE
            + f"Beijing time: {beijing_now.strftime('%Y-%m-%d %H:%M:%S.%f')} "
            + f"(NTP delay {best_delay_ms:.1f}ms, PC offset {offset_sec * 1000:+.1f}ms, {len(top)} servers)"
        )

    return anchor


def get_beijing_now(anchor: ClockAnchor) -> datetime:
    """Return current estimated Beijing datetime from a ClockAnchor."""
    utc_now = anchor.utc_at_anchor + (time.perf_counter() - anchor.perf_at_anchor)
    return datetime.fromtimestamp(utc_now, timezone.utc).astimezone(BEIJING_TZ)


def get_next_beijing_midnight(anchor: ClockAnchor) -> tuple[datetime, float]:
    """
    Compute the upcoming Beijing midnight datetime and its target perf_counter timestamp.
    """
    now_beijing = get_beijing_now(anchor)
    midnight_beijing = (now_beijing + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    midnight_perf = anchor.perf_at_anchor + (midnight_beijing.timestamp() - anchor.utc_at_anchor)
    return midnight_beijing, midnight_perf


def sleep_until_perf(target_perf: float, spin_window: float = 0.005) -> None:
    """
    Sleep precisely until target_perf using coarse sleeps followed by
    GIL-releasing yields so worker threads are never starved.
    """
    while True:
        remaining = target_perf - time.perf_counter()
        if remaining <= 0:
            break
        if remaining > 0.5:
            time.sleep(min(0.5, remaining - 0.4))
        elif remaining > 0.02:
            time.sleep(min(0.01, remaining - 0.015))
        elif remaining > spin_window:
            time.sleep(min(0.002, remaining - spin_window))
        else:
            time.sleep(0)
