from __future__ import annotations

import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from program.uploading.ntfs_repair import (
    NtfsVolume,
    parse_lsblk_json,
    repair_ntfs_volume,
    repairable_volumes,
)


class NtfsRepairBackendTest(unittest.TestCase):
    def test_discovery_inherits_usb_identity_and_excludes_internal_ntfs(self) -> None:
        payload = {
            "blockdevices": [
                {
                    "name": "sdz",
                    "path": "/dev/sdz",
                    "type": "disk",
                    "model": "External SSD",
                    "serial": "USB123",
                    "tran": "usb",
                    "children": [
                        {
                            "name": "sdz1",
                            "path": "/dev/sdz1",
                            "type": "part",
                            "size": 1000,
                            "fstype": "ntfs",
                            "uuid": "USB-UUID",
                            "mountpoints": [None],
                            "ro": False,
                        }
                    ],
                },
                {
                    "name": "nvme0n1",
                    "path": "/dev/nvme0n1",
                    "type": "disk",
                    "model": "Internal NVMe",
                    "serial": "NVME123",
                    "tran": "nvme",
                    "children": [
                        {
                            "name": "nvme0n1p3",
                            "path": "/dev/nvme0n1p3",
                            "type": "part",
                            "size": 2000,
                            "fstype": "ntfs",
                            "uuid": "INTERNAL-UUID",
                            "mountpoints": [None],
                            "ro": False,
                        }
                    ],
                },
            ]
        }

        volumes = parse_lsblk_json(json.dumps(payload))
        by_uuid = {volume.uuid: volume for volume in volumes}

        external = by_uuid["USB-UUID"]
        self.assertEqual(external.model, "External SSD")
        self.assertEqual(external.serial, "USB123")
        self.assertEqual(external.transport, "usb")
        self.assertTrue(external.repairable)

        internal = by_uuid["INTERNAL-UUID"]
        self.assertEqual(internal.transport, "nvme")
        self.assertFalse(internal.repairable)
        self.assertIn("非 USB", internal.status_text)
        self.assertEqual(repairable_volumes(volumes), [external])

    @patch("program.uploading.ntfs_repair.shutil.which", return_value="/usr/bin/tool")
    def test_repair_revalidates_uuid_then_mounts(self, _which) -> None:
        unmounted = NtfsVolume(
            device=Path("/dev/sdz1"),
            uuid="USB-UUID",
            model="External SSD",
            serial="USB123",
            size_bytes=1000,
            transport="usb",
        )
        mounted = NtfsVolume(
            device=Path("/dev/sdz1"),
            uuid="USB-UUID",
            model="External SSD",
            serial="USB123",
            size_bytes=1000,
            transport="usb",
            mountpoints=("/media/user/USB-UUID",),
        )
        states = iter(([unmounted], [unmounted], [unmounted], [mounted]))
        commands: list[list[str]] = []

        def discoverer() -> list[NtfsVolume]:
            return next(states)

        def runner(command: list[str], _timeout: int) -> subprocess.CompletedProcess[str]:
            commands.append(command)
            return subprocess.CompletedProcess(command, 0, "OK")

        result = repair_ntfs_volume(
            "USB-UUID", runner=runner, discoverer=discoverer
        )

        self.assertEqual(
            commands,
            [
                ["pkexec", "ntfsfix", "-n", "/dev/sdz1"],
                ["pkexec", "ntfsfix", "-d", "/dev/sdz1"],
                ["udisksctl", "mount", "-b", "/dev/sdz1"],
            ],
        )
        self.assertEqual(result.mountpoint, "/media/user/USB-UUID")

    @patch("program.uploading.ntfs_repair.shutil.which", return_value="/usr/bin/tool")
    def test_repair_uses_uuid_scoped_passwordless_helper(self, _which) -> None:
        unmounted = NtfsVolume(
            device=Path("/dev/sdz1"),
            uuid="USB-UUID",
            model="External SSD",
            serial="USB123",
            size_bytes=1000,
            transport="usb",
        )
        mounted = NtfsVolume(
            device=Path("/dev/sdz1"),
            uuid="USB-UUID",
            model="External SSD",
            serial="USB123",
            size_bytes=1000,
            transport="usb",
            mountpoints=("/media/user/USB-UUID",),
        )
        states = iter(([unmounted], [unmounted], [unmounted], [mounted]))
        commands: list[list[str]] = []

        def runner(command: list[str], _timeout: int) -> subprocess.CompletedProcess[str]:
            commands.append(command)
            return subprocess.CompletedProcess(command, 0, "OK")

        result = repair_ntfs_volume(
            "USB-UUID",
            runner=runner,
            discoverer=lambda: next(states),
            privileged_helper=Path("/usr/local/libexec/litchi-ntfs-repair"),
        )

        self.assertEqual(
            commands,
            [
                [
                    "pkexec",
                    "/usr/local/libexec/litchi-ntfs-repair",
                    "check",
                    "USB-UUID",
                ],
                [
                    "pkexec",
                    "/usr/local/libexec/litchi-ntfs-repair",
                    "repair",
                    "USB-UUID",
                ],
                ["udisksctl", "mount", "-b", "/dev/sdz1"],
            ],
        )
        self.assertEqual(result.mountpoint, "/media/user/USB-UUID")

    @patch("program.uploading.ntfs_repair.shutil.which", return_value="/usr/bin/tool")
    def test_repair_refuses_mounted_or_internal_volume(self, _which) -> None:
        mounted = NtfsVolume(
            Path("/dev/sdz1"),
            "USB-UUID",
            "External",
            "SERIAL",
            1000,
            transport="usb",
            mountpoints=("/media/usb",),
        )
        internal = NtfsVolume(
            Path("/dev/nvme0n1p3"),
            "INTERNAL",
            "Internal",
            "SERIAL",
            1000,
            transport="nvme",
        )
        with self.assertRaisesRegex(RuntimeError, "已挂载"):
            repair_ntfs_volume("USB-UUID", discoverer=lambda: [mounted])
        with self.assertRaisesRegex(RuntimeError, "不是 USB"):
            repair_ntfs_volume("INTERNAL", discoverer=lambda: [internal])

    @patch("program.uploading.ntfs_repair.shutil.which", return_value="/usr/bin/tool")
    def test_hardware_io_error_stops_before_write(self, _which) -> None:
        volume = NtfsVolume(
            Path("/dev/sdz1"),
            "USB-UUID",
            "External",
            "SERIAL",
            1000,
            transport="usb",
        )
        commands: list[list[str]] = []

        def runner(command: list[str], _timeout: int) -> subprocess.CompletedProcess[str]:
            commands.append(command)
            return subprocess.CompletedProcess(command, 0, "I/O error while reading")

        with self.assertRaisesRegex(RuntimeError, "硬件 I/O"):
            repair_ntfs_volume(
                "USB-UUID", runner=runner, discoverer=lambda: [volume]
            )
        self.assertEqual(commands, [["pkexec", "ntfsfix", "-n", "/dev/sdz1"]])


if __name__ == "__main__":
    unittest.main()
