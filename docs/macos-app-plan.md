# Native macOS app — plan

**Status:** phases 0–4 and the icon are done (branch `adapt-macos`). Still open: running a
real Developer ID signing + notarization (needs the certificate on this Mac) and Sparkle
updates. Keychain: done on branch `cloud-sync` (the at-rest encryption key for API keys and the
Google token).

Goal: ship Read Paper as a signed, notarized `ReadPaper.app` (Swift/SwiftUI shell around the
existing FastAPI server) that I and a few trusted people can run locally. The web/Docker
deployment keeps working unchanged: every desktop behavior is behind `READPAPER_DESKTOP=1`.

Decisions: Swift/SwiftUI shell · backends = Claude API + local Claude Code CLI (Codex not
bundled) · Developer ID signing + notarization · **macOS 14+**, **arm64 only** · tool Python via
a managed venv created on first run.

## Architecture

```
ReadPaper.app (Swift/SwiftUI, hardened runtime, NOT sandboxed — the AI tools need the shell)
├─ Contents/MacOS/ReadPaper          Swift: window, menus, downloads, notifications, server lifecycle
└─ Contents/Resources/
   ├─ server/readpaper-server        PyInstaller *onedir* build of server_main.py (headless)
   └─ uv                             bundled uv, used to create the tool venv
~/Library/Application Support/ReadPaper/   DB, uploads, notes, workspace, tool venv
~/Library/Logs/ReadPaper/server.log        server stdout/stderr
```

Swift launches `readpaper-server` as a child bound to `127.0.0.1` and shows it in a `WKWebView`.

### Desktop-mode contract (Swift ⇄ server)

Env vars Swift passes to the server:

| Var | Meaning |
| --- | --- |
| `READPAPER_DESKTOP=1` | enable desktop mode |
| `READPAPER_DESKTOP_TOKEN` | random per-launch secret (required in desktop mode) |
| `PORT` | preferred port (persisted by Swift so the origin — and `localStorage` — is stable) |
| `READPAPER_PARENT_PID` | server exits when this pid dies (no orphaned servers) |
| `QA_DATA_DIR` | `~/Library/Application Support/ReadPaper` |
| `READPAPER_TOOLS_VENV` | venv whose `bin/` is prepended to the AI tools' `PATH` |
| `PATH` | the user's login-shell PATH (Finder-launched apps get a minimal one) |

Protocol:
1. Server binds `PORT` (or a free port if taken) and prints `READPAPER_READY <port>` on stdout.
2. Swift loads `http://127.0.0.1:<port>/desktop/bootstrap?token=<token>`; the server sets an
   `HttpOnly; SameSite=Strict` cookie and redirects to `/`.
3. Every request except `/desktop/bootstrap` and `/api/health` requires that cookie (or an
   `X-Desktop-Token` header). Blocks other local processes, other web pages, and DNS rebinding
   from driving a server that has shell-exec tools.
4. `/api/auth/status` reports `desktop: true`; the frontend then runs the "Local" backend
   server-side (no bridge) and uses native hooks when `window.webkit.messageHandlers.native` exists.

## Phases

### Phase 0 — Python desktop mode (pytest-covered)
- `server_main.py` headless entry point (contract above).
- `app/desktop.py`: token middleware, `/desktop/bootstrap`, `/api/health`.
- "Local" backend runs server-side in desktop mode: `app/runners/claude_cli.py` spawns
  `claude -p --output-format stream-json`; translator shared with `bridge/server.py` via the
  stdlib-only `app/runners/claude_code_stream.py`. `/api/local-claude/status` replaces the
  bridge health check.
- `READPAPER_TOOLS_VENV` config used by both Claude runners.

### Phase 1 — Swift shell MVP (`macos/`, SwiftPM package + `macos/build.sh` bundler)
- SwiftUI app + `WKWebView` (`NSViewRepresentable`), persistent `WKWebsiteDataStore.default()`.
- `ServerController`: dev = `uv run python server_main.py` in the repo; release = bundled binary.
  Parses `READPAPER_READY`, logs to `~/Library/Logs/ReadPaper/`, terminates child on quit.
- Stable port in `UserDefaults`; login-shell PATH resolution (`zsh -lic 'echo $PATH'`).
- Dev builds (`./build.sh`) are `ReadPaper Dev.app` with bundle id `<id>.dev` and their own data
  folder (`Application Support/ReadPaper Dev`), so testing from source never touches real data.
- SwiftPM instead of an Xcode project: no extra tooling, diffable, still opens in Xcode.

### Phase 2 — Web-platform parity
- `WKDownloadDelegate` + save panel (exports, file downloads).
- `runOpenPanel` for `<input type=file>`.
- `native` script-message bridge → `UNUserNotificationCenter`; `app.js` shim falls back to the
  web `Notification` API. Allow media autoplay (chime).
- External links → default browser. Menus: Open PDF… (⌘O → `/api/batch-upload`), Reload (⌘R),
  Show Data Folder, Show Server Log, Settings (⌘,). Drop PDFs on window / Dock icon.

### Phase 3 — Tool Python
- First run (or tools list changed): bundled `uv` creates `Application Support/ReadPaper/venv`
  and installs the `[tools]` extra; progress sheet in Swift. Needs network once.

### Phase 4 — Packaging & distribution
- `packaging/server.spec` (onedir, no UI deps).
- `packaging/build_macos_app.sh`: PyInstaller → `xcodebuild` (copies server + uv into
  Resources) → inside-out `codesign --options runtime` with entitlements
  (`allow-unsigned-executable-memory`, `disable-library-validation`) using the Developer ID
  Application cert → `notarytool submit --wait` → `stapler staple` → `.dmg`.

### Phase 5 — Polish
- ✅ App icon (`macos/scripts/make_icon.swift` → `macos/Support/AppIcon.icns`).
- Optional: Sparkle updates (not done). API keys and the Google token are encrypted at rest with a
  key the app keeps in the Keychain (`Keychain.swift` → `READPAPER_SECRET_KEY`, see docs/sync-plan.md).
- `desktop.py` / pywebview / `packaging/readpaper.spec` are kept: Linux and Windows builds still use them.
