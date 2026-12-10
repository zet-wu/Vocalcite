# -*- mode: python ; coding: utf-8 -*-
from __future__ import annotations

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

ROOT_DIR = Path(SPECPATH).resolve().parent
ENTRY_SCRIPT = ROOT_DIR / "src" / "vocalcite" / "app.py"
MODEL_PATH = ROOT_DIR / "assets" / "models" / "silero_vad.onnx"

ort_datas, ort_binaries, ort_hiddenimports = collect_all("onnxruntime")

datas = [
    (str(MODEL_PATH), "assets/models"),
    *ort_datas,
]
binaries = [*ort_binaries]
hiddenimports = [*ort_hiddenimports]

onefile = os.environ.get("VOCALCITE_ONEFILE", "0").strip() == "1"

a = Analysis(
    [str(ENTRY_SCRIPT)],
    pathex=[str(ROOT_DIR / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["torch", "torchaudio", "tkinter", "matplotlib", "pytest"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

if onefile:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name="Vocalcite",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=True,
        upx_exclude=[],
        runtime_tmpdir=None,
        console=False,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="Vocalcite",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=True,
        console=False,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=True,
        upx_exclude=[],
        name="Vocalcite",
    )
