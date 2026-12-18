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
    -e "s|__DEV_REPO__|$DEV_REPO|" "$HERE/Support/Info.plist" > "$APP/Contents/Info.plist"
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

echo "release bundling is not implemented yet" >&2
exit 1
