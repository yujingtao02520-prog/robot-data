"""只读验证 Orbbec Bag 回放上下文中的 Depth→Color 外参。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tools.orbbec_loader.runtime import add_local_sdk_to_path


def _extrinsic_dict(extrinsic) -> dict[str, list[float]]:
    return {
        "rotation_row_major": np.asarray(extrinsic.rot, dtype=float).reshape(-1).tolist(),
        "translation_mm": np.asarray(extrinsic.transform, dtype=float).reshape(-1).tolist(),
    }


def inspect_bag(path: Path) -> dict[str, object]:
    add_local_sdk_to_path()
    from pyorbbecsdk import Config, OBSensorType, Pipeline, PlaybackDevice

    result: dict[str, object] = {"bag": str(path)}
    pipeline = None
    started = False
    try:
        playback = PlaybackDevice(str(path))
        callback = lambda _status: None
        playback.set_playback_status_change_callback(callback)
        pipeline = Pipeline(playback)
        config = Config()
        config.enable_stream(OBSensorType.COLOR_SENSOR)
        config.enable_stream(OBSensorType.DEPTH_SENSOR)
        pipeline.start(config)
        started = True
        frames = None
        for _ in range(100):
            candidate = pipeline.wait_for_frames(100)
            if candidate is None:
                continue
            if candidate.get_color_frame() is not None and candidate.get_depth_frame() is not None:
                frames = candidate
                break
        if frames is None:
            raise RuntimeError("10 秒内没有取得有效 RGB-D FrameSet")

        camera_param = pipeline.get_camera_param()
        result["pipeline_camera_param"] = _extrinsic_dict(camera_param.transform)

        color = frames.get_color_frame()
        depth = frames.get_depth_frame()
        profile_extrinsic = depth.get_stream_profile().get_extrinsic_to(color.get_stream_profile())
        result["stream_profile"] = _extrinsic_dict(profile_extrinsic)
        result["rgb_size"] = [int(color.get_width()), int(color.get_height())]
        result["depth_size"] = [int(depth.get_width()), int(depth.get_height())]
        result["success"] = True
    except Exception as exc:
        result["success"] = False
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if started and pipeline is not None:
            pipeline.stop()
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("bags", nargs="+", type=Path)
    args = parser.parse_args()
    print(json.dumps([inspect_bag(path.resolve()) for path in args.bags], indent=2))


if __name__ == "__main__":
    main()
