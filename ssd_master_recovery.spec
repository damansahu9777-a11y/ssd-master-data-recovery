# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec file to build SSD_MASTER_DATA_RECOVERY.exe on Windows 10/11.

Note: Run on Windows 10/11 with Administrator manifest enabled so the EXE can
open \\\\.\\PhysicalDriveN in strictly read-only mode.
"""

from pathlib import Path

block_cipher = None
native_dll = Path("native/fast_scanner.dll")
binaries = [(str(native_dll), "native")] if native_dll.is_file() else []

a = Analysis(
    ["main.py"],
    pathex=["."],
    binaries=binaries,
    datas=[
        ("MANUAL_HINDI.md", "."),
        ("README.md", "."),
    ],
    hiddenimports=[
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtWidgets",
        "PIL",
        "PIL.Image",
        "sqlite3",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "scipy"],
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
    name="Advanced_SSD_Data_Recovery",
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
    uac_admin=True,  # Prompts for Administrator on Windows for read-only PhysicalDrive access
)
