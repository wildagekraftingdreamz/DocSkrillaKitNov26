"""Module execution.

Safety model:
  * dry-run unless --execute is passed;
  * payload modules must have their payload present and checksum-matching
    before execution unless --allow-unverified is passed;
  * every invocation (including dry-runs) is written to work/runs/ as JSON;
  * the child process output goes to work/logs/ for later triage.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import itertools
import json
import os
import platform
import shutil
import struct
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

from docskrilla import manifest as mf
from docskrilla import platform_info as pi


# Payloads that arrive as archives/installers cannot be executed directly.
ARCHIVE_SUFFIXES = {".zip", ".7z", ".rar", ".gz", ".xz", ".tar", ".msi", ".iso"}

# PE/COFF machine type -> (architecture, readable label). A WinPE image can only
# start executables built for its own architecture: 32-bit WinPE was dropped from
# the ADK after Windows 10 2004, and amd64 WinPE ships no WoW64, so a 32-bit
# entrypoint on this media is present, verified and still dead on arrival.
PE_MACHINES = {
    0x14C: ("i386", "32-bit i386"),
    0x1C0: ("arm", "32-bit arm"),
    0x1C4: ("arm", "32-bit arm"),
    0x200: ("ia64", "64-bit ia64"),
    0x8664: ("amd64", "64-bit amd64"),
    0xAA64: ("arm64", "64-bit arm64"),
}


def pe_machine(path: Path) -> int | None:
    """PE/COFF machine type of an executable, or None when it is not a PE image.

    Reads the DOS header, the `e_lfanew` offset and the COFF header only, so a
    30 MB installer costs three small reads. Truncated, malformed and non-PE
    files return None: the caller must not refuse a file it cannot classify
    (entrypoints are not always binaries).
    """
    try:
        with open(path, "rb") as handle:
            dos = handle.read(0x40)
            if len(dos) < 0x40 or dos[:2] != b"MZ":
                return None
            offset = struct.unpack_from("<I", dos, 0x3C)[0]
            handle.seek(offset)
            coff = handle.read(6)
    except OSError:
        return None
    if len(coff) < 6 or coff[:4] != b"PE\0\0":
        return None
    return struct.unpack_from("<H", coff, 4)[0]


def host_arch() -> str:
    """Architecture of the running interpreter, in PE machine terms.

    Pointer size decides the bitness because a 32-bit Python on 64-bit Windows
    still reports `AMD64` from platform.machine(); the family comes from that
    name so an arm64 build is not mistaken for amd64.
    """
    if struct.calcsize("P") * 8 == 32:
        return "i386"
    machine = platform.machine().lower()
    if machine.startswith(("arm", "aarch")):
        return "arm64"
    return "amd64"


def _wrong_architecture(module: mf.Module, binary: Path) -> dict | None:
    """Report a payload binary built for another architecture, if it is one."""
    machine = pe_machine(binary)
    known = PE_MACHINES.get(machine or 0)
    if known is None:
        return None
    host = host_arch()
    if known[0] == host:
        return None
    return {
        "module": module.id,
        "kind": module.kind,
        "state": "incompatible",
        "detail": (
            f"{binary.name} is {known[1]} but this host is {host}; "
            "a Windows PE image can only start executables built for its own architecture"
        ),
        "pe_machine": hex(machine),
        "host_arch": host,
    }


def entrypoint_arch_problem(binary: Path, target: str = "amd64") -> str | None:
    """Why a declared entrypoint cannot start on `target` media, or None.

    The staging step calls this on the file it just staged, so a 32-bit tool
    fails the build instead of shipping and only being caught by the runner at
    launch. It compares against the media architecture rather than the host: a
    build machine can be arm64 and still produce amd64 media.

    Files that are not PE images stay unclassified, because an entrypoint may be
    a script and refusing what cannot be read would block those too.
    """
    machine = pe_machine(binary)
    known = PE_MACHINES.get(machine or 0)
    if known is None or known[0] == target:
        return None
    return f"{binary.name} is {known[1]} but the media is {target}"


def sha256_file(path: Path, chunk: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def payload_path(module: mf.Module, root: Path | None = None) -> Path | None:
    """Locate the module payload: a file, or a directory with one entry point."""
    directory = mf.payload_dir(module.id, root)
    if not directory.is_dir():
        return None
    entries = [p for p in directory.iterdir()]
    files = [p for p in entries if p.is_file()]
    if not files:
        return None
    # Prefer a file named after the module, then the largest file.
    preferred = [p for p in files if p.stem == module.id or p.stem.replace("-", "") == module.id.replace("-", "")]
    if preferred:
        return preferred[0]
    return max(files, key=lambda p: p.stat().st_size)


def entrypoint_path(module: mf.Module, root: Path | None = None) -> Path | None:
    """The declared runnable file, once an archive has been extracted.

    On the media the payload directories hold extracted trees rather than the
    archive they were built from, so the archive checksum no longer describes
    what is on disk; the pinned hash was verified when the tree was staged.
    """
    if not module.entrypoint:
        return None
    candidate = mf.payload_dir(module.id, root) / module.entrypoint
    return candidate if candidate.is_file() else None


def verify_payload(module: mf.Module, root: Path | None = None) -> dict:
    """Check payload presence and checksum. Never downloads anything."""
    if module.kind == "builtin":
        tool = None
        argv = (module.run.get(pi.os_family()) or module.run.get("default") or [None])[0]
        if argv:
            tool = shutil.which(argv)
        return {
            "module": module.id,
            "kind": module.kind,
            "state": "ready" if tool else "missing",
            "detail": tool or f"{argv} not on PATH",
        }
    # An extracted tree may contain only directories at the top level (testdisk
    # and ventoy both unpack into a versioned folder), so the entrypoint has to
    # be resolved before payload_path's "a file must exist here" rule applies.
    entry = entrypoint_path(module, root)
    if entry is not None:
        wrong = _wrong_architecture(module, entry)
        if wrong is not None:
            return wrong
        return {
            "module": module.id,
            "kind": module.kind,
            "state": "ready",
            "detail": f"{entry} (extracted from the pinned archive)",
        }
    path = payload_path(module, root)
    if path is None:
        return {
            "module": module.id,
            "kind": module.kind,
            "state": "missing",
            "detail": f"no payload in {mf.payload_dir(module.id, root)}",
        }
    actual = sha256_file(path)
    if not module.sha256:
        return {
            "module": module.id,
            "kind": module.kind,
            "state": "unverified",
            "detail": "payload present but manifest has no sha256 pin",
            "actual_sha256": actual,
        }
    if actual != module.sha256:
        return {
            "module": module.id,
            "kind": module.kind,
            "state": "mismatch",
            "detail": "checksum does not match the manifest",
            "expected_sha256": module.sha256,
            "actual_sha256": actual,
        }
    if path.suffix.lower() in ARCHIVE_SUFFIXES:
        return {
            "module": module.id,
            "kind": module.kind,
            "state": "archived",
            "detail": f"{path.name} verified, but it is an archive and must be extracted to run",
        }
    # No architecture gate here: without an entrypoint this is a fetched
    # installer (nmap's is i386) that a 64-bit desktop runs through WoW64. Only
    # a declared entrypoint is a promise about what the media will start.
    return {"module": module.id, "kind": module.kind, "state": "ready", "detail": str(path)}


@dataclass
class RunRecord:
    module: str
    argv: list[str]
    executed: bool
    exit_code: int | None
    started_at: str
    finished_at: str
    duration_ms: int
    note: str = ""
    log: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


_counter = itertools.count(1)


def _stamp() -> str:
    """Unique per invocation, without relying on clock resolution.

    Windows' system clock granularity is coarse enough that several runs in the
    same millisecond can share a %f timestamp, which silently overwrote records.
    A pid + in-process counter makes collisions impossible.
    """
    return f"{dt.datetime.now():%Y%m%d-%H%M%S-%f}-{os.getpid()}-{next(_counter)}"


def _record_path(root: Path | None = None) -> Path:
    base = (root or mf.repo_root()) / "work" / "runs"
    base.mkdir(parents=True, exist_ok=True)
    return base / f"{_stamp()}-run.json"


def _log_path(module_id: str, root: Path | None = None) -> Path:
    base = (root or mf.repo_root()) / "work" / "logs"
    base.mkdir(parents=True, exist_ok=True)
    return base / f"{_stamp()}-{module_id}.log"


def _spawn_detached(argv: list[str]) -> subprocess.Popen:
    """Start an interactive tool in a window of its own and return at once.

    `subprocess.run` would hold the caller until the tool exits and swallow its
    output into a log file. That is wrong for a full-screen tool like TestDisk:
    the launcher would freeze for the whole session and the operator would see
    nothing. On Windows a new console is enough; elsewhere a terminal emulator
    has to be found, and a GUI tool with no terminal is still started normally.
    """
    if pi.os_family() == "windows":
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        return subprocess.Popen(argv, creationflags=flags)
    for name in ("x-terminal-emulator", "gnome-terminal", "konsole", "xfce4-terminal", "xterm"):
        terminal = shutil.which(name)
        if terminal:
            prefix = [terminal, "--"] if name == "gnome-terminal" else [terminal, "-e"]
            return subprocess.Popen([*prefix, *argv])
    return subprocess.Popen(argv)


def run_module(
    module: mf.Module,
    params: dict[str, str] | None = None,
    execute: bool = False,
    detach: bool = False,
    allow_unverified: bool = False,
    timeout: int = 1800,
    root: Path | None = None,
) -> RunRecord:
    platform_key = pi.os_family()
    argv, missing = module.argv_for(platform_key, params)
    started = dt.datetime.now()
    started_at = started.astimezone().isoformat(timespec="seconds")

    def finish(exit_code: int | None, note: str, log: Path | None = None) -> RunRecord:
        done = dt.datetime.now()
        record = RunRecord(
            module=module.id,
            argv=argv or [],
            executed=execute,
            exit_code=exit_code,
            started_at=started_at,
            finished_at=done.astimezone().isoformat(timespec="seconds"),
            duration_ms=int((done - started).total_seconds() * 1000),
            note=note,
            log=str(log) if log else "",
        )
        target = _record_path(root)
        target.write_text(json.dumps(record.to_dict(), indent=2), encoding="utf-8")
        return record

    if not module.supported_on(platform_key):
        return finish(None, f"module does not support platform '{platform_key}'")
    if argv is None:
        return finish(None, "no command mapping for this platform (boot this as a live image instead)")
    if missing:
        return finish(None, f"missing required parameter(s): {', '.join(missing)}")

    if module.kind == "payload":
        state = verify_payload(module, root)
        if state["state"] == "missing":
            return finish(None, f"payload missing: {state['detail']}")
        if state["state"] == "mismatch" and not allow_unverified:
            return finish(None, "payload checksum mismatch - refusing to run")
        if state["state"] == "unverified" and not allow_unverified:
            return finish(None, "payload has no pinned sha256 - rerun with --allow-unverified to execute")
        if state["state"] == "incompatible":
            return finish(None, f"payload incompatible: {state['detail']}")
        path = payload_path(module, root)
        entry = entrypoint_path(module, root)
        if entry is not None:
            argv = [str(entry), *argv[1:]]
        elif path is not None:
            if path.suffix.lower() in ARCHIVE_SUFFIXES:
                return finish(
                    None,
                    f"payload is an archive ({path.suffix}); extract it or declare an entrypoint before running",
                )
            argv = [str(path), *argv[1:]]

    if not execute:
        return finish(None, "dry-run: not executed (pass --execute to run)")

    if detach:
        # The tool keeps its own console, so its output cannot be captured here.
        # The log records what was started and the record is written immediately.
        log = _log_path(module.id, root)
        log.write_text(
            f"# {module.name} ({module.id})\n# {' '.join(argv)}\n"
            "# started detached: the tool owns its own window\n",
            encoding="utf-8",
        )
        try:
            proc = _spawn_detached(argv)
        except OSError as exc:
            return finish(None, f"could not start: {exc}", log)
        return finish(None, f"started in its own window (pid {proc.pid})", log)

    log = _log_path(module.id, root)
    try:
        with open(log, "w", encoding="utf-8", errors="replace") as handle:
            handle.write(f"# {module.name} ({module.id})\n# {' '.join(argv)}\n\n")
            handle.flush()
            proc = subprocess.run(argv, stdout=handle, stderr=subprocess.STDOUT, timeout=timeout)
    except FileNotFoundError:
        return finish(127, "executable not found", log)
    except subprocess.TimeoutExpired:
        return finish(None, f"timed out after {timeout}s", log)
    except OSError as exc:
        return finish(None, f"could not start: {exc}", log)
    return finish(proc.returncode, "completed", log)
