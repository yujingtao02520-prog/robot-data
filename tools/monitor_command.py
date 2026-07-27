#!/usr/bin/env python3
"""Run a command while sampling host, process-tree, disk, and NVIDIA GPU usage."""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import threading
import time
from typing import Any


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-csv", type=Path, required=True)
    parser.add_argument("--summary-json", type=Path, required=True)
    parser.add_argument("--stdout-log", type=Path, required=True)
    parser.add_argument("--stderr-log", type=Path, required=True)
    parser.add_argument("--disk-path", type=Path, default=Path.cwd())
    parser.add_argument("--sample-seconds", type=float, default=1.0)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.command and args.command[0] == "--":
        args.command = args.command[1:]
    if not args.command:
        parser.error("a command is required after --")
    return args


def _read_cpu() -> tuple[int, int]:
    fields = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0].split()
    values = [int(value) for value in fields[1:]]
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return sum(values), idle


def _read_memory() -> tuple[int, int]:
    values: dict[str, int] = {}
    for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
        key, raw = line.split(":", 1)
        values[key] = int(raw.strip().split()[0]) * 1024
    return values["MemTotal"], values["MemAvailable"]


def _disk_device(path: Path) -> tuple[int, int]:
    device = path.resolve().stat().st_dev
    return os.major(device), os.minor(device)


def _read_disk(device: tuple[int, int]) -> tuple[int, int]:
    major, minor = device
    for line in Path("/proc/diskstats").read_text(encoding="utf-8").splitlines():
        fields = line.split()
        if int(fields[0]) == major and int(fields[1]) == minor:
            return int(fields[5]) * 512, int(fields[9]) * 512
    return 0, 0


def _proc_stat(pid: int) -> tuple[int, int, int] | None:
    try:
        fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").split()
        return int(fields[3]), int(fields[13]) + int(fields[14]), int(fields[23])
    except (OSError, ValueError, IndexError):
        return None


def _process_tree(root_pid: int) -> set[int]:
    parent_map: dict[int, list[int]] = {}
    for item in Path("/proc").iterdir():
        if not item.name.isdigit():
            continue
        stat = _proc_stat(int(item.name))
        if stat is not None:
            parent_map.setdefault(stat[0], []).append(int(item.name))
    found = {root_pid}
    pending = [root_pid]
    while pending:
        parent = pending.pop()
        for child in parent_map.get(parent, ()):
            if child not in found:
                found.add(child)
                pending.append(child)
    return found


def _process_metrics(pids: set[int]) -> tuple[int, int, int, int, str]:
    cpu_ticks = rss_bytes = read_bytes = write_bytes = 0
    names: set[str] = set()
    for pid in pids:
        stat = _proc_stat(pid)
        if stat is not None:
            cpu_ticks += stat[1]
            rss_bytes += stat[2] * os.sysconf("SC_PAGE_SIZE")
        try:
            io_values = {}
            for line in Path(f"/proc/{pid}/io").read_text(encoding="utf-8").splitlines():
                key, value = line.split(":", 1)
                io_values[key] = int(value.strip())
            read_bytes += io_values.get("read_bytes", 0)
            write_bytes += io_values.get("write_bytes", 0)
        except (OSError, ValueError):
            pass
        try:
            names.add(Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip())
        except OSError:
            pass
    return cpu_ticks, rss_bytes, read_bytes, write_bytes, ",".join(sorted(names))


def _gpu_metrics() -> dict[str, float | None]:
    fields = [
        "utilization.gpu",
        "utilization.memory",
        "memory.used",
        "power.draw",
        "temperature.gpu",
        "utilization.encoder",
        "utilization.decoder",
    ]
    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                f"--query-gpu={','.join(fields)}",
                "--format=csv,noheader,nounits",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        )
        values = [value.strip() for value in result.stdout.splitlines()[0].split(",")]
        return {
            name: (None if value in {"N/A", "[N/A]"} else float(value))
            for name, value in zip(fields, values)
        }
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return {name: None for name in fields}


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * percentile / 100.0
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def _summarize(rows: list[dict[str, Any]], field: str) -> dict[str, float | None]:
    values = [
        float(row[field])
        for row in rows
        if row.get(field) is not None
    ]
    return {
        "mean": round(statistics.fmean(values), 3) if values else None,
        "p95": round(_percentile(values, 95.0), 3) if values else None,
        "max": round(max(values), 3) if values else None,
    }


