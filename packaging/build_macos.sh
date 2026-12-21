#!/usr/bin/env bash
# Build a distributable Read Paper for macOS: native Swift shell + frozen server, signed,
# notarized, stapled, in a .dmg. Run on an Apple Silicon Mac with Xcode installed.
#
# One-time setup (Apple Developer account):
#   1. Create a "Developer ID Application" certificate (Xcode ▸ Settings ▸ Accounts ▸ Manage
#      Certificates ▸ +) and check it shows up in:  security find-identity -v -p codesigning
#   2. Store notarization credentials in the keychain (app-specific password from appleid.apple.com):
#        xcrun notarytool store-credentials readpaper-notary \
#          --apple-id you@example.com --team-id TEAMID --password xxxx-xxxx-xxxx-xxxx
#
# Build:
#   SIGN_IDENTITY="Developer ID Application: Your Name (TEAMID)" NOTARY_PROFILE=readpaper-notary \
#     ./packaging/build_macos.sh
#
# Without SIGN_IDENTITY the app is ad-hoc signed: fine on this Mac, but other Macs will need
# right-click ▸ Open (or `xattr -dr com.apple.quarantine ReadPaper.app`).
# Optional: BUNDLE_ID (default com.readpaper.app).
#
# Output: dist/ReadPaper-<version>.dmg (and macos/build/ReadPaper.app).
# (Linux/Windows still use the pywebview launcher: build_linux.sh / build_windows.ps1.)
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="$(pwd)"

IDENTITY="${SIGN_IDENTITY:--}"
NOTARY_PROFILE="${NOTARY_PROFILE:-}"
if [[ -n "$NOTARY_PROFILE" && "$IDENTITY" == "-" ]]; then
  echo "error: notarization needs SIGN_IDENTITY (a Developer ID Application certificate)" >&2
  exit 1
fi

VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)"
APP="$REPO/macos/build/ReadPaper.app"
DIST="$REPO/dist"
DMG="$DIST/ReadPaper-$VERSION.dmg"
mkdir -p "$DIST"

SIGN_IDENTITY="$IDENTITY" "$REPO/macos/build.sh" --release

# Submit to Apple's notary service and fail loudly (with the log) unless it is Accepted.
notarize() {
  local file="$1" out id status
  echo "==> Notarizing $(basename "$file") (this can take a few minutes)"
  out="$(xcrun notarytool submit "$file" --keychain-profile "$NOTARY_PROFILE" --wait --output-format json)"
  id="$(python3 -c 'import json,sys;print(json.loads(sys.argv[1])["id"])' "$out")"
  status="$(python3 -c 'import json,sys;print(json.loads(sys.argv[1])["status"])' "$out")"
  if [[ "$status" != "Accepted" ]]; then
    echo "error: notarization $status for $file" >&2
    xcrun notarytool log "$id" --keychain-profile "$NOTARY_PROFILE" >&2 || true
    exit 1
  fi
}

if [[ -n "$NOTARY_PROFILE" ]]; then
  # Notarize + staple the app itself, so it also opens offline after being copied out of the dmg.
  ZIP="$DIST/ReadPaper-$VERSION-notarize.zip"
  ditto -c -k --keepParent "$APP" "$ZIP"
  notarize "$ZIP"
  rm -f "$ZIP"
  xcrun stapler staple "$APP"
fi

echo "==> Creating $(basename "$DMG")"
STAGING="$(mktemp -d)"
trap 'rm -rf "$STAGING"' EXIT
cp -R "$APP" "$STAGING/"
ln -s /Applications "$STAGING/Applications"
rm -f "$DMG"
hdiutil create -volname "Read Paper" -srcfolder "$STAGING" -ov -format UDZO "$DMG" >/dev/null

if [[ "$IDENTITY" != "-" ]]; then
  codesign --force --timestamp --sign "$IDENTITY" "$DMG"
fi
if [[ -n "$NOTARY_PROFILE" ]]; then
  notarize "$DMG"
  xcrun stapler staple "$DMG"
  spctl --assess --type open --context context:primary-signature -vv "$DMG"
  spctl --assess --type execute -vv "$APP"
fi

echo
echo "Built $DMG ($(du -h "$DMG" | cut -f1))"
if [[ "$IDENTITY" == "-" ]]; then
  echo "Note: ad-hoc signed, not notarized — other Macs will need right-click ▸ Open."
fi
