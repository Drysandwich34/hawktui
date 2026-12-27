#!/usr/bin/env sh
# Distro-agnostic installer for HawkTui (no root, no pip/PEP 668 issues).
set -eu

PREFIX="${HAWKTUI_PREFIX:-$HOME/.local}"
BIN_DIR="$PREFIX/bin"
SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"

if ! command -v python3 >/dev/null 2>&1; then
    echo "Error: python3 (3.9+) is required to install HawkTui." >&2
    exit 1
fi

python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' || {
    echo "Error: Python 3.9 or newer is required." >&2
    exit 1
}

python3 "$SCRIPT_DIR/scripts/build_zipapp.py"
mkdir -p "$BIN_DIR"
cp "$SCRIPT_DIR/dist/hawktui" "$BIN_DIR/hawktui"
chmod 755 "$BIN_DIR/hawktui"

echo "Installed HawkTui to $BIN_DIR/hawktui"
case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *)
        echo "Note: add $BIN_DIR to your PATH, e.g.:"
        echo "  export PATH=\"\$HOME/.local/bin:\$PATH\""
        ;;
esac
