"""Built-in diagnostic checks.

Each check is read-only and returns one CheckResult. Checks that cannot run in
the current environment (missing binary, no permission, wrong OS) return
status "skip" rather than "fail", so a report never lies about a machine.
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
from dataclasses import asdict, dataclass, field

from docskrilla import platform_info as pi

OK = "ok"
WARN = "warn"
FAIL = "fail"
SKIP = "skip"
STATUSES = (OK, WARN, FAIL, SKIP)

LOW_DISK_RATIO = 0.10          # < 10% free on a system volume is a warning
LOW_DISK_RATIO_CRITICAL = 0.03
LOW_MEMORY_RATIO = 0.08
VERY_LONG_UPTIME_DAYS = 30

WINDOWS_CRITICAL_SERVICES = ("RpcSs", "DcomLaunch", "EventLog", "PlugPlay")


@dataclass
class CheckResult:
    id: str
    title: str
    status: str
    summary: str
    details: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def _check_os() -> CheckResult:
    family = pi.os_family()
    snap = pi.snapshot()
    if family == "unknown":
        return CheckResult("os", "Operating system", WARN, "Unrecognised platform")
    end_of_life = {
        ("windows", "5.1"): "Windows XP",
        ("windows", "6.0"): "Windows Vista",
        ("windows", "6.1"): "Windows 7",
        ("windows", "6.2"): "Windows 8",
        ("windows", "6.3"): "Windows 8.1",
    }.get((family, snap.release))
    details = {
        "system": snap.system,
        "release": snap.release,
        "version": snap.version,
        "architecture": snap.machine,
        "firmware": snap.firmware,
        "elevated": snap.elevated,
        "python": snap.python,
    }
    if end_of_life:
        return CheckResult(
            "os",
            "Operating system",
            WARN,
            f"{end_of_life} is end-of-life and receives no security updates",
            details,
        )
    return CheckResult("os", "Operating system", OK, f"{snap.system} {snap.release}", details)


def _check_cpu() -> CheckResult:
    model = pi.cpu_model()
    logical = os.cpu_count() or 0
    physical = pi.cpu_physical_cores()
    details = {"model": model, "logical_cores": logical, "physical_cores": physical}
    if not logical:
        return CheckResult("cpu", "Processor", WARN, "Core count unavailable", details)
    if logical == 1:
        return CheckResult("cpu", "Processor", WARN, f"{model} (single core)", details)
    return CheckResult("cpu", "Processor", OK, f"{model} ({logical} threads)", details)


def _check_memory() -> CheckResult:
    total, available = pi.memory_bytes()
    details = {"total_bytes": total, "available_bytes": available}
    if not total:
        return CheckResult("memory", "Memory", SKIP, "Total memory unavailable on this host", details)
    if total < 2 * pi.GIB:
        return CheckResult(
            "memory",
            "Memory",
            WARN,
            f"{pi.human_bytes(total)} installed - below the 2 GiB floor for rescue tools",
            details,
        )
    if available is not None and available / total < LOW_MEMORY_RATIO:
        return CheckResult(
            "memory",
            "Memory",
            WARN,
            f"{pi.human_bytes(available)} of {pi.human_bytes(total)} available",
            details,
        )
    suffix = f", {pi.human_bytes(available)} free" if available else ""
    return CheckResult("memory", "Memory", OK, f"{pi.human_bytes(total)}{suffix}", details)


def _check_storage() -> CheckResult:
    vols = pi.volumes()
    if not vols:
        return CheckResult("storage", "Storage volumes", SKIP, "No mounted volumes reported")
    worst = None
    for vol in vols:
        if not vol["total"]:
            continue
        ratio = vol["free"] / vol["total"]
        if worst is None or ratio < worst[1]:
            worst = (vol, ratio)
    details = {
        "volumes": [
            {
                "path": v["path"],
                "total": pi.human_bytes(v["total"]),
                "free": pi.human_bytes(v["free"]),
                "free_ratio": round(v["free"] / v["total"], 4) if v["total"] else None,
            }
            for v in vols
        ]
    }
    if worst is None:
        return CheckResult("storage", "Storage volumes", SKIP, "Volume sizes unreadable", details)
    vol, ratio = worst
    summary = f"{vol['path']} has {pi.human_bytes(vol['free'])} free of {pi.human_bytes(vol['total'])}"
    if ratio < LOW_DISK_RATIO_CRITICAL:
        return CheckResult("storage", "Storage volumes", FAIL, summary + " (critical)", details)
    if ratio < LOW_DISK_RATIO:
        return CheckResult("storage", "Storage volumes", WARN, summary + " (low)", details)
    return CheckResult("storage", "Storage volumes", OK, f"{len(vols)} volume(s), tightest: {summary}", details)


def _check_uptime() -> CheckResult:
    seconds = pi.uptime_seconds()
    if seconds is None:
        return CheckResult("uptime", "Uptime", SKIP, "Uptime unavailable")
    days = seconds / 86400
    details = {"seconds": seconds, "days": round(days, 2)}
    if days >= VERY_LONG_UPTIME_DAYS:
        return CheckResult(
            "uptime",
            "Uptime",
            WARN,
            f"Up {days:.0f} days - pending updates and memory leaks are likely",
            details,
        )
    return CheckResult("uptime", "Uptime", OK, f"Up {days:.1f} days", details)


def _check_smart() -> CheckResult:
    smartctl = shutil.which("smartctl")
    if not smartctl:
        return CheckResult(
            "smart",
            "Disk health (SMART)",
            SKIP,
            "smartctl not present - install smartmontools on the rescue image",
        )
    code, out = pi.run_capture([smartctl, "--scan-open"], timeout=20)
    if code != 0:
        return CheckResult(
            "smart",
            "Disk health (SMART)",
            SKIP,
            "smartctl could not enumerate drives (needs elevation)",
            {"output": pi._first_line(out)},
        )
    devices = [line.split()[0] for line in out.splitlines() if line.strip() and not line.startswith("#")]
    if not devices:
        return CheckResult("smart", "Disk health (SMART)", SKIP, "No SMART-capable drives found")
    verdicts = {}
    worst = OK
    for device in devices:
        code, out = pi.run_capture([smartctl, "-H", "-A", device], timeout=25)
        failing = "FAILED!" in out or "FAILING_NOW" in out
        verdicts[device] = "fail" if failing else ("ok" if code == 0 else "unknown")
        if failing:
            worst = FAIL
    summary = ", ".join(f"{dev}: {state}" for dev, state in verdicts.items())
    return CheckResult("smart", "Disk health (SMART)", worst, summary, {"devices": verdicts})


def _check_windows_boot() -> CheckResult:
    bcdedit = shutil.which("bcdedit")
    if not bcdedit:
        return CheckResult("boot", "Boot configuration", SKIP, "bcdedit not available")
    code, out = pi.run_capture([bcdedit, "/enum", "{current}"], timeout=15)
    if code != 0:
        return CheckResult(
            "boot",
            "Boot configuration",
            SKIP,
            "bcdedit needs an elevated shell",
        )
    loader = "Windows Boot Loader" in out
    pending = _pending_reboot()
    details = {"boot_loader_present": loader, "pending_reboot": pending}
    if not loader:
        return CheckResult("boot", "Boot configuration", FAIL, "No current boot loader entry", details)
    if pending:
        return CheckResult(
            "boot",
            "Boot configuration",
            WARN,
            "Boot entry present; a reboot is pending (updates or driver install)",
            details,
        )
    return CheckResult("boot", "Boot configuration", OK, "Boot loader entry present", details)


def _pending_reboot() -> bool | None:
    if pi.os_family() != "windows":
        return None
    try:
        import winreg  # type: ignore[import-not-found]

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager",
        ) as key:
            try:
                value, _ = winreg.QueryValueEx(key, "PendingFileRenameOperations")
                return bool(value)
            except FileNotFoundError:
                return False
    except (ImportError, OSError):
        return None


def _check_services() -> CheckResult:
    if pi.os_family() != "windows":
        return CheckResult("services", "Critical services", SKIP, "Windows-only check")
    state = {}
    for service in WINDOWS_CRITICAL_SERVICES:
        code, out = pi.run_capture(["sc", "query", service], timeout=10)
        if code != 0:
            state[service] = "unknown"
        elif "RUNNING" in out:
            state[service] = "running"
        elif "STOPPED" in out:
            state[service] = "stopped"
        else:
            state[service] = "unknown"
    stopped = [name for name, value in state.items() if value == "stopped"]
    if stopped:
        return CheckResult(
            "services",
            "Critical services",
            FAIL,
            f"Stopped: {', '.join(stopped)}",
            {"services": state},
        )
    return CheckResult(
        "services",
        "Critical services",
        OK,
        f"{len(state)} core services responding",
        {"services": state},
    )


def _check_registry() -> CheckResult:
    if pi.os_family() != "windows":
        return CheckResult("registry", "Registry health", SKIP, "Windows-only check")
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return CheckResult("registry", "Registry health", SKIP, "winreg unavailable")
    loadable = 0
    autoruns = 0
    probe = [
        r"SYSTEM\CurrentControlSet\Control",
        r"SOFTWARE\Microsoft\Windows\CurrentVersion",
        r"SOFTWARE\Microsoft\Windows NT\CurrentVersion",
    ]
    for path in probe:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path):
                loadable += 1
        except OSError:
            continue
    for path in (
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run",
        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Run",
    ):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
                for index in range(winreg.QueryInfoKey(key)[1]):
                    name, _, _ = winreg.EnumValue(key, index)
                    if name:
                        autoruns += 1
        except OSError:
            continue
    details = {"hives_probed": len(probe), "hives_loadable": loadable, "machine_autoruns": autoruns}
    if loadable < len(probe):
        return CheckResult(
            "registry",
            "Registry health",
            WARN,
            f"{loadable}/{len(probe)} core keys readable",
            details,
        )
    if autoruns > 25:
        return CheckResult(
            "registry",
            "Registry health",
            WARN,
            f"{autoruns} machine-wide startup entries - review for unwanted autostarts",
            details,
        )
    return CheckResult("registry", "Registry health", OK, f"{autoruns} startup entries", details)


def _check_security() -> CheckResult:
    family = pi.os_family()
    details: dict = {}
    if family == "windows":
        try:
            import winreg  # type: ignore[import-not-found]

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows Defender"
            ) as key:
                try:
                    disabled, _ = winreg.QueryValueEx(key, "DisableAntiSpyware")
                    details["defender_disabled"] = bool(disabled)
                except FileNotFoundError:
                    details["defender_disabled"] = False
        except (ImportError, OSError):
            details["defender_disabled"] = None
        code, out = pi.run_capture(["netsh", "advfirewall", "show", "allprofiles", "state"], timeout=15)
        if code == 0:
            details["firewall_profiles_on"] = sum(
                1 for line in out.splitlines() if line.strip().upper().endswith("ON")
            )
        if details.get("defender_disabled") is True:
            return CheckResult(
                "security",
                "Security posture",
                FAIL,
                "Windows Defender is disabled by policy",
                details,
            )
        if details.get("firewall_profiles_on") == 0:
            return CheckResult(
                "security",
                "Security posture",
                WARN,
                "Windows Firewall is off on every profile",
                details,
            )
        return CheckResult("security", "Security posture", OK, "No Defender policy block found", details)
    if family == "linux":
        for tool in ("ufw", "firewall-cmd", "nft"):
            if shutil.which(tool):
                details["firewall_tool"] = tool
                break
        if "firewall_tool" not in details:
            return CheckResult(
                "security", "Security posture", SKIP, "No host firewall tooling detected", details
            )
        return CheckResult(
            "security",
            "Security posture",
            OK,
            f"Firewall tooling present ({details['firewall_tool']})",
            details,
        )
    return CheckResult("security", "Security posture", SKIP, "No posture probe for this OS")


def _check_network() -> CheckResult:
    reached = pi.internet_reachable()
    details = {"dns_tcp_1_1_1_1": reached}
    if reached:
        return CheckResult("network", "Network reachability", OK, "Internet reachable (TCP 53)", details)
    return CheckResult(
        "network",
        "Network reachability",
        WARN,
        "No internet route - offline repair still works, updates do not",
        details,
    )


CHECKS = {
    "os": _check_os,
    "cpu": _check_cpu,
    "memory": _check_memory,
    "storage": _check_storage,
    "uptime": _check_uptime,
    "smart": _check_smart,
    "boot": _check_windows_boot,
    "services": _check_services,
    "registry": _check_registry,
    "security": _check_security,
    "network": _check_network,
}


def available_check_ids() -> list[str]:
    return list(CHECKS)


def run_all(only: list[str] | None = None, skip: list[str] | None = None) -> list[CheckResult]:
    """Run checks in a stable order; unknown ids are ignored."""
    skip = set(skip or [])
    wanted = [cid for cid in CHECKS if cid not in skip]
    if only:
        unknown = [cid for cid in only if cid not in CHECKS]
        if unknown:
            raise ValueError(f"unknown check id(s): {', '.join(unknown)}")
        wanted = [cid for cid in wanted if cid in only]
    results: list[CheckResult] = []
    for cid in wanted:
        try:
            results.append(CHECKS[cid]())
        except Exception as exc:  # a broken check must not abort the scan
            results.append(
                CheckResult(
                    cid,
                    cid.replace("_", " ").title(),
                    SKIP,
                    f"Check raised {type(exc).__name__}: {exc}",
                )
            )
    return results


def summarise(results: list[CheckResult]) -> dict:
    counts = {status: 0 for status in STATUSES}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    worst = OK
    for status in (FAIL, WARN, SKIP):
        if counts.get(status):
            worst = status
            break
    return {"counts": counts, "worst": worst, "total": len(results), "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds")}
