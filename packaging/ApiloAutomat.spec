# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
import sys
from PyInstaller.utils.hooks import collect_all

# SPECPATH differs between PyInstaller versions/invocation styles; locate the
# project root by finding the expected source tree rather than assuming depth.
_spec_path = Path(SPECPATH).resolve()
_search_roots = [_spec_path, *_spec_path.parents]
ROOT = next(
    (candidate for candidate in _search_roots
     if (candidate / "source" / "Apilo_Automat_v9_chrome").is_dir()),
    _spec_path.parent,
)
SRC = ROOT / "source" / "Apilo_Automat_v9_chrome"
ICON = ROOT / "branding" / "PackPilot.ico"
MAC_ICON = ROOT / "branding" / "PackPilot.icns"
PNG_ICON = ROOT / "branding" / "PackPilot.png"

# Collect all UI libraries, their submodules and theme/image resources.
ttk_datas, ttk_binaries, ttk_hiddenimports = collect_all("ttkbootstrap")
ctk_datas, ctk_binaries, ctk_hiddenimports = collect_all("customtkinter")

# Include the Chrome extension and PackPilot icon in the frozen application.
datas = (
    [(str(SRC / "chrome_extension"), "chrome_extension"), (str(ICON), "."), (str(PNG_ICON), ".")]
    + ttk_datas + ctk_datas
)

a = Analysis(
    [str(SRC / "apilo_automat.py")],
    pathex=[str(SRC)],
    binaries=ttk_binaries + ctk_binaries,
    datas=datas,
    hiddenimports=["openpyxl", "xlrd", "http.server"] + ttk_hiddenimports + ctk_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="PackPilot",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(ICON) if sys.platform == "win32" else None,
    target_arch=(__import__("os").environ.get("PACKPILOT_TARGET_ARCH") if sys.platform == "darwin" else None),
)
if sys.platform == "darwin":
    app = BUNDLE(
        exe, a.binaries, a.datas,
        name="PackPilot.app",
        icon=str(MAC_ICON) if MAC_ICON.exists() else None,
        bundle_identifier="pl.packpilot.app",
    )
else:
    coll = COLLECT(
        exe, a.binaries, a.datas,
        strip=False,
        upx=False,
        name="PackPilot",
    )
