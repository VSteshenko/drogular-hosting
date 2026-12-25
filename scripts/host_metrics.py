"""Read-only macOS and Linux host probes for the existing multi-site collector."""
import ctypes
from datetime import datetime, timezone
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import subprocess
import time

from services import MONITOR, NAMES, UPDATE
from sites import ROOT, unique

DEFAULTS = {"cpu_warn_percent": 90, "memory_warn_percent": 90,
            "disk_warn_free_percent": 15, "disk_critical_free_percent": 5,
            "backup_warn_hours": 36}
UNAVAILABLE = (OSError, ValueError, TypeError, KeyError, IndexError, ArithmeticError,
               subprocess.SubprocessError, RecursionError)


def thresholds(path):
    if path.is_symlink():
        raise ValueError("Unsafe threshold file")
    if not path.exists():
        return DEFAULTS.copy()
    values = json.loads(path.read_text(), object_pairs_hook=unique)
    if not isinstance(values, dict) or values.keys() - DEFAULTS.keys():
        raise ValueError("Unknown threshold")
    for key, value in values.items():
        maximum = 8760 if key == "backup_warn_hours" else 100
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError("Invalid threshold")
    limits = {**DEFAULTS, **values}
    if limits["disk_critical_free_percent"] >= limits["disk_warn_free_percent"]:
        raise ValueError("Critical free space must be below warning")
    return limits


def mac_cpu_ticks():
    # HOST_CPU_LOAD_INFO returns user, system, idle and nice ticks.
    libc = ctypes.CDLL(None)
    ticks = (ctypes.c_uint32 * 4)()
    count = ctypes.c_uint32(len(ticks))
    host = libc.mach_host_self()
    try:
        if libc.host_statistics(host, 3, ticks, ctypes.byref(count)) or count.value != 4:
            raise OSError("Cannot read Mach CPU counters")
        return sum(ticks), ticks[2]
    finally:
        libc.mach_port_deallocate(ctypes.c_uint32.in_dll(libc, "mach_task_self_"), host)


def uptime_seconds():
    if sys.platform == "darwin":
        # Unlike mach_absolute_time, continuous time includes sleep.
        libc = ctypes.CDLL(None)
        scale = (ctypes.c_uint32 * 2)()
        if libc.mach_timebase_info(scale):
            raise OSError("Cannot read Mach timebase")
        libc.mach_continuous_time.restype = ctypes.c_uint64
        return libc.mach_continuous_time() * scale[0] // (scale[1] * 1_000_000_000)
    return int(float(Path("/proc/uptime").read_text().split()[0]))


def mac_memory():
    total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    raw = command("/usr/bin/vm_stat")
    size = re.search(r"page size of (\d+) bytes", raw)
    if not size:
        raise ValueError("Missing VM page size")
    pages = dict(re.findall(r"^Pages (free|inactive|speculative):\s+(\d+)", raw, re.MULTILINE))
    available = int(size[1]) * sum(int(pages[k]) for k in ("free", "inactive", "speculative"))
    return memory_usage(total, available)


def cpu_ticks():
    if sys.platform == "darwin":
        return mac_cpu_ticks()
    with Path("/proc/stat").open() as stream:
        fields = stream.readline().split()
    if fields[0] != "cpu" or len(fields) < 6:
        raise ValueError("Invalid CPU counters")
    # Guest time is already counted in user and nice. I/O wait is idle.
    ticks = [int(n) for n in fields[1:9]]
    return sum(ticks), ticks[3] + ticks[4]


def cpu_percent():
    start, idle = cpu_ticks()
    time.sleep(0.25)
    end, idle_end = cpu_ticks()
    if sys.platform == "darwin" and end == start:
        time.sleep(0.25)
        end, idle_end = cpu_ticks()
    delta = end - start
    if delta <= 0 or not 0 <= idle_end - idle <= delta:
        raise ValueError("Invalid CPU interval")
    return round(100 * (delta - (idle_end - idle)) / delta, 2)


def memory():
    if sys.platform == "darwin":
        return mac_memory()
    values = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, _, value = line.partition(":")
        if key in ("MemTotal", "MemAvailable"):
            values[key] = int(value.split()[0]) * 1024
    return memory_usage(values["MemTotal"], values["MemAvailable"])


def memory_usage(total, available):
    if not 0 <= available <= total or not total:
        raise ValueError("Invalid memory counters")
    return {"total_bytes": total, "available_bytes": available,
            "used_percent": round(100 * (total - available) / total, 2)}


def disk(path):
    usage = shutil.disk_usage(path)
    return {"total_bytes": usage.total, "free_bytes": usage.free,
            "free_percent": round(100 * usage.free / usage.total, 2)}


def command(*args):
    return subprocess.check_output(args, timeout=10, text=True, stderr=subprocess.DEVNULL,
                                   env=dict(os.environ, LC_ALL="C")).strip()


def docker_usage():
    rows = command("docker", "system", "df", "--format", "{{json .}}")
    result = {}
    for line in rows.splitlines():
        row = json.loads(line)
        if row["Type"] not in ("Images", "Containers", "Local Volumes", "Build Cache"):
            continue
        size = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([kKMGTPE]?)B", row["Size"])
        if not size:
            raise ValueError("Invalid Docker size")
        power = "KMGTPE".index(size[2].upper()) + 1 if size[2] else 0
        result[row["Type"].lower().replace(" ", "_")] = {
            "count": int(row["TotalCount"]),
            "size_bytes": int(float(size[1]) * 1000 ** power)}
    if not {"images", "containers"} <= result.keys():
        raise ValueError("Missing Docker statistics")
    return result


