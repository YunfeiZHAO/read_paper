#!/usr/bin/env bash
# Build the native macOS app bundle.
#
#   ./build.sh            development build: debug Swift binary; the server runs from this repo
#                         via `uv run python server_main.py` (edit Python/JS, then ⌘R / Restart Server)
#   ./build.sh --release  self-contained build: frozen server + uv inside the bundle
#
# Output: macos/build/ReadPaper.app (dev: "ReadPaper Dev.app"). Signing/notarization for
# distribution: see ../packaging/build_macos_app.sh.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
MODE="dev"
[[ "${1:-}" == "--release" ]] && MODE="release"

VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$REPO/pyproject.toml" | head -1)"
BUILD_NUMBER="${BUILD_NUMBER:-$(git -C "$REPO" rev-list --count HEAD 2>/dev/null || echo 1)}"
BUNDLE_ID="${BUNDLE_ID:-com.readpaper.app}"

if [[ "$MODE" == "dev" ]]; then
  APP_NAME="ReadPaper Dev"
  BUNDLE_ID="$BUNDLE_ID.dev"
  DEV_REPO="$REPO"
  SWIFT_CONFIG="debug"
else
  APP_NAME="ReadPaper"
  DEV_REPO=""
  SWIFT_CONFIG="release"
fi

APP="$HERE/build/$APP_NAME.app"
echo "==> Building $APP_NAME $VERSION ($BUILD_NUMBER), $MODE"

swift build --package-path "$HERE" -c "$SWIFT_CONFIG" --arch arm64
BIN_DIR="$(swift build --package-path "$HERE" -c "$SWIFT_CONFIG" --arch arm64 --show-bin-path)"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN_DIR/ReadPaper" "$APP/Contents/MacOS/ReadPaper"
sed -e "s|__BUNDLE_ID__|$BUNDLE_ID|" -e "s|__VERSION__|$VERSION|" -e "s|__BUILD__|$BUILD_NUMBER|" \
    -e "s|__DEV_REPO__|$DEV_REPO|" \
    -e "s|__GOOGLE_CLIENT_ID__|${GOOGLE_OAUTH_CLIENT_ID:-}|" -e "s|__GOOGLE_CLIENT_SECRET__|${GOOGLE_OAUTH_CLIENT_SECRET:-}|" \
    "$HERE/Support/Info.plist" > "$APP/Contents/Info.plist"
plutil -lint "$APP/Contents/Info.plist" >/dev/null

# Packages for the AI's tool venv, from pyproject's [tools] extra (single source of truth).
uv run --no-project --python 3.12 python - "$REPO/pyproject.toml" > "$APP/Contents/Resources/tools-requirements.txt" <<'PY'
import sys, tomllib
with open(sys.argv[1], "rb") as f:
    print("\n".join(tomllib.load(f)["project"]["optional-dependencies"]["tools"]))
PY

if [[ -f "$HERE/Support/AppIcon.icns" ]]; then
  cp "$HERE/Support/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"
fi

if [[ "$MODE" == "dev" ]]; then
  # Ad-hoc signature: enough for notifications and Gatekeeper on this Mac.
  codesign --force --sign - --entitlements "$HERE/Support/ReadPaper.entitlements" "$APP"
  echo "==> $APP"
  echo "    open \"$APP\""
  exit 0
fi

# ── Release: embed the frozen server and uv, then sign everything inside-out ─────────────
PYI="$HERE/build/pyinstaller"
echo "==> Freezing the server with PyInstaller"
(cd "$REPO" && uv run --with "pyinstaller>=6" pyinstaller --noconfirm --clean \
    --distpath "$PYI/dist" --workpath "$PYI/work" packaging/server.spec)
cp -R "$PYI/dist/readpaper-server" "$APP/Contents/Resources/server"

# uv creates the AI tool venv on first launch (see ToolsSetup.swift) and is on the tools' PATH.
UV_BIN="${UV_BIN:-$(command -v uv)}"
mkdir -p "$APP/Contents/Resources/bin"
cp "$(python3 -c 'import os,sys;print(os.path.realpath(sys.argv[1]))' "$UV_BIN")" "$APP/Contents/Resources/bin/uv"
lipo -archs "$APP/Contents/Resources/bin/uv" | grep -q arm64 || { echo "uv is not arm64" >&2; exit 1; }

# SIGN_IDENTITY: "Developer ID Application: Name (TEAMID)" for distribution, "-" (ad-hoc) otherwise.
IDENTITY="${SIGN_IDENTITY:--}"
SIGN_FLAGS=(--force --options runtime)
[[ "$IDENTITY" != "-" ]] && SIGN_FLAGS+=(--timestamp)
sign() { codesign "${SIGN_FLAGS[@]}" --sign "$IDENTITY" "$@"; }

echo "==> Signing with identity: $IDENTITY"
# 1. Every nested Mach-O (Python extension modules, dylibs) — deepest first.
while IFS= read -r -d '' f; do
  if file -b "$f" | grep -q "Mach-O"; then sign "$f"; fi
done < <(find "$APP/Contents/Resources/server/_internal" -type f -print0 | sort -rz)
# 2. Executables that need the hardened-runtime exceptions for an embedded interpreter.
sign --entitlements "$HERE/Support/Server.entitlements" "$APP/Contents/Resources/server/readpaper-server"
sign "$APP/Contents/Resources/bin/uv"
# 3. The app itself (seals Resources/, including the code signed above).
sign --entitlements "$HERE/Support/ReadPaper.entitlements" "$APP"

codesign --verify --deep --strict "$APP"
echo "==> $APP ($(du -sh "$APP" | cut -f1))"
