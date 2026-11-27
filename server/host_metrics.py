"""Read-only, sampled resource usage for the Windows account host."""

import csv
import ctypes
import os
import shutil
import subprocess
import threading
import time
from ctypes import wintypes


class MemoryStatus(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("load", wintypes.DWORD),
        ("physical_total", ctypes.c_uint64),
        ("physical_available", ctypes.c_uint64),
        ("pagefile_total", ctypes.c_uint64),
        ("pagefile_available", ctypes.c_uint64),
        ("virtual_total", ctypes.c_uint64),
        ("virtual_available", ctypes.c_uint64),
        ("extended_available", ctypes.c_uint64),
    ]


def memory_usage():
    state = MemoryStatus()
    state.size = ctypes.sizeof(state)
    if os.name != "nt" or not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)):
        return None
    return {
        "total_bytes": state.physical_total,
        "used_bytes": state.physical_total - state.physical_available,
    }


def cpu_times():
    if os.name != "nt":
        return None
    entries = [wintypes.FILETIME() for _ in range(3)]
    if not ctypes.windll.kernel32.GetSystemTimes(*(ctypes.byref(value) for value in entries)):
        return None
    idle, kernel, user = [(value.dwHighDateTime << 32) | value.dwLowDateTime for value in entries]
    return idle, kernel + user


def graphics_usage():
    executable = shutil.which("nvidia-smi")
    if executable is None:
        return None
    try:
        result = subprocess.run(
            [
                executable,
                "--query-gpu=name,memory.total,memory.used,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            check=True,
            timeout=2,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    cards = []
    for row in list(csv.reader(result.stdout.splitlines(), skipinitialspace=True))[:16]:
        if len(row) != 4:
            continue
        name, capacity, used, load = [entry.strip() for entry in row]
        cards.append(
            {
                "name": name[:160],
                "total_mib": int(capacity) if capacity.isdecimal() else None,
                "used_mib": int(used) if used.isdecimal() else None,
                "utilization_percent": int(load) if load.isdecimal() else None,
            }
        )
    return cards or None


class HostMetrics:
    def __init__(self):
        self.lock = threading.Lock()
        self.previous_cpu = cpu_times()
        self.last_sample = None
        self.last_at = 0.0

    def snapshot(self):
        with self.lock:
            now = time.monotonic()
            if self.last_sample is not None and now - self.last_at < 2.0:
                return self.last_sample
            current = cpu_times()
            load = None
            if current and self.previous_cpu:
                elapsed = current[1] - self.previous_cpu[1]
                idle = current[0] - self.previous_cpu[0]
                if elapsed > 0 and 0 <= idle <= elapsed:
                    load = round(100 * (elapsed - idle) / elapsed, 1)
            self.previous_cpu = current
            self.last_sample = {
                "cpu_percent": load,
                "ram": memory_usage(),
                "gpus": graphics_usage(),
            }
            self.last_at = time.monotonic()
            return self.last_sample
