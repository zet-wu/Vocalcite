"""Download the official Silero VAD v5 ONNX model into assets/models/silero_vad.onnx."""

from __future__ import annotations

import argparse
import sys
import urllib.request
from pathlib import Path

SILERO_VAD_V5_ONNX_URL = (
    "https://github.com/snakers4/silero-vad/raw/master/src/silero_vad/data/silero_vad.onnx"
)


def default_output_path() -> Path:
    return Path(__file__).resolve().parents[1] / "assets" / "models" / "silero_vad.onnx"


def download_silero_vad_model(
    output_path: Path | None = None,
    url: str = SILERO_VAD_V5_ONNX_URL,
    force: bool = False,
) -> Path:
    target = output_path or default_output_path()
    if target.exists() and target.stat().st_size > 0 and not force:
        return target

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_suffix(".onnx.part")
    try:
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "Vocalcite/0.1 (silero-vad-downloader)"},
        )
        with urllib.request.urlopen(request, timeout=60) as response, tmp_path.open("wb") as out:
            while chunk := response.read(65536):
                out.write(chunk)
        if tmp_path.stat().st_size == 0:
            raise RuntimeError("Downloaded silero_vad.onnx is empty")
        tmp_path.replace(target)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download Silero VAD v5 ONNX model")
    parser.add_argument(
        "--output",
        type=Path,
        default=default_output_path(),
        help="Destination path for silero_vad.onnx",
    )
    parser.add_argument("--force", action="store_true", help="Re-download even if file exists")
    args = parser.parse_args(argv)
    path = download_silero_vad_model(args.output, force=args.force)
    print(f"Silero VAD ONNX model ready at {path} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
