#!/usr/bin/python3
"""Root-owned helper for narrowly scoped USB NTFS checks and repairs."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import subprocess
import sys


LSBLK = Path("/usr/bin/lsblk")
NTFSFIX = Path("/usr/bin/ntfsfix")


def _mountpoints(item: dict) -> list[str]:
    values = item.get("mountpoints")
    if values is None:
        values = [item.get("mountpoint")]
    elif isinstance(values, str):
        values = [values]
    return [str(value) for value in values if value]


def select_target_from_lsblk(payload: object, uuid: str) -> str:
    """Select one safe USB NTFS partition by UUID from lsblk JSON."""
    roots = payload.get("blockdevices") if isinstance(payload, dict) else None
    if not isinstance(roots, list):
        raise RuntimeError("磁盘列表格式无效")
    matches: list[dict[str, object]] = []

    def visit(item: object, inherited_transport: str = "") -> None:
        if not isinstance(item, dict):
            return
        transport = str(item.get("tran") or inherited_transport).strip().lower()
        if str(item.get("uuid") or "").strip() == uuid:
            matches.append(
                {
                    "device": str(item.get("path") or "").strip(),
                    "fstype": str(item.get("fstype") or "").strip().lower(),
                    "transport": transport,
                    "mountpoints": _mountpoints(item),
                    "read_only": str(item.get("ro") or "0").strip().lower()
                    not in {"0", "false", "no", ""},
                }
            )
        for child in item.get("children") or []:
            visit(child, transport)

    for root in roots:
        visit(root)
    if len(matches) != 1:
        raise RuntimeError("UUID 必须唯一对应一个分区")
    target = matches[0]
    device = str(target["device"])
    if (
        target["transport"] != "usb"
        or target["fstype"] not in {"ntfs", "ntfs3"}
        or target["mountpoints"]
        or target["read_only"]
        or not device.startswith("/dev/")
    ):
        raise RuntimeError("仅允许修复未挂载、可写的 USB NTFS 分区")
    return device


def resolve_target(uuid: str) -> str:
    completed = subprocess.run(
        [
            str(LSBLK),
            "--json",
            "--bytes",
            "--output",
            "NAME,PATH,TYPE,FSTYPE,UUID,MOUNTPOINTS,RO,TRAN",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=20,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError("无法读取磁盘列表")
    device = select_target_from_lsblk(json.loads(completed.stdout), uuid)
    metadata = os.stat(device, follow_symlinks=True)
    if not stat.S_ISBLK(metadata.st_mode):
        raise RuntimeError("目标不是块设备")
    return device


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("check", "repair"))
    parser.add_argument("uuid")
    args = parser.parse_args()
    if os.geteuid() != 0:
        print("必须通过 pkexec 以 root 运行", file=sys.stderr)
        return 77
    uuid = args.uuid.strip()
    if not uuid or any(character.isspace() for character in uuid):
        print("UUID 无效", file=sys.stderr)
        return 64
    try:
        device = resolve_target(uuid)
        flag = "-n" if args.action == "check" else "-d"
        completed = subprocess.run(
            [str(NTFSFIX), flag, device],
            stdin=subprocess.DEVNULL,
            stdout=sys.stdout,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=600,
            check=False,
        )
        return completed.returncode
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