def main() -> int:
    args = parse_args()
    for path in (
        args.output_csv,
        args.summary_json,
        args.stdout_log,
        args.stderr_log,
    ):
        path.parent.mkdir(parents=True, exist_ok=True)

    phase = {"value": "startup"}
    phase_lock = threading.Lock()

    def copy_output(source: Any, target: Any, detect_phase: bool) -> None:
        for line in iter(source.readline, ""):
            target.write(line)
            target.flush()
            if not detect_phase:
                continue
            with phase_lock:
                if "开始 D2C 解析" in line:
                    phase["value"] = "rgbd"
                elif "独立回放 Bag 导出完整 IMU" in line or line.startswith("IMU："):
                    phase["value"] = "imu"
                elif "生成独立 RGB 视频" in line or "生成 RGB 视频" in line:
                    phase["value"] = "video"

    started_wall = datetime.now(timezone.utc)
    started = time.perf_counter()
    with args.stdout_log.open("w", encoding="utf-8") as stdout_log, args.stderr_log.open(
        "w", encoding="utf-8"
    ) as stderr_log:
        process = subprocess.Popen(
            args.command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        assert process.stdout is not None
        assert process.stderr is not None
        stdout_thread = threading.Thread(
            target=copy_output,
            args=(process.stdout, stdout_log, True),
            daemon=True,
        )
        stderr_thread = threading.Thread(
            target=copy_output,
            args=(process.stderr, stderr_log, False),
            daemon=True,
        )
        stdout_thread.start()
        stderr_thread.start()

        disk_device = _disk_device(args.disk_path)
        clock_ticks = os.sysconf("SC_CLK_TCK")
        previous_time = time.perf_counter()
        previous_cpu = _read_cpu()
        previous_disk = _read_disk(disk_device)
        initial_pids = _process_tree(process.pid)
        initial_process = _process_metrics(initial_pids)
        previous_process_cpu = initial_process[0]
        previous_process_io = (initial_process[2], initial_process[3])
        rows: list[dict[str, Any]] = []
        time.sleep(args.sample_seconds)

        while process.poll() is None:
            sample_started = time.perf_counter()
            pids = _process_tree(process.pid)
            proc_cpu, proc_rss, proc_read, proc_write, proc_names = _process_metrics(pids)
            system_cpu = _read_cpu()
            disk = _read_disk(disk_device)
            mem_total, mem_available = _read_memory()
            gpu = _gpu_metrics()
            now = time.perf_counter()
            elapsed = max(now - previous_time, 1e-9)
            total_delta = system_cpu[0] - previous_cpu[0]
            idle_delta = system_cpu[1] - previous_cpu[1]
            with phase_lock:
                current_phase = phase["value"]
            rows.append(
                {
                    "elapsed_seconds": round(now - started, 3),
                    "phase": current_phase,
                    "system_cpu_percent": round(
                        100.0 * (total_delta - idle_delta) / total_delta,
                        3,
                    )
                    if total_delta > 0
                    else None,
                    "load_1m": os.getloadavg()[0],
                    "memory_used_gib": round((mem_total - mem_available) / 2**30, 4),
                    "memory_used_percent": round(
                        100.0 * (mem_total - mem_available) / mem_total,
                        3,
                    ),
                    "process_count": len(pids),
                    "process_names": proc_names,
                    "process_cpu_percent": round(
                        max(0, proc_cpu - previous_process_cpu)
                        / clock_ticks
                        / elapsed
                        * 100.0,
                        3,
                    ),
                    "process_rss_gib": round(proc_rss / 2**30, 4),
                    "process_read_mib_s": round(
                        max(0, proc_read - previous_process_io[0]) / 2**20 / elapsed,
                        4,
                    ),
                    "process_write_mib_s": round(
                        max(0, proc_write - previous_process_io[1]) / 2**20 / elapsed,
                        4,
                    ),
                    "disk_read_mib_s": round(
                        max(0, disk[0] - previous_disk[0]) / 2**20 / elapsed,
                        4,
                    ),
                    "disk_write_mib_s": round(
                        max(0, disk[1] - previous_disk[1]) / 2**20 / elapsed,
                        4,
                    ),
                    "gpu_util_percent": gpu["utilization.gpu"],
                    "gpu_memory_util_percent": gpu["utilization.memory"],
                    "gpu_memory_used_mib": gpu["memory.used"],
                    "gpu_power_w": gpu["power.draw"],
                    "gpu_temperature_c": gpu["temperature.gpu"],
                    "gpu_encoder_percent": gpu["utilization.encoder"],
                    "gpu_decoder_percent": gpu["utilization.decoder"],
                }
            )
            previous_time = now
            previous_cpu = system_cpu
            previous_disk = disk
            previous_process_cpu = proc_cpu
            previous_process_io = (proc_read, proc_write)
            delay = max(0.0, args.sample_seconds - (time.perf_counter() - sample_started))
            if delay:
                time.sleep(delay)

        returncode = process.wait()
        stdout_thread.join(timeout=5)
        stderr_thread.join(timeout=5)

    finished = time.perf_counter()
    fieldnames = list(rows[0]) if rows else []
    with args.output_csv.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    metric_fields = [
        "system_cpu_percent",
        "memory_used_gib",
        "memory_used_percent",
        "process_cpu_percent",
        "process_rss_gib",
        "process_read_mib_s",
        "process_write_mib_s",
        "disk_read_mib_s",
        "disk_write_mib_s",
        "gpu_util_percent",
        "gpu_memory_used_mib",
        "gpu_power_w",
        "gpu_temperature_c",
        "gpu_encoder_percent",
        "gpu_decoder_percent",
    ]
    summary = {
        "command": args.command,
        "root_pid": process.pid,
        "returncode": returncode,
        "started_at_utc": started_wall.isoformat(),
        "wall_seconds": round(finished - started, 3),
        "sample_interval_seconds": args.sample_seconds,
        "sample_count": len(rows),
        "disk_device_major_minor": list(disk_device),
        "metrics": {field: _summarize(rows, field) for field in metric_fields},
        "phases": {
            phase_name: {
                "sample_count": len(phase_rows),
                "elapsed_span_seconds": (
                    round(
                        phase_rows[-1]["elapsed_seconds"]
                        - phase_rows[0]["elapsed_seconds"],
                        3,
                    )
                    if len(phase_rows) > 1
                    else 0.0
                ),
                "metrics": {
                    field: _summarize(phase_rows, field)
                    for field in metric_fields
                },
            }
            for phase_name in sorted({row["phase"] for row in rows})
            if (phase_rows := [row for row in rows if row["phase"] == phase_name])
        },
    }
    args.summary_json.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return returncode


if __name__ == "__main__":
    raise SystemExit(main())
