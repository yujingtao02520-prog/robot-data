from __future__ import annotations

import unittest

from tools.ntfs_repair_helper import select_target_from_lsblk


def _payload(*, transport: str = "usb", mounted: bool = False) -> dict:
    return {
        "blockdevices": [
            {
                "path": "/dev/sdz",
                "tran": transport,
                "children": [
                    {
                        "path": "/dev/sdz1",
                        "fstype": "ntfs",
                        "uuid": "USB-UUID",
                        "mountpoints": ["/media/usb"] if mounted else [None],
                        "ro": False,
                    }
                ],
            }
        ]
    }


class NtfsRepairHelperTest(unittest.TestCase):
    def test_accepts_unique_unmounted_usb_ntfs_partition(self) -> None:
        self.assertEqual(
            select_target_from_lsblk(_payload(), "USB-UUID"),
            "/dev/sdz1",
        )

    def test_rejects_internal_or_mounted_partition(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "仅允许"):
            select_target_from_lsblk(_payload(transport="nvme"), "USB-UUID")
        with self.assertRaisesRegex(RuntimeError, "仅允许"):
            select_target_from_lsblk(_payload(mounted=True), "USB-UUID")

    def test_rejects_missing_or_duplicate_uuid(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "唯一"):
            select_target_from_lsblk(_payload(), "OTHER")
        payload = _payload()
        payload["blockdevices"].append(payload["blockdevices"][0].copy())
        with self.assertRaisesRegex(RuntimeError, "唯一"):
            select_target_from_lsblk(payload, "USB-UUID")


if __name__ == "__main__":
    unittest.main()
