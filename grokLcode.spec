# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for grokLcode — single-file Windows exe."""

from PyInstaller.utils.hooks import collect_all

block_cipher = None

datas = [
    ("turnstilePatch", "turnstilePatch"),
    ("config.example.json", "."),
    ("ui_guide.py", "."),
]

binaries = []
hiddenimports = [
    "customtkinter",
    "DrissionPage",
    "curl_cffi",
    "clash_api",
    "cpa_export",
    "tab_pool",
    "ui_guide",
    "cpa_xai",
    "cpa_xai.accounts",
    "cpa_xai.browser_confirm",
    "cpa_xai.mint",
    "cpa_xai.oauth_device",
    "cpa_xai.probe",
    "cpa_xai.protocol_mint",
    "cpa_xai.proxyutil",
    "cpa_xai.schema",
    "cpa_xai.writer",
]

for pkg in ("customtkinter", "curl_cffi", "DrissionPage"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(pkg)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

a = Analysis(
    ["grokLcode_entry.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="grokLcode",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
