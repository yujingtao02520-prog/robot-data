import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from program.batch_config import (
    STORE_WORKSTATION_PRESETS,
    BatchConfig,
    BatchMetadata,
)
from program.extractor import (
    ExtractOptions,
    _depth_colormap,
    _merge_sdk_calibration,
    _prepare_color_to_depth_frames,
    extract_many,
    output_directory_for_bag,
)


class ExtractorTest(unittest.TestCase):
    def test_output_directory_uses_bag_stem(self) -> None:
        self.assertEqual(
            output_directory_for_bag(Path("/raw/a.bag"), Path("/out")),
            Path("/out/a"),
        )

    def test_source_directory_does_not_rename_bag_without_batch_config(self) -> None:
        bag = Path(
            "/raw/camera_glove_recording_20260709_145702/"
            "camera_1_rgb_depth_001.bag"
        )
        self.assertEqual(
            output_directory_for_bag(bag, Path("/out")),
            Path("/out/camera_1_rgb_depth_001"),
        )

    def test_output_directory_uses_three_level_batch_structure(self) -> None:
        bag = Path("/raw/camera_1_rgb_depth_001.bag")
        config = BatchConfig(
            batch_id="茶百道_切水果煮茶_2026-07-10",
            metadata=BatchMetadata(
                store_name="茶百道",
                location_code="切水果煮茶",
                collection_date="2026-07-10",
            ),
        )
        self.assertEqual(
            output_directory_for_bag(bag, Path("/out"), config),
            Path("/out/茶百道_切水果煮茶/2026-07-10/camera_1_rgb_depth_001"),
        )

    def test_presets_and_batch_id_include_workstation(self) -> None:
        self.assertEqual(
            dict(STORE_WORKSTATION_PRESETS)["湖嗦"],
            ("配菜工位", "出餐工位"),
        )
        config = BatchConfig(
            metadata=BatchMetadata(
                store_name="湖嗦",
                location_code="出餐工位",
                collection_date="2026-07-09",
            )
        )
        self.assertEqual(config.batch_id, "湖嗦_出餐工位_2026-07-09")

    def test_extract_many_reports_each_completed_bag(self) -> None:
        completed: list[tuple[Path, int]] = []
        manifests = [
            {"status": "succeeded", "matched_frames": 10},
            {"status": "succeeded", "matched_frames": 20},
        ]

        with patch("program.extractor.extract_bag") as mocked_extract:
            mocked_extract.side_effect = manifests
            results = extract_many(
                [Path("/raw/a.bag"), Path("/raw/b.bag")],
                Path("/out"),
                pause_event=threading.Event(),
                bag_completed=lambda bag, manifest: completed.append(
                    (bag, manifest["matched_frames"])
                ),
            )

        self.assertEqual(results, manifests)
        self.assertEqual(completed, [(Path("/raw/a.bag"), 10), (Path("/raw/b.bag"), 20)])
        self.assertEqual(mocked_extract.call_count, 2)

    def test_extract_many_stops_before_starting_next_bag(self) -> None:
        cancel_event = threading.Event()
        cancel_event.set()
        with patch("program.extractor.extract_bag") as mocked_extract:
            with self.assertRaisesRegex(InterruptedError, "用户停止任务"):
                extract_many(
                    [Path("/raw/a.bag")],
                    Path("/out"),
                    cancel_event=cancel_event,
                )
        mocked_extract.assert_not_called()

    def test_default_options_are_safe(self) -> None:
        options = ExtractOptions()
        self.assertGreater(options.depth_chunk_frames, 0)
        self.assertGreater(options.max_depth_mm, options.min_depth_mm)
        self.assertGreater(options.max_match_delta_ms, 0)
        self.assertTrue(options.write_rgb_depth_overlay)
        self.assertFalse(options.write_color_to_depth)

    def test_mjpg_is_converted_before_color_to_depth_alignment(self) -> None:
        mjpg, rgb = object(), object()
        converted = object()

        class FrameSet:
            def __init__(self) -> None:
                self.pushed = None

            def push_frame(self, frame) -> None:
                self.pushed = frame

            def get_color_frame(self):
                return SimpleNamespace(get_format=lambda: rgb)

        frames = FrameSet()
        color = SimpleNamespace(get_format=lambda: mjpg)
        converter = SimpleNamespace(
            set_format_convert_format=lambda value: setattr(converter, "target", value),
            process=lambda frame: converted,
        )
        sdk = {
            "OBFormat": SimpleNamespace(MJPG=mjpg, RGB=rgb),
            "OBConvertFormat": SimpleNamespace(MJPG_TO_RGB888="mjpg-to-rgb"),
        }

        result, conversion = _prepare_color_to_depth_frames(
            frames,
            color,
            sdk,
            converter,
        )

        self.assertIs(result, frames)
        self.assertIs(frames.pushed, converted)
        self.assertEqual(converter.target, "mjpg-to-rgb")
        self.assertEqual(conversion, "MJPG_TO_RGB888")

    def test_depth_colormap_uses_distinct_colors_and_masks_zero(self) -> None:
        import cv2
        import numpy as np

        depth = np.asarray([[0, 200, 1000, 4000]], dtype=np.uint16)
        preview, valid = _depth_colormap(
            depth,
            1.0,
            20.0,
            5000.0,
            cv2,
            np,
        )

        self.assertEqual(preview[0, 0].tolist(), [0, 0, 0])
        self.assertFalse(bool(valid[0, 0]))
        self.assertEqual(len(np.unique(preview[0, 1:], axis=0)), 3)

    def test_sdk_calibration_merge_writes_complete_extrinsic(self) -> None:
        intrinsic = SimpleNamespace(
            width=640,
            height=576,
            fx=500.0,
            fy=501.0,
            cx=320.0,
            cy=288.0,
        )
        distortion = SimpleNamespace(
            k1=0.1,
            k2=0.2,
            k3=0.3,
            k4=0.0,
            k5=0.0,
            k6=0.0,
            p1=0.01,
            p2=0.02,
        )
        transform = SimpleNamespace(
            rot=[[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
            transform=[-32.0, -1.0, 2.0],
        )
        camera_param = SimpleNamespace(
            rgb_intrinsic=intrinsic,
            depth_intrinsic=intrinsic,
            rgb_distortion=distortion,
            depth_distortion=distortion,
            transform=transform,
        )

        result = _merge_sdk_calibration(
            {"device": {"serial_number": "test-device"}},
            camera_param,
            Path("/raw/test.bag"),
        )

        extrinsic = result["camera_param"]["depth_to_color_extrinsic"]
        self.assertEqual(len(extrinsic["rotation_row_major"]), 9)
        self.assertEqual(extrinsic["rotation_matrix"][1], [0.0, 1.0, 0.0])
        self.assertEqual(extrinsic["translation_mm"], [-32.0, -1.0, 2.0])
        self.assertEqual(result["calibration_extraction"]["source"], "bag_playback_sdk")
        self.assertEqual(result["device"]["serial_number"], "test-device")


if __name__ == "__main__":
    unittest.main()
