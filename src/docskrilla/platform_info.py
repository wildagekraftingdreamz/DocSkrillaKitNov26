"""Host platform facts used by diagnostics, reports and the build scripts.

Standard library only: on rescue media there is no package index, so nothing
here may import a third-party module.
"""

from __future__ import annotations

import ctypes
import datetime as dt
import os
import platform
import shutil
import socket
import subprocess
import sys
from dataclasses import asdict, dataclass, field

GIB = 1024 ** 3
MIB = 1024 ** 2


def os_family() -> str:
    """Return 'windows', 'linux', 'darwin' or 'unknown'."""
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform == "darwin":
        return "darwin"
    return "unknown"


def run_capture(argv, timeout: float = 8.0) -> tuple[int, str]:
    """Run a command, returning (exit_code, combined_output).

    Never raises: a missing or blocked binary reports 127 and empty output so
    callers can downgrade the check to 'skip' instead of crashing a scan.
    """
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            errors="replace",
        )
    except (OSError, subprocess.SubprocessError):
        return 127, ""
    return proc.returncode, f"{proc.stdout or ''}{proc.stderr or ''}"


def _first_line(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


# --------------------------------------------------------------------------
# Memory
# --------------------------------------------------------------------------

class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _windows_memory() -> tuple[int | None, int | None]:
    try:
        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(_MemoryStatusEx)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None, None
        return int(status.ullTotalPhys), int(status.ullAvailPhys)
    except (AttributeError, OSError, ValueError):
        return None, None


def _linux_memory() -> tuple[int | None, int | None]:
    total = available = None
    for line in _read_text("/proc/meminfo").splitlines():
        key, _, value = line.partition(":")
        parts = value.split()
        if not parts:
            continue
        try:
            kib = int(parts[0])
        except ValueError:
            continue
        if key == "MemTotal":
            total = kib * 1024
        elif key == "MemAvailable":
            available = kib * 1024
    return total, available


def memory_bytes() -> tuple[int | None, int | None]:
    """Return (total, available) physical memory in bytes."""
    family = os_family()
    if family == "windows":
        return _windows_memory()
    if family == "linux":
        return _linux_memory()
    if family == "darwin":
        code, out = run_capture(["sysctl", "-n", "hw.memsize"], timeout=4)
        if code == 0 and out.strip().isdigit():
            total = int(out.strip())
            return total, None
    return None, None


# --------------------------------------------------------------------------
# CPU
# --------------------------------------------------------------------------

def cpu_model() -> str:
    family = os_family()
    if family == "windows":
        try:
            import winreg  # type: ignore[import-not-found]

            key_path = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
                value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
            return str(value).strip()
        except (ImportError, OSError):
            return platform.processor() or "unknown"
    if family == "linux":
        for line in _read_text("/proc/cpuinfo").splitlines():
            if line.lower().startswith("model name"):
                return line.partition(":")[2].strip() or "unknown"
        return "unknown"
    if family == "darwin":
        code, out = run_capture(["sysctl", "-n", "machdep.cpu.brand_string"], timeout=4)
        if code == 0:
            return out.strip() or "unknown"
    return platform.processor() or "unknown"


def cpu_physical_cores() -> int | None:
    if os_family() == "linux":
        # Count distinct (physical package, core) pairs across /proc/cpuinfo blocks.
        cores: set[tuple[str, str]] = set()
        for block in _read_text("/proc/cpuinfo").split("\n\n"):
            fields = {}
            for line in block.splitlines():
                key, separator, value = line.partition(":")
                if separator:
                    fields[key.strip()] = value.strip()
            if "physical id" in fields and "core id" in fields:
                cores.add((fields["physical id"], fields["core id"]))
        if cores:
            return len(cores)
        return None
    if os_family() == "darwin":
        code, out = run_capture(["sysctl", "-n", "hw.physicalcpu"], timeout=4)
        if code == 0 and out.strip().isdigit():
            return int(out.strip())
        return None
    if os_family() == "windows":
        code, out = run_capture(
            ["wmic", "cpu", "get", "NumberOfCores", "/value"], timeout=6
        )
        if code == 0:
            for line in out.splitlines():
                if "=" in line:
                    _, _, value = line.partition("=")
                    if value.strip().isdigit():
                        return int(value.strip())
    return None


# --------------------------------------------------------------------------
# Uptime, firmware, volumes
# --------------------------------------------------------------------------

def uptime_seconds() -> int | None:
    family = os_family()
    if family == "windows":
        try:
            return int(ctypes.windll.kernel32.GetTickCount64() / 1000)
        except (AttributeError, OSError, ValueError):
            return None
    if family == "linux":
        content = _read_text("/proc/uptime").split()
        if content:
            try:
                return int(float(content[0]))
            except ValueError:
                return None
    if family == "darwin":
        code, out = run_capture(["sysctl", "-n", "kern.boottime"], timeout=4)
        if code == 0 and "sec =" in out:
            digits = "".join(ch for ch in out.split("sec =")[1].split(",")[0] if ch.isdigit())
            if digits:
                return max(0, int(dt.datetime.now().timestamp()) - int(digits))
    return None


def firmware_mode() -> str:
    """Best-effort 'uefi' / 'bios' / 'unknown'."""
    if os_family() == "windows":
        try:
            firmware_type = ctypes.c_int()
            if ctypes.windll.kernel32.GetFirmwareType(ctypes.byref(firmware_type)):
                return {1: "bios", 2: "uefi"}.get(firmware_type.value, "unknown")
        except (AttributeError, OSError):
            return "unknown"
    elif os_family() == "linux":
        return "uefi" if os.path.isdir("/sys/firmware/efi") else "bios"
        # a Linux live session is effectively always UEFI-capable
    return "unknown"


def volumes() -> list[dict]:
    """Mounted volumes with total/free bytes."""
    found: list[dict] = []
    if os_family() == "windows":
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            root = f"{letter}:\\"
            if not os.path.exists(root):
                continue
            try:
                usage = shutil.disk_usage(root)
            except OSError:
                continue
            found.append(
                {
                    "path": root,
                    "total": usage.total,
                    "free": usage.free,
                    "used": usage.used,
                }
            )
    else:
        for root in ("/", "/home"):
            if not os.path.isdir(root):
                continue
            try:
                usage = shutil.disk_usage(root)
            except OSError:
                continue
            found.append(
                {
                    "path": root,
                    "total": usage.total,
                    "free": usage.free,
                    "used": usage.used,
                }
            )
    return found


def internet_reachable(host: str = "1.1.1.1", port: int = 53, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def hostname() -> str:
    try:
        return socket.gethostname() or "unknown"
    except OSError:
        return "unknown"


@dataclass
class HostSnapshot:
    """Serialisable summary of the machine the toolkit is running on."""

    family: str
    system: str
    release: str
    version: str
    machine: str
    python: str
    hostname: str
    user: str
    elevated: bool
    cpu_model: str
    cpu_logical: int
    cpu_physical: int | None
    memory_total: int | None
    memory_available: int | None
    uptime_seconds: int | None
    firmware: str
    volumes: list[dict] = field(default_factory=list)
    captured_at: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def is_elevated() -> bool:
    """True when running with administrator/root rights."""
    if os_family() == "windows":
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except (AttributeError, OSError):
            return False
    try:
        return os.geteuid() == 0  # type: ignore[attr-defined]
    except AttributeError:
        return False


def snapshot() -> HostSnapshot:
    total, available = memory_bytes()
    return HostSnapshot(
        family=os_family(),
        system=platform.system(),
        release=platform.release(),
        version=platform.version(),
        machine=platform.machine(),
        python=platform.python_version(),
        hostname=hostname(),
        user=os.environ.get("USERNAME") or os.environ.get("USER") or "unknown",
        elevated=is_elevated(),
        cpu_model=cpu_model(),
        cpu_logical=os.cpu_count() or 0,
        cpu_physical=cpu_physical_cores(),
        memory_total=total,
        memory_available=available,
        uptime_seconds=uptime_seconds(),
        firmware=firmware_mode(),
        volumes=volumes(),
        captured_at=dt.datetime.now().astimezone().isoformat(timespec="seconds"),
    )


def human_bytes(value: int | None) -> str:
    if value is None:
        return "unknown"
    if value >= GIB:
        return f"{value / GIB:.1f} GiB"
    if value >= MIB:
        return f"{value / MIB:.0f} MiB"
    return f"{value} B"
