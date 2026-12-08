"""
Configuration module for feed time settings.
"""

from typing import Optional

DEFAULT_FEED_TIME_MS = 425


def get_feed_time_configuration() -> Optional[float]:
    """
    Get the feed time delay configuration from user input.

    Returns:
        Optional[float]: Custom delay in milliseconds, or None for AUTO calibration.
    """
    while True:
        try:
            print("The bootloader application will be sent before midnight (Beijing Time).")
            print("Example: 425 ms delay = burst starts at 23:59:59.575\n")
            print("Default: AUTO (measures warm latency ~2.6s before midnight and centers")
            print("         the 120ms sniper burst on Xiaomi's flip window, ~410-440 ms)")
            user_input = input("Enter delay in ms (or press Enter for AUTO): ").strip()

            if user_input == "":
                print("[Config] Using AUTO delay calibration\n")
                return None

            feed_time = float(user_input)
            print(f"[Config] Using custom: {feed_time} ms\n")
            return feed_time
        except ValueError:
            print("⚠️ Please enter a valid number.\n")
