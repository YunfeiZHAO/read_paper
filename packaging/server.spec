# PyInstaller spec for the headless server embedded in the native macOS app
# (macos/build.sh --release copies dist/readpaper-server into ReadPaper.app/Contents/Resources/server).
#
# onedir, not onefile: onefile re-extracts to a temp dir on every launch (slow) and its payload
# can't be code-signed/notarized properly. No UI toolkit here — the Swift shell owns the window.
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).resolve().parent

# app.config.BASE_DIR is sys._MEIPASS when frozen, so templates/ and static/ go at its root.
datas = [
    (str(ROOT / "templates"), "templates"),
    (str(ROOT / "static"), "static"),
]

hiddenimports = (
    collect_submodules("app")
    + collect_submodules("uvicorn")
    + collect_submodules("anthropic")
)

a = Analysis(
    [str(ROOT / "server_main.py")],
    pathex=[str(ROOT)],
    datas=datas,
    hiddenimports=hiddenimports,
    # Codex needs an external CLI + account pool (not bundled); pywebview/tk are unused here.
    excludes=["sub_pool_client", "webview", "tkinter", "PyInstaller"],
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="readpaper-server",
    console=True,  # a child process of the Swift app; stdout carries READPAPER_READY
    target_arch="arm64",
)

coll = COLLECT(exe, a.binaries, a.datas, name="readpaper-server")
