"""Resource monitoring (CPU, RAM, disk) via psutil."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

import psutil


def disk_free_bytes(path: Path) -> int:
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    return shutil.disk_usage(p).free


def snapshot(path: Path | None = None, pid: int | None = None) -> dict[str, Any]:
    vm = psutil.virtual_memory()
    data: dict[str, Any] = {
        "cpu_percent": psutil.cpu_percent(interval=None),
        "cpu_count_logical": psutil.cpu_count(logical=True),
        "cpu_count_physical": psutil.cpu_count(logical=False),
        "ram_total_bytes": vm.total,
        "ram_used_percent": vm.percent,
        "ram_available_bytes": vm.available,
    }
    if path is not None:
        try:
            data["disk_free_bytes"] = disk_free_bytes(path)
        except OSError:
            data["disk_free_bytes"] = None
    if pid:
        try:
            proc = psutil.Process(pid)
            rss = proc.memory_info().rss
            for child in proc.children(recursive=True):
                try:
                    rss += child.memory_info().rss
                except psutil.Error:
                    pass
            data["process_rss_bytes"] = rss
        except psutil.Error:
            data["process_rss_bytes"] = None
    return data


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        proc = psutil.Process(pid)
        return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def current_pid() -> int:
    return os.getpid()
