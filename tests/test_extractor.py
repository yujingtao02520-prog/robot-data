from collections import deque
from concurrent.futures import Future
import threading
import tempfile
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
    _AsyncDepthChunkWriter,
    _DepthChunkResult,
    _depth_colormap,
    _export_main_task_imu,
    _merge_sdk_calibration,
    _sequence_integrity,
    _timestamp_integrity,
    _write_color_jpeg,
    _write_depth_chunk_level,
    extract_many,
    output_directory_for_bag,
    raw_data_directory_for_bag,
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

    def test_raw_data_directory_uses_existing_raw_data_parent(self) -> None:
        self.assertEqual(
            raw_data_directory_for_bag(Path("/recording/camera_1/raw_data/camera_1.bag")),
            Path("/recording/camera_1/raw_data"),
        )

    def test_raw_data_directory_creates_child_for_bag_outside_raw_data(self) -> None:
        self.assertEqual(
            raw_data_directory_for_bag(Path("/recording/camera_1/camera_1.bag")),
            Path("/recording/camera_1/raw_data"),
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
        self.assertEqual(
            dict(STORE_WORKSTATION_PRESETS)["北京合生汇拧季柠檬茶店"],
            ("切水果",),
        )
        config = BatchConfig(
            metadata=BatchMetadata(
                store_name="湖嗦",
                location_code="出餐工位",
                collection_date="2026-07-09",
            )
        )
        self.assertEqual(config.batch_id, "湖嗦_出餐工位_2026-07-09")

    def test_workstation_is_optional_and_uses_explicit_output_placeholder(self) -> None:
        bag = Path("/raw/camera_1_rgb_depth_001.bag")
        metadata = BatchMetadata(
            store_name="茶百道",
            location_code="",
            collection_date="2026-07-18",
        )
        config = BatchConfig(metadata=metadata)

        self.assertEqual(metadata.validate(), [])
        self.assertEqual(config.batch_id, "茶百道_未指定工位_2026-07-18")
        self.assertEqual(
            output_directory_for_bag(bag, Path("/out"), config),
            Path("/out/茶百道_未指定工位/2026-07-18/camera_1_rgb_depth_001"),
        )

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
                ExtractOptions(bag_workers=1),
                pause_event=threading.Event(),
                bag_completed=lambda bag, manifest: completed.append(
                    (bag, manifest["matched_frames"])
                ),
            )

        self.assertEqual(results, manifests)
        self.assertEqual(completed, [(Path("/raw/a.bag"), 10), (Path("/raw/b.bag"), 20)])
        self.assertEqual(mocked_extract.call_count, 2)

    def test_extract_many_can_write_directly_to_raw_data(self) -> None:
        bag = Path("/recording/camera_1/raw_data/camera_1.bag")
        with patch("program.extractor.extract_bag", return_value={"status": "succeeded"}) as mocked_extract:
            extract_many(
                [bag],
                Path("/unused"),
                ExtractOptions(bag_workers=1),
                raw_data_output=True,
            )

        self.assertEqual(
            mocked_extract.call_args.kwargs["output_dir_override"],
            Path("/recording/camera_1/raw_data"),
        )

    def test_raw_data_output_rejects_two_bags_for_one_target_directory(self) -> None:
        with self.assertRaisesRegex(ValueError, "独立的 raw_data 目录"):
            extract_many(
                [Path("/recording/camera_1/a.bag"), Path("/recording/camera_1/b.bag")],
                Path("/unused"),
                raw_data_output=True,
            )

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
        self.assertEqual(options.depth_chunk_frames, 30)
        self.assertEqual(options.npz_compression_level, 1)
        self.assertEqual(options.npz_workers, 2)
        self.assertEqual(options.bag_workers, 1)
        self.assertEqual(options.playback_rate, 1.0)
        self.assertEqual((options.video_width, options.video_height), (1920, 1080))
        self.assertTrue(options.write_rgb_images)
        self.assertTrue(options.write_rgb_video)
        self.assertTrue(options.write_imu)

    def test_main_task_imu_uses_stable_filename_and_records_stream_metadata(self) -> None:
        exported = {
            "output_path": "/out/a/imu.csv",
            "accel_count": 400,
            "gyro_count": 400,
            "accel_rate_hz": 200.1,
            "gyro_rate_hz": 199.9,
            "accel_nominal_rate": "OB_SAMPLE_RATE_200_HZ",
            "gyro_nominal_rate": "OB_SAMPLE_RATE_200_HZ",
            "csv_fields": ["timestamp_us", "type", "x", "y", "z"],
            "units": {"accel_xyz": "m/s^2", "gyro_xyz": "rad/s"},
        }
        cancel_event = threading.Event()
        pause_event = threading.Event()
        progress_events: list[tuple[str, float | None]] = []
        with patch(
            "tools.imu_exporter.exporter.export_bag_imu",
            return_value=exported,
        ) as mocked_export:
            result = _export_main_task_imu(
                Path("/raw/a.bag"),
                Path("/out/a"),
                ExtractOptions(playback_rate=4.0),
                progress=lambda message, fraction: progress_events.append((message, fraction)),
                progress_start=0.72,
                progress_end=0.90,
                cancel_event=cancel_event,
                pause_event=pause_event,
            )

        kwargs = mocked_export.call_args.kwargs
        kwargs["progress_detail"]("一半", 0.5)
        self.assertEqual(kwargs["output_name"], "imu.csv")
        self.assertEqual(kwargs["playback_rate"], 4.0)
        self.assertIs(kwargs["cancel_event"], cancel_event)
        self.assertIs(kwargs["pause_event"], pause_event)
        self.assertEqual(progress_events, [("IMU：一半", 0.81)])
        self.assertEqual(result["path"], "imu.csv")
        self.assertEqual(result["accel"]["count"], 400)
        self.assertEqual(result["gyro"]["empirical_rate_hz"], 199.9)

    def test_async_writer_reaps_completed_chunks_without_backpressure(self) -> None:
        import numpy as np

        completed = Future()
        completed.set_result(_DepthChunkResult("chunk_0.npz", 1, 1, 0.01))
        submitted = Future()
        submitted.set_result(_DepthChunkResult("chunk_1.npz", 1, 1, 0.01))

        writer = _AsyncDepthChunkWriter.__new__(_AsyncDepthChunkWriter)
        writer.output_dir = Path("/unused")
        writer.compression_level = 1
        writer.max_pending_chunks = 1
        writer.np = np
        writer.executor = SimpleNamespace(submit=lambda *args: submitted)
        writer.pending = deque([(0, completed)])
        writer.completed = {}
        writer.backpressure_count = 0
        pauses: list[str] = []

        writer.submit(
            1,
            [np.zeros((2, 2), dtype=np.uint16)],
            [1],
            [100],
            [110],
            [1.0],
            pause_playback=lambda: pauses.append("pause"),
            resume_playback=lambda: pauses.append("resume"),
        )

        self.assertEqual(writer.backpressure_count, 0)
        self.assertEqual(pauses, [])
        self.assertIn(0, writer.completed)
        self.assertEqual(len(writer.pending), 1)

    def test_level1_npz_is_numpy_compatible(self) -> None:
        import numpy as np

        frames = tuple(
            np.full((3, 4), value, dtype=np.uint16)
            for value in range(3)
        )
        with tempfile.TemporaryDirectory() as temporary:
            result = _write_depth_chunk_level(
                Path(temporary),
                0,
                frames,
                (0, 1, 2),
                (100, 200, 300),
                (110, 210, 310),
                (1.0, 1.0, 1.0),
                1,
                np,
            )
            with np.load(Path(temporary) / result.name) as data:
                self.assertEqual(data["depth_raw"].shape, (3, 3, 4))
                self.assertEqual(data["depth_raw"].dtype, np.uint16)
                self.assertEqual(data["frame_index"].tolist(), [0, 1, 2])
                self.assertEqual(
                    data["depth_timestamp_us"].tolist(),
                    [110, 210, 310],
                )
                self.assertEqual(data["depth_scale_mm"].dtype, np.float32)

    def test_mjpg_jpeg_is_written_without_reencoding(self) -> None:
        import cv2
        import numpy as np

        mjpg = object()
        payload = b"\xff\xd8test-jpeg\xff\xd9"
        frame = SimpleNamespace(
            get_format=lambda: mjpg,
            get_data=lambda: payload,
        )
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "frame_000000.jpg"
            mode = _write_color_jpeg(
                frame,
                target,
                cv2=cv2,
                np=np,
                ob_format=SimpleNamespace(MJPG=mjpg),
            )
            self.assertEqual(mode, "mjpg_passthrough")
            self.assertEqual(target.read_bytes(), payload)

    def test_mjpg_padding_after_eoi_is_trimmed_without_reencoding(self) -> None:
        import cv2
        import numpy as np

        mjpg = object()
        ok, encoded = cv2.imencode(
            ".jpg",
            np.full((8, 12, 3), 127, dtype=np.uint8),
        )
        self.assertTrue(ok)
        jpeg = encoded.tobytes()
        frame = SimpleNamespace(
            get_format=lambda: mjpg,
            get_data=lambda: jpeg + b"\x00" * 32,
        )
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "frame_000000.jpg"
            mode = _write_color_jpeg(
                frame,
                target,
                cv2=cv2,
                np=np,
                ob_format=SimpleNamespace(MJPG=mjpg),
            )
            self.assertEqual(mode, "mjpg_passthrough_trimmed")
            self.assertEqual(target.read_bytes(), jpeg)

    def test_mjpg_missing_markers_is_decoded_and_reencoded(self) -> None:
        import cv2
        import numpy as np

        mjpg = object()
        image = np.zeros((8, 12, 3), dtype=np.uint8)
        image[:, :, 1] = 200
        ok, encoded = cv2.imencode(".jpg", image)
        self.assertTrue(ok)
        jpeg_without_markers = encoded.tobytes()[2:-2]
        frame = SimpleNamespace(
            get_format=lambda: mjpg,
            get_data=lambda: jpeg_without_markers,
        )
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "frame_000000.jpg"
            mode = _write_color_jpeg(
                frame,
                target,
                cv2=cv2,
                np=np,
                ob_format=SimpleNamespace(MJPG=mjpg),
            )
            recovered = cv2.imread(str(target), cv2.IMREAD_COLOR)
            self.assertEqual(mode, "mjpg_marker_recovery_q95")
            self.assertIsNotNone(recovered)
            self.assertEqual(recovered.shape, image.shape)

    def test_integrity_metrics_detect_gaps(self) -> None:
        import numpy as np

        sequence = _sequence_integrity([10, 11, 14, 14], np)
        timestamps = _timestamp_integrity([100, 200, 500, 400], np)
        self.assertEqual(sequence["gap_event_count"], 1)
        self.assertEqual(sequence["estimated_missing_frames"], 2)
        self.assertEqual(sequence["duplicate_or_regression_count"], 1)
        self.assertEqual(timestamps["non_monotonic_count"], 1)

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
