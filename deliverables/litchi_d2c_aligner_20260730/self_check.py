from __future__ import annotations

import importlib.util
import platform
import shutil
import sys

from tools.orbbec_loader.runtime import sdk_runtime_note


def main() -> int:
    checks = {
        "system": platform.system(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "numpy": importlib.util.find_spec("numpy") is not None,
        "cv2": importlib.util.find_spec("cv2") is not None,
        "PyQt6": importlib.util.find_spec("PyQt6") is not None,
        "ffmpeg": shutil.which("ffmpeg") is not None,
    }
    for key, value in checks.items():
        print(f"{key}: {value}")
    print(sdk_runtime_note())

    compatible = (
        checks["system"] == "Linux"
        and checks["machine"] in {"x86_64", "AMD64"}
        and sys.version_info[:2] == (3, 10)
        and checks["numpy"]
        and checks["cv2"]
    )
    if not compatible:
        print("Environment is not ready. Read README.md for the supported platform.")
        return 1

    from program.extractor import ExtractOptions

    print(f"Extractor import: OK ({ExtractOptions()})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
