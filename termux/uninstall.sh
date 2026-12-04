#!/usr/bin/env bash
set -euo pipefail

INSTALL_DIR="${MIBOOT_DIR:-$HOME/MiBoot}"
SESSION_FILE="$HOME/.miboot_session.json"
BIN_DIR="${PREFIX:-$HOME/.local}/bin"

echo "Removing MiBoot from Termux..."
rm -rf "$INSTALL_DIR"
rm -f "$SESSION_FILE"
rm -f "$BIN_DIR/miboot" "$BIN_DIR/miboot-check" "$BIN_DIR/miboot-uninstall"

echo "MiBoot, saved session, virtual environment, and shortcuts have been completely removed."
