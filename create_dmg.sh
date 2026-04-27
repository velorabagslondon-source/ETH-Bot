#!/usr/bin/env bash
# =============================================================================
# create_dmg.sh — Build ETH Signal Bot macOS .app + .dmg
#
# Run this script on your Mac (High Sierra 10.13 compatible).
# It will:
#   1. Check Python 3.9
#   2. Install py2app + all dependencies
#   3. Build the .app bundle via py2app
#   4. Create a .dmg installer
#
# Usage:
#   chmod +x create_dmg.sh
#   ./create_dmg.sh
#
# Output: ETHSignalBot.dmg  (in this folder)
# =============================================================================

set -euo pipefail

# ── Colors ───────────────────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
BLUE='\033[0;34m'; RESET='\033[0m'; BOLD='\033[1m'

log()  { echo -e "${GREEN}[✔]${RESET} $*"; }
warn() { echo -e "${YELLOW}[!]${RESET} $*"; }
err()  { echo -e "${RED}[✘]${RESET} $*"; exit 1; }
hdr()  { echo -e "\n${BOLD}${BLUE}══ $* ══${RESET}"; }

hdr "ETH Signal Bot — macOS DMG Builder"

# ── Step 1: Check macOS ───────────────────────────────────────────────────────
MACOS_VER=$(sw_vers -productVersion)
log "macOS version: $MACOS_VER"

# ── Step 2: Locate Python 3.9 ────────────────────────────────────────────────
hdr "Locating Python 3.9"

PYTHON=""
for candidate in python3.9 python3 python; do
    if command -v "$candidate" &>/dev/null; then
        ver=$("$candidate" --version 2>&1 | awk '{print $2}')
        major=$(echo "$ver" | cut -d. -f1)
        minor=$(echo "$ver" | cut -d. -f2)
        if [ "$major" -eq 3 ] && [ "$minor" -ge 9 ]; then
            PYTHON="$candidate"
            log "Using $PYTHON ($ver)"
            break
        fi
    fi
done

if [ -z "$PYTHON" ]; then
    err "Python 3.9+ not found.
Install it from: https://www.python.org/downloads/release/python-3913/
Then re-run this script."
fi

# ── Step 3: Create virtualenv ─────────────────────────────────────────────────
hdr "Setting up virtual environment"

VENV_DIR="$(pwd)/.build_venv"
if [ -d "$VENV_DIR" ]; then
    warn "Removing existing build venv…"
    rm -rf "$VENV_DIR"
fi

"$PYTHON" -m venv "$VENV_DIR"
source "$VENV_DIR/bin/activate"
log "Virtual env: $VENV_DIR"

# Upgrade pip silently
pip install --upgrade pip --quiet

# ── Step 4: Install dependencies ──────────────────────────────────────────────
hdr "Installing dependencies"

pip install --quiet -r requirements.txt
pip install --quiet "py2app==0.28.8"

log "All dependencies installed"

# ── Step 5: Generate placeholder icon if none exists ─────────────────────────
hdr "Checking icon"

mkdir -p resources
if [ ! -f "resources/icon.icns" ]; then
    warn "No icon.icns found — generating a placeholder…"
    # Create a simple PNG then convert to icns using sips (built into macOS)
    ICON_PNG="resources/_icon_tmp.png"

    # Use Python Pillow to make a simple icon PNG
    python3 - <<'PYEOF'
try:
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGBA", (512, 512), (31, 111, 235, 255))
    draw = ImageDraw.Draw(img)
    draw.ellipse([40, 40, 472, 472], fill=(15, 30, 60, 255))
    # Draw "ETH" text
    draw.text((140, 180), "⚡", fill=(255, 255, 255, 255))
    img.save("resources/_icon_tmp.png")
    print("Pillow icon created")