def docker_disk():
    if sys.platform == "darwin":
        # Docker Desktop's Linux VM has a separate filesystem.
        return None
    root = Path(command("docker", "info", "--format", "{{.DockerRootDir}}"))
    if not root.is_absolute():
        raise ValueError("Unknown Docker storage")
    return disk(root)


def units():
    fields = "Id,LoadState,ActiveState,UnitFileState,Result"
    raw = command("systemctl", "--system", "show", "--property=" + fields, *NAMES)
    result = {}
    for block in raw.split("\n\n"):
        row = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        name = row.get("Id")
        if name in NAMES:
            result[name] = {key: row.get(key) for key in fields.split(",")[1:]}
    if set(result) != set(NAMES):
        raise ValueError("Incomplete systemd response")
    return result


@lru_cache(maxsize=256)
def verified_time(path, identity, verify):
    # File identity invalidates the cached timestamp on rotation or edits.
    # Do not keep snapshot payloads or site environment values in memory.
    created = datetime.fromisoformat(verify(path)["created"])
    if created.tzinfo != timezone.utc:
        raise ValueError("Invalid snapshot time")
    return created


def backups(folder, verify, now):
    total = 0
    candidates = []

    def fail(error):
        raise error

    if folder.is_symlink():
        raise ValueError("Unsafe backup directory")
    directories = os.walk(folder, onerror=fail) if folder.exists() else ()
    for directory, _, files in directories:
        for name in files:
            path = Path(directory) / name
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue  # Concurrent rotation.
            if not stat.S_ISREG(info.st_mode):
                continue
            total += info.st_size
            if (path.parent in (folder, folder / "automatic")
                    and name.startswith("hosting-") and name.endswith(".json")):
                candidates.append((path, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)))
    result = {"size_bytes": total, "snapshot_count": len(candidates),
              "last_verified": None, "age_seconds": None, "invalid_count": 0}
    latest = None
    for path, identity in candidates:
        try:
            if path.is_symlink():
                raise ValueError("Unexpected link")
            created = verified_time(path, identity, verify)
            if created > now:
                raise ValueError("Invalid snapshot time")
            if latest is None or created > latest:
                latest = created
        except FileNotFoundError:
            continue
        except UNAVAILABLE:
            result["invalid_count"] += 1
    if latest:
        result.update(last_verified=latest.isoformat(), age_seconds=int((now - latest).total_seconds()))
    return result


def collect(layout, verify):
    warnings, critical = [], []

    def probe(name, function, *args):
        try:
            return function(*args)
        except UNAVAILABLE:
            warnings.append(name + ".unavailable")
            return None

    config = layout.config if layout else Path(os.getenv("MULTI_DIR", ROOT / ".multisite"))
    limits = probe("thresholds", thresholds, config / "monitoring.json") or DEFAULTS.copy()
    cpu = probe("cpu", cpu_percent)
    ram = probe("memory", memory)
    uptime = probe("uptime", uptime_seconds)
    if cpu is not None and cpu >= limits["cpu_warn_percent"]:
        warnings.append("cpu.high")
    if ram and ram["used_percent"] >= limits["memory_warn_percent"]:
        warnings.append("memory.high")
    folder = (layout.state if layout else ROOT) / "backups"
    paths = {"root": Path("/"), "state": layout.state, "backups": folder} if layout else {"project": ROOT}
    disks = {name: probe("disk." + name, disk, path) for name, path in paths.items()}
    disks["docker"] = probe("disk.docker", docker_disk)
    for name, usage in disks.items():
        if usage and usage["free_percent"] <= limits["disk_warn_free_percent"]:
            issues = critical if usage["free_percent"] <= limits["disk_critical_free_percent"] else warnings
            issues.append("disk." + name + ".low")
    snapshots = probe("backups", backups, folder, verify, datetime.now(timezone.utc))
    if snapshots:
        if snapshots["invalid_count"]:
            warnings.append("backups.invalid")
        if snapshots["age_seconds"] is None:
            warnings.append("backups.missing")
        elif snapshots["age_seconds"] >= limits["backup_warn_hours"] * 3600:
            warnings.append("backups.stale")
    docker = probe("docker", docker_usage)
    systemd = None
    if layout and sys.platform == "linux" and layout.base.resolve() == Path("/"):
        systemd = probe("systemd", units)
    for name, unit in (systemd or {}).items():
        if unit["LoadState"] == "not-found":
            warnings.append(name + ".missing")
        elif unit["ActiveState"] == "failed" or unit["Result"] not in (None, "", "success"):
            critical.append(name + ".failed")
        elif name == MONITOR or name.endswith(".timer"):
            if name == UPDATE and unit["UnitFileState"] == "disabled":
                continue
            if unit["ActiveState"] != "active" or unit["UnitFileState"] != "enabled":
                warnings.append(name + ".inactive")
    return {"cpu_percent": cpu, "memory": ram, "uptime_seconds": uptime,
            "disks": disks, "docker": docker, "backups": snapshots, "systemd": systemd,
            "thresholds": limits, "warnings": warnings, "critical": critical}
