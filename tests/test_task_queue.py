import json
import tempfile
import unittest
from pathlib import Path

from program.task_queue import (
    QUEUE_SCHEMA,
    ExtractionTask,
    default_output_dir,
    discover_tasks,
    load_task_queue,
    save_task_queue,
    tasks_from_bags,
)


class TaskQueueTest(unittest.TestCase):
    def test_groups_bags_by_source_and_assigns_independent_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source_a = root / "capture_a"
            source_b = root / "capture_b"
            source_a.mkdir()
            source_b.mkdir()
            bags = [source_a / "camera_2.bag", source_a / "camera_1.bag", source_b / "camera_1.bag"]
            for bag in bags:
                bag.touch()

            tasks = tasks_from_bags(bags)

            self.assertEqual(len(tasks), 2)
            self.assertEqual(tasks[0].source_dir, source_a.resolve())
            self.assertEqual(tasks[0].output_dir, (root / "capture_a_align_v3").resolve())
            self.assertEqual([path.name for path in tasks[0].bags], ["camera_1.bag", "camera_2.bag"])
            self.assertEqual(tasks[1].output_dir, (root / "capture_b_align_v3").resolve())

    def test_explicit_output_base_keeps_outputs_separate(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "capture"
            output_base = root / "outputs"
            self.assertEqual(
                default_output_dir(source, output_base),
                (output_base / "capture_align_v3").resolve(),
            )

    def test_recursive_discovery_ignores_previous_align_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source_a = root / "day_1" / "capture_a"
            source_b = root / "day_2" / "capture_b"
            historical = root / "capture_a_align_v3" / "nested"
            for directory in (source_a, source_b, historical):
                directory.mkdir(parents=True)
            (source_a / "a.bag").touch()
            (source_b / "b.bag").touch()
            (historical / "should_not_scan.bag").touch()

            tasks = discover_tasks(root)

            self.assertEqual([task.source_dir for task in tasks], [source_a.resolve(), source_b.resolve()])

    def test_queue_json_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            task = ExtractionTask(
                source_dir=root / "capture",
                output_dir=root / "capture_align_v3",
                bags=(root / "capture" / "a.bag",),
            )
            queue_path = root / "queue.json"
            defaults = {"playback_rate": 1.0, "bag_workers": 1, "write_imu": True}

            save_task_queue(queue_path, [task], defaults=defaults)
            loaded, loaded_defaults = load_task_queue(queue_path)

            payload = json.loads(queue_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["schema"], QUEUE_SCHEMA)
            self.assertEqual(loaded_defaults, defaults)
            self.assertEqual(loaded[0].to_dict(), task.to_dict())


if __name__ == "__main__":
    unittest.main()
