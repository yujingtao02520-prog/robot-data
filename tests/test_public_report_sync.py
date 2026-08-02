from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from program.public_report_sync import build_public_snapshot


class PublicReportSyncTests(unittest.TestCase):
    def test_public_snapshot_contains_only_aggregates(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            bag = root / "raw" / "测试门店" / "2026-07-29" / "private-session" / "camera.bag"
            bag.parent.mkdir(parents=True)
            bag.write_bytes(b"bag-data")

            snapshot = build_public_snapshot(root)

            self.assertEqual(snapshot["counts"]["discovered"], 1)
            self.assertEqual(snapshot["totalBytes"], len(b"bag-data"))
            self.assertEqual(snapshot["routes"][0]["store"], "测试门店")
            self.assertIn("durationMs", snapshot["routes"][0])
            serialized = str(snapshot)
            self.assertNotIn("private-session", serialized)
            self.assertNotIn(str(root), serialized)


if __name__ == "__main__":
    unittest.main()
