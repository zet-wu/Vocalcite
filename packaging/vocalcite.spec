# -*- mode: python ; coding: utf-8 -*-
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT_DIR = Path(SPECPATH).resolve().parent
ENTRY_SCRIPT = ROOT_DIR / "src" / "vocalcite" / "app.py"

datas = []
binaries = []
hiddenimports = []

onefile = os.environ.get("VOCALCITE_ONEFILE", "0").strip() == "1"
version = os.environ.get("VOCALCITE_VERSION", "0.1.0").strip().lstrip("v") or "0.1.0"
use_upx = sys.platform != "darwin"
use_strip = sys.platform.startswith("linux")

# Note: Qt6Quick, Qt6Qml, Qt6OpenGL, Qt6Network and Qt's bundled FFmpeg libs
# MUST be kept because Qt6's ffmpegmediaplugin links directly against them for QMediaPlayer.
EXCLUDED_MODULES = [
    "torch",
    "torchaudio",
    "tkinter",
    "matplotlib",
    "pytest",
    "onnxruntime",
    "numpy",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DExtras",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtGraphs",
    "PySide6.QtGraphsWidgets",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtSql",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "PySide6.QtTest",
    "PySide6.QtXml",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtLocation",
    "PySide6.QtPositioning",
    "PySide6.QtPrintSupport",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSerialBus",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtWebSockets",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtStateMachine",
    "PySide6.QtTextToSpeech",
    "PySide6.QtSpatialAudio",
    "PySide6.QtVirtualKeyboard",
    "PySide6.QtQuick3D",
    "PySide6.QtQuickWidgets",
    "PySide6.QtMultimediaWidgets",
]

_EXCLUDED_BINARY_SUBSTRINGS = (
    "opengl32sw.dll",
    "qt6pdf",
    "libqt6pdf",
    "qpdf",
    "qt6virtualkeyboard",
    "libqt6virtualkeyboard",
    "qtvirtualkeyboardplugin",
    "/plugins/tls/",
    "/plugins/networkinformation/",
    "qtuiotouchplugin",
    "qdirect2d",
    "qtiff",
    "qwebp",
    "qtga",
    "qwbmp",
    "qgif",
    "qicns",
)

_KEPT_QT_TRANSLATIONS = (
    "qtbase_zh_cn.qm",
    "qtbase_en.qm",
    "qt_zh_cn.qm",
    "qt_en.qm",
    "qtmultimedia_zh_cn.qm",
    "qtmultimedia_en.qm",
)


def _norm_path(path_str: str) -> str:
    return path_str.replace("\\", "/").lower()


def _keep_binary(entry: tuple[str, str, str]) -> bool:
    dest = _norm_path(entry[0])
    return not any(token in dest for token in _EXCLUDED_BINARY_SUBSTRINGS)


def _keep_data(entry: tuple[str, str, str]) -> bool:
    dest = _norm_path(entry[0])
    if "/translations/" in dest and dest.endswith(".qm"):
        return os.path.basename(dest) in _KEPT_QT_TRANSLATIONS
    return not any(token in dest for token in _EXCLUDED_BINARY_SUBSTRINGS)


a = Analysis(
    [str(ENTRY_SCRIPT)],
    pathex=[str(ROOT_DIR / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDED_MODULES,
    noarchive=False,
    optimize=0,
)

a.binaries = [entry for entry in a.binaries if _keep_binary(entry)]
a.datas = [entry for entry in a.datas if _keep_data(entry)]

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
        strip=use_strip,
        upx=use_upx,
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
        strip=use_strip,
        upx=use_upx,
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
        strip=use_strip,
        upx=use_upx,
        upx_exclude=[],
        name="Vocalcite",
    )
    if sys.platform == "darwin":
        app = BUNDLE(
            coll,
            name="Vocalcite.app",
            icon=None,
            bundle_identifier="io.github.vocalcite.app",
            info_plist={
                "CFBundleName": "Vocalcite",
                "CFBundleDisplayName": "Vocalcite",
                "CFBundleShortVersionString": version,
                "CFBundleVersion": version,
                "NSHighResolutionCapable": True,
            },
        )
