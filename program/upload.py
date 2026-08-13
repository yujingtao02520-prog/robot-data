"""现场录制上传后端的兼容门面。

实现已按领域模型、扫描、传输和持久化拆分到 :mod:`program.uploading`。
现有 ``from program.upload import ...`` 调用保持有效。
"""
from __future__ import annotations

# 保留这些标准模块别名，兼容已有诊断脚本的 monkeypatch 路径。
import os
import shutil
import subprocess

from program.uploading.models import (
    DEFAULT_DEVICE_STATION_MAP_PATH, DeviceStationMatch,
    DirectoryFilter, DiskInfo, DiskTag, LEGACY_LOG_PATH, LOG_FIELDS,
    PROGRESS_PATTERN, RECORDING_PATTERN, SIZE_MULTIPLIERS, SIZE_PATTERN,
    STATIONS, STATION_BY_ID, SUCCESS_MARKER, SUMMARY_PREFIXES, RecordingInfo,
    Station, UploadSettings, UploadTask, date_from_recording_name, format_size,
    load_device_station_map, normalize_date, parse_size_to_bytes,
    recognize_device_station,
)
from program.uploading.persistence import (
    UploadInstanceLock, UploadLedger, UploadPrefs, upload_task_from_row,
)
from program.uploading.ntfs_repair import (
    NtfsRepairResult, NtfsVolume, discover_ntfs_volumes, parse_lsblk_json,
    passwordless_ntfs_repair_helper, repair_ntfs_volume, repairable_volumes,
)
from program.uploading.scanning import (
    bag_transfer_plan, disk_uuid, discover_recordings, find_small_bags,
    inspect_recording, list_media_disks,
)
from program.uploading.transport import (
    ProcessCallback, UpdateCallback, build_remote_mkdir_command,
    build_rsync_command, classify_rsync_line, close_ssh_control,
    detect_rsync_info_flags, execute_upload_task, read_process_output,
    remote_directory, ssh_control_path, stop_process,
)

__all__ = [
    "DEFAULT_DEVICE_STATION_MAP_PATH", "DeviceStationMatch",
    "DirectoryFilter", "DiskInfo", "DiskTag", "LEGACY_LOG_PATH",
    "LOG_FIELDS", "PROGRESS_PATTERN", "ProcessCallback",
    "RECORDING_PATTERN", "RecordingInfo", "SIZE_MULTIPLIERS",
    "SIZE_PATTERN", "STATIONS", "STATION_BY_ID", "SUCCESS_MARKER",
    "SUMMARY_PREFIXES", "Station", "UpdateCallback",
    "UploadInstanceLock", "UploadLedger", "UploadPrefs",
    "UploadSettings", "UploadTask", "bag_transfer_plan",
    "build_remote_mkdir_command", "build_rsync_command",
    "classify_rsync_line", "close_ssh_control",
    "date_from_recording_name", "detect_rsync_info_flags", "disk_uuid",
    "discover_recordings", "execute_upload_task", "find_small_bags",
    "format_size", "inspect_recording", "list_media_disks",
    "NtfsRepairResult", "NtfsVolume", "discover_ntfs_volumes",
    "parse_lsblk_json", "passwordless_ntfs_repair_helper",
    "repair_ntfs_volume", "repairable_volumes",
    "load_device_station_map",
    "normalize_date", "parse_size_to_bytes", "read_process_output",
    "recognize_device_station", "remote_directory", "ssh_control_path", "stop_process",
    "upload_task_from_row",
]
