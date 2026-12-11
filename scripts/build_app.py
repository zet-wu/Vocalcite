from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
SPEC_PATH = ROOT_DIR / "packaging" / "vocalcite.spec"
DIST_DIR = ROOT_DIR / "dist"


def build_app(
    onefile: bool = False,
    clean: bool = False,
    version: str = "",
) -> Path:
    try:
        import PyInstaller  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "PyInstaller is not installed. Install build dependencies with: "
            'pip install -e ".[build]"'
        ) from exc

    env = os.environ.copy()
    env["VOCALCITE_ONEFILE"] = "1" if onefile else "0"
    if version.strip():
        env["VOCALCITE_VERSION"] = version.strip()

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
    ]
    if clean:
        cmd.append("--clean")
    cmd.append(str(SPEC_PATH))

    subprocess.run(cmd, cwd=str(ROOT_DIR), env=env, check=True)

    exe_name = "Vocalcite.exe" if sys.platform == "win32" else "Vocalcite"
    if onefile:
        output_dir = DIST_DIR
    elif sys.platform == "darwin":
        output_dir = DIST_DIR / "Vocalcite.app" / "Contents" / "MacOS"
    else:
        output_dir = DIST_DIR / "Vocalcite"
    output_exe = output_dir / exe_name

    print(f"Built standalone Vocalcite app -> {output_exe}")
    return output_exe


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build standalone Vocalcite desktop application with PyInstaller."
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--onedir",
        action="store_true",
        help="Build a directory bundle under dist/Vocalcite (default).",
    )
    mode_group.add_argument(
        "--onefile",
        action="store_true",
        help="Build a single-file executable under dist/.",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Clean PyInstaller cache and temporary files before building.",
    )
    parser.add_argument(
        "--version",
        default="",
        help="Optional release version passed to PyInstaller via VOCALCITE_VERSION.",
    )
    args = parser.parse_args(argv)

    try:
        build_app(
            onefile=bool(args.onefile),
            clean=bool(args.clean),
            version=str(args.version),
        )
    except Exception as exc:
        print(f"Build failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