except Exception:
    # Pillow not available — make a solid color png via sips-compatible method
    import struct, zlib
    def make_png(w, h, color):
        def chunk(name, data):
            c = zlib.crc32(name + data) & 0xffffffff
            return struct.pack('>I', len(data)) + name + data + struct.pack('>I', c)
        raw = b''
        for _ in range(h):
            raw += b'\x00' + bytes(color) * w
        compressed = zlib.compress(raw)
        return (b'\x89PNG\r\n\x1a\n'
                + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
                + chunk(b'IDAT', compressed)
                + chunk(b'IEND', b''))
    with open("resources/_icon_tmp.png", "wb") as f:
        f.write(make_png(512, 512, [31, 111, 235]))
    print("Basic PNG icon created")
PYEOF

    # Build .iconset
    ICONSET="resources/icon.iconset"
    mkdir -p "$ICONSET"
    for size in 16 32 64 128 256 512; do
        sips -z $size $size "$ICON_PNG" --out "$ICONSET/icon_${size}x${size}.png" &>/dev/null
        double=$((size * 2))
        if [ $double -le 512 ]; then
            sips -z $double $double "$ICON_PNG" --out "$ICONSET/icon_${size}x${size}@2x.png" &>/dev/null
        fi
    done
    iconutil -c icns "$ICONSET" -o resources/icon.icns
    rm -rf "$ICONSET" "$ICON_PNG"
    log "icon.icns generated"
else
    log "Found resources/icon.icns"
fi

# ── Step 6: Clean previous build ──────────────────────────────────────────────
hdr "Cleaning previous builds"
rm -rf build dist
log "Cleaned"

# ── Step 7: Build .app with py2app ────────────────────────────────────────────
hdr "Building .app bundle (this takes 2–5 minutes…)"

python setup.py py2app 2>&1 | tee /tmp/py2app_build.log

APP_PATH="dist/ETHSignalBot.app"
if [ ! -d "$APP_PATH" ]; then
    err "py2app build failed. See /tmp/py2app_build.log for details."
fi
log ".app built: $APP_PATH"

# ── Step 8: Copy runtime assets into .app ─────────────────────────────────────
hdr "Copying runtime assets into .app"

RES="$APP_PATH/Contents/Resources"
cp -n .env.example "$RES/.env.example" 2>/dev/null || true
mkdir -p "$RES/data" "$RES/logs"
log "Assets copied"

# ── Step 9: Create the DMG ────────────────────────────────────────────────────
hdr "Creating DMG"

DMG_NAME="ETHSignalBot.dmg"
DMG_TMP="ETHSignalBot_rw.dmg"
VOL_NAME="ETH Signal Bot"

rm -f "$DMG_NAME" "$DMG_TMP"

# Create a staging folder
STAGING="$(pwd)/.dmg_staging"
rm -rf "$STAGING"
mkdir "$STAGING"
cp -R "$APP_PATH" "$STAGING/"

# Symlink to /Applications
ln -s /Applications "$STAGING/Applications"

# Create writable DMG from staging
hdiutil create \
    -volname "$VOL_NAME" \
    -srcfolder "$STAGING" \
    -ov \
    -format UDRW \
    -fs HFS+ \
    "$DMG_TMP" \
    &>/dev/null

# Convert to compressed read-only DMG
hdiutil convert "$DMG_TMP" \
    -format UDZO \
    -imagekey zlib-level=9 \
    -o "$DMG_NAME" \
    &>/dev/null

rm -f "$DMG_TMP"
rm -rf "$STAGING"

log "DMG created: $(pwd)/$DMG_NAME"

# ── Step 10: Cleanup venv ─────────────────────────────────────────────────────
deactivate

# ── Done ─────────────────────────────────────────────────────────────────────
hdr "Done"
echo ""
echo -e "  ${GREEN}${BOLD}✔ ETHSignalBot.dmg is ready!${RESET}"
echo ""
echo "  To install:"
echo "    1. Double-click ETHSignalBot.dmg"
echo "    2. Drag ETH Signal Bot → Applications"
echo "    3. Right-click the app → Open (first launch needs Gatekeeper bypass)"
echo "    4. Complete the setup wizard to enter your API keys"
echo ""
echo "  Dashboard will be at:  http://localhost:8080"
echo ""
