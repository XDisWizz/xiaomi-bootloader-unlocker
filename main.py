"""
Xiaomi Bootloader Unlock Tool
Automated bootloader unlock application with NTP time sync and millisecond precision.
"""

import argparse
import sys

__version__ = "2.3.0"
__author__ = "mobilteknolojileri"


def parse_arguments() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description='Xiaomi Bootloader Unlock Tool - Automated unlock application with NTP time sync',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''
Examples:
  python main.py                  # Interactive mode (Enter = AUTO warm-RTT delay)
  python main.py --delay 220      # Use custom 220ms delay
  python main.py --check          # Check account unlock status and exit
  python main.py --export-session # Export Helium session string for Termux
  python main.py --import         # Import MIBOOT1:... session string on Termux
  python main.py --fresh          # Clear saved login profile first
        '''
    )
    parser.add_argument(
        '-d', '--delay',
        type=float,
        default=None,
        metavar='MS',
        help='Delay in milliseconds before midnight (default: auto from live warm latency)'
    )
    parser.add_argument(
        '--browser',
        type=str,
        default=None,
        metavar='PATH',
        help='Path to Helium browser executable (auto-detected by default)'
    )
    parser.add_argument(
        '--fresh',
        action='store_true',
        help='Clear saved login profile before opening browser / prompting'
    )
    parser.add_argument(
        '--check',
        action='store_true',
        help='Check account unlock status and exit without waiting for midnight'
    )
    parser.add_argument(
        '--export-session',
        action='store_true',
        help='Export local Helium Xiaomi session for Termux import (never written to logs)'
    )
    parser.add_argument(
        '--import',
        dest='import_session',
        nargs='?',
        const='',
        default=None,
        metavar='BUNDLE',
        help='Import MIBOOT1:... session bundle (for Termux/Android)'
    )
    parser.add_argument(
        '-v', '--version',
        action='version',
        version=f'%(prog)s {__version__}'
    )
    return parser.parse_args()


def main() -> None:
    """Main entry point for the application."""
    args = parse_arguments()

    # Handle session export/import BEFORE setup_logging() so tokens are never logged.
    if args.export_session:
        from auth import export_session_from_helium
        try:
            bundle = export_session_from_helium(browser_path=args.browser)
        except Exception as exc:
            print(f"❌ {exc}")
            sys.exit(1)
        print("⚠️  Keep this session string private (valid ~30 days). Clear terminal after copying.\n")
        print("In Termux run:  miboot --import\n")
        print(bundle)
        return

    if args.import_session is not None:
        from auth_termux import import_session_interactive
        try:
            import_session_interactive(args.import_session or None)
        except Exception as exc:
            print(f"❌ {exc}")
            sys.exit(1)
        return

    from logger import setup_logging
    log_path = setup_logging()
    print(f"📝 Log file: {log_path}\n")

    from auth import authenticate_user
    from bootloader import run_bootloader_unlock
    from config import get_feed_time_configuration
    from device import generate_device_id
    from http_session import HTTP11Session
    from status_checker import check_unlock_status

    token = authenticate_user(browser_path=args.browser, fresh=args.fresh)
    session = HTTP11Session()
    device_id = generate_device_id()

    if args.check:
        check_unlock_status(session, token, device_id, exit_on_terminal_state=False)
        return

    if not check_unlock_status(session, token, device_id):
        return

    if args.delay is not None:
        feed_time_shift = args.delay
        print(f"[Config] Using custom delay: {feed_time_shift} ms\n")
    else:
        feed_time_shift = get_feed_time_configuration()

    run_bootloader_unlock(token, feed_time_shift, session=session, device_id=device_id)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n[Exit] Operation cancelled by user.")
        sys.exit(0)
