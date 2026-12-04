#!/usr/bin/env bash
set -euo pipefail

REPO_URL="${MIBOOT_REPO_URL:-https://github.com/XDisWizz/xiaomi-bootloader-unlocker.git}"
INSTALL_DIR="${MIBOOT_DIR:-$HOME/MiBoot}"
BIN_DIR="${PREFIX:-$HOME/.local}/bin"

echo "========================================"
echo " MiBoot Termux Installer"
echo "========================================"

if command -v pkg >/dev/null 2>&1; then
    echo "[1/5] Installing Python and Git..."
    pkg update -y
    pkg install -y python git
else
    echo "[1/5] Checking Python and Git..."
    command -v python3 >/dev/null 2>&1 || command -v python >/dev/null 2>&1 || { echo "Python not found."; exit 1; }
    command -v git >/dev/null 2>&1 || { echo "Git not found."; exit 1; }
fi

PYTHON_BIN="python"
if ! command -v python >/dev/null 2>&1 && command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="python3"
fi

echo "[2/5] Fetching repository into $INSTALL_DIR..."
if [ -d "$INSTALL_DIR/.git" ]; then
    git -C "$INSTALL_DIR" pull --ff-only
else
    rm -rf "$INSTALL_DIR"
    git clone "$REPO_URL" "$INSTALL_DIR"
fi

echo "[3/5] Setting up isolated virtual environment..."
"$PYTHON_BIN" -m venv "$INSTALL_DIR/.venv"
"$INSTALL_DIR/.venv/bin/python" -m pip install --upgrade pip -q
"$INSTALL_DIR/.venv/bin/pip" install -r "$INSTALL_DIR/termux/requirements-termux.txt"

echo "[4/5] Creating miboot shortcuts in $BIN_DIR..."
mkdir -p "$BIN_DIR"

cat > "$BIN_DIR/miboot" << EOF
#!/usr/bin/env bash
exec "$INSTALL_DIR/.venv/bin/python" "$INSTALL_DIR/main.py" "\$@"
EOF

cat > "$BIN_DIR/miboot-check" << EOF
#!/usr/bin/env bash
exec "$INSTALL_DIR/.venv/bin/python" "$INSTALL_DIR/main.py" --check "\$@"
EOF

cat > "$BIN_DIR/miboot-uninstall" << EOF
#!/usr/bin/env bash
exec bash "$INSTALL_DIR/termux/uninstall.sh" "\$@"
EOF

chmod +x "$BIN_DIR/miboot" "$BIN_DIR/miboot-check" "$BIN_DIR/miboot-uninstall"

echo "[5/5] Installation complete!"
echo ""
echo "Next steps:"
echo "  1) On PC run:       python main.py --export-session"
echo "  2) In Termux run:   miboot --import"
echo "  3) Check status:    miboot-check"
echo "  4) Run at 16:55:    miboot   (press Enter for AUTO)"
echo "  5) Uninstall all:   miboot-uninstall"
echo ""
