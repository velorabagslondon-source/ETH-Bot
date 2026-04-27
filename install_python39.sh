#!/usr/bin/env bash
# =============================================================================
# install_python39.sh
#
# Installs Python 3.9.13 on macOS High Sierra (10.13) using the official
# python.org installer (the only reliable method for this old OS).
#
# Run ONCE before create_dmg.sh.
# =============================================================================

set -euo pipefail
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
BLUE='\033[0;34m'; RESET='\033[0m'; BOLD='\033[1m'
log()  { echo -e "${GREEN}[✔]${RESET} $*"; }
warn() { echo -e "${YELLOW}[!]${RESET} $*"; }
err()  { echo -e "${RED}[✘]${RESET} $*"; exit 1; }

echo -e "${BOLD}${BLUE}═══ Python 3.9 Installer for macOS High Sierra ═══${RESET}"
echo ""

# Check macOS version
MACOS_VER=$(sw_vers -productVersion)
log "macOS: $MACOS_VER"

# Check if Python 3.9 already installed
if command -v python3.9 &>/dev/null; then
    ver=$(python3.9 --version 2>&1)
    log "$ver is already installed at $(which python3.9)"
    echo "You're all set! Run ./create_dmg.sh next."
    exit 0
fi

# Python 3.9.13 is the last 3.9.x — works on High Sierra
PY_URL="https://www.python.org/ftp/python/3.9.13/python-3.9.13-macos11.pkg"
PKG_FILE="/tmp/python-3.9.13-macos11.pkg"

warn "This will download ~30 MB from python.org"
echo ""

# Download
log "Downloading Python 3.9.13…"
if command -v curl &>/dev/null; then
    curl -L --progress-bar "$PY_URL" -o "$PKG_FILE"
elif command -v wget &>/dev/null; then
    wget -q --show-progress "$PY_URL" -O "$PKG_FILE"
else
    err "Neither curl nor wget found. Download manually:
  $PY_URL
Then double-click the .pkg to install, and re-run this script."
fi

# Install
log "Installing (requires your admin password)…"
sudo installer -pkg "$PKG_FILE" -target / -verboseR 2>&1 | tail -5
rm -f "$PKG_FILE"

# Verify
if command -v python3.9 &>/dev/null; then
    log "$(python3.9 --version) installed successfully!"
    echo ""
    echo "Next step:  ./create_dmg.sh"
else
    err "Installation may have failed.
Try opening the .pkg manually from python.org."
fi
