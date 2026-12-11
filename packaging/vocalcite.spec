# -*- mode: python ; coding: utf-8 -*-
from __future__ import annotations

import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

ROOT_DIR = Path(SPECPATH).resolve().parent
ENTRY_SCRIPT = ROOT_DIR / "src" / "vocalcite" / "app.py"
MODEL_PATH = ROOT_DIR / "assets" / "models" / "silero_vad.onnx"

# Collect only runtime-essential ONNX Runtime binaries & license metadata
# (avoiding collect_all which pulls in onnxruntime/transformers, quantization, tools, etc.)
ort_binaries = collect_dynamic_libs("onnxruntime")
ort_datas = collect_data_files(
    "onnxruntime",
    includes=["LICENSE", "ThirdPartyNotices.txt", "Privacy.md"],
)
ort_hiddenimports = [
    "onnxruntime",
    "onnxruntime.capi",
    "onnxruntime.capi._pybind_state",
    "onnxruntime.capi.onnxruntime_pybind11_state",
]

datas = [
    (str(MODEL_PATH), "assets/models"),
    *ort_datas,
]
binaries = [*ort_binaries]
hiddenimports = [*ort_hiddenimports]

onefile = os.environ.get("VOCALCITE_ONEFILE", "0").strip() == "1"
version = os.environ.get("VOCALCITE_VERSION", "0.1.0").strip().lstrip("v") or "0.1.0"
use_upx = sys.platform != "darwin"
# Strip debug symbols from Linux ELF binaries (avoid macOS code-sign breakage & Windows PE)
use_strip = sys.platform.startswith("linux")

# Note: Qt6Quick, Qt6Qml, Qt6OpenGL, and Qt6Network are intentionally KEPT because
# Qt6's ffmpegmediaplugin links directly against them (required by QMediaPlayer & QAudioDecoder).
EXCLUDED_MODULES = [
    "torch",
    "torchaudio",
    "tkinter",
    "matplotlib",
    "pytest",
    "unittest",
    "pydoc",
    "doctest",
    "pdb",
    "lib2to3",
    "numpy.testing",
    "numpy.f2py",
    "onnxruntime.transformers",
    "onnxruntime.quantization",
    "onnxruntime.tools",
    "onnxruntime.datasets",
    "onnxruntime.backend",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtXml",
    "PySide6.QtPrintSupport",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
    "PySide6.Qt3DCore",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtPositioning",
    "PySide6.QtLocation",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtStateMachine",
    "PySide6.QtTextToSpeech",
    "PySide6.QtVirtualKeyboard",
]

_EXCLUDED_BINARY_SUBSTRINGS = (
    # Software OpenGL fallback (~19.7 MiB on Windows), unused by QWidgets
    "opengl32sw.dll",
    # Unused Qt PDF & VirtualKeyboard libraries/plugins (~4.8 MiB)
    "qt6pdf",
    "libqt6pdf",
    "qtpdf.framework",
    "qpdf.",
    "libqpdf.",
    "qt6virtualkeyboard",
    "libqt6virtualkeyboard",
    "qtvirtualkeyboardplugin",
    # Unused Qt plugins (TLS/networkinfo/touch/direct2d & unused image formats)
    # Dropping Qt TLS OpenSSL backend also avoids bundling duplicate OpenSSL libs on Windows
    "/plugins/tls/",
    "/plugins/networkinformation/",
    "/plugins/generic/qtuiotouchplugin",
    "/plugins/generic/libqtuiotouchplugin",
    "/plugins/platforms/qdirect2d",
    "/plugins/imageformats/qtiff",
    "/plugins/imageformats/libqtiff",
    "/plugins/imageformats/qwebp",
    "/plugins/imageformats/libqwebp",
    "/plugins/imageformats/qtga",
    "/plugins/imageformats/libqtga",
    "/plugins/imageformats/qwbmp",
    "/plugins/imageformats/libqwbmp",
    "/plugins/imageformats/qgif",
    "/plugins/imageformats/libqgif",
    "/plugins/imageformats/qicns",
    "/plugins/imageformats/libqicns",
)

_EXCLUDED_DATA_SUBSTRINGS = (
    "onnxruntime/transformers/",
    "onnxruntime/quantization/",
    "onnxruntime/tools/",
    "onnxruntime/datasets/",
)

_KEPT_QT_TRANSLATIONS = (
    "qtbase_zh_cn.qm",
    "qt_zh_cn.qm",
    "qtbase_en.qm",
    "qt_en.qm",
)


def _norm(path_str: str) -> str:
    return path_str.replace("\\", "/").lower()


def _keep_binary(entry: tuple[str, str, str]) -> bool:
    dest, src, _kind = entry
    dest_n = _norm(dest)
    src_n = _norm(src)
    for pattern in _EXCLUDED_BINARY_SUBSTRINGS:
        if pattern in dest_n or pattern in src_n:
            return False
    return True


def _keep_data(entry: tuple[str, str, str]) -> bool:
    dest, src, _kind = entry
    dest_n = _norm(dest)
    src_n = _norm(src)
    for pattern in _EXCLUDED_DATA_SUBSTRINGS:
        if pattern in dest_n or pattern in src_n:
            return False
    if "/translations/" in dest_n and dest_n.endswith(".qm"):
        return any(dest_n.endswith("/" + keep) for keep in _KEPT_QT_TRANSLATIONS)
    return True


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
