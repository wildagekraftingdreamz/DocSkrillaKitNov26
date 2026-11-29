"""Runner safety behaviour: dry-run default, checksum gating, run records."""

from __future__ import annotations

import hashlib
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from docskrilla import manifest as mf
from docskrilla import platform_info
from docskrilla import runner


def _pe(machine: int) -> bytes:
    """Smallest readable PE image: DOS header, e_lfanew, PE signature, COFF header."""
    dos = bytearray(0x40)
    dos[0:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, 0x40)
    coff = b"PE\0\0" + struct.pack("<HH", machine, 1) + bytes(12)
    return bytes(dos) + coff


NATIVE_MACHINE = {"i386": 0x14C, "amd64": 0x8664, "arm64": 0xAA64}


def _module(**overrides) -> mf.Module:
    """A synthetic module that supports the *current* platform.

    The earlier version of this suite drove real catalogue entries (chkdsk,
    testdisk) whose platform lists are Windows/Linux-only, so the tests failed
    on any other OS before reaching the behaviour they were checking.
    """
    data = {
        "id": "probe-demo",
        "name": "Probe demo",
        "category": "utilities",
        "description": "synthetic module for runner tests",
        "kind": "builtin",
        "platforms": [platform_info.os_family()],
        "params": ["target"],
        "run": {"default": ["probe", "{target}"]},
    }
    data.update(overrides)
    return mf.Module.from_dict(data)


class RunnerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest = mf.load_manifest()

    def test_dry_run_does_not_execute(self) -> None:
        module = self.manifest.get("python")
        with tempfile.TemporaryDirectory() as tmp:
            record = runner.run_module(module, root=Path(tmp))
            self.assertFalse(record.executed)
            self.assertIsNone(record.exit_code)
            self.assertIn("dry-run", record.note)
            self.assertEqual(record.argv, ["python", "--version"])
            self.assertTrue(list((Path(tmp) / "work" / "runs").glob("*.json")))

    def test_unsupported_platform_is_refused(self) -> None:
        module = _module(platforms=["plan9"])
        with tempfile.TemporaryDirectory() as tmp:
            record = runner.run_module(module, params={"target": "x"}, root=Path(tmp))
            self.assertIn("does not support platform", record.note)
            self.assertFalse(record.executed)

    def test_missing_parameter_blocks_the_run(self) -> None:
        module = _module()
        with tempfile.TemporaryDirectory() as tmp:
            record = runner.run_module(module, params={}, execute=True, root=Path(tmp))
            self.assertIsNone(record.exit_code)
            self.assertIn("missing required parameter", record.note)

    def test_missing_payload_blocks_execution(self) -> None:
        module = _module(kind="payload", params=[], run={"default": ["probe"]},
                         url="https://example.invalid/probe")
        with tempfile.TemporaryDirectory() as tmp:
            record = runner.run_module(module, execute=True, root=Path(tmp))
            self.assertIn("payload missing", record.note)

    def test_unpinned_payload_needs_explicit_opt_in(self) -> None:
        module = _module(kind="payload", params=[], run={"default": ["probe"]},
                         url="https://example.invalid/probe")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = mf.payload_dir(module.id, root)
            target.mkdir(parents=True)
            (target / "probe.bin").write_bytes(b"payload")
            record = runner.run_module(module, execute=True, root=root)
            self.assertIn("no pinned sha256", record.note)

            state = runner.verify_payload(module, root)
            self.assertEqual(state["state"], "unverified")
            self.assertEqual(len(state["actual_sha256"]), 64)

    def test_checksum_mismatch_is_refused(self) -> None:
        module = _module(kind="payload", params=[], run={"default": ["probe"]},
                         url="https://example.invalid/probe", sha256="0" * 64)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = mf.payload_dir(module.id, root)
            target.mkdir(parents=True)
            (target / "probe.bin").write_bytes(b"payload")
            self.assertEqual(runner.verify_payload(module, root)["state"], "mismatch")
            record = runner.run_module(module, execute=True, root=root)
            self.assertIn("checksum mismatch", record.note)

    def test_archive_payload_is_refused_not_executed(self) -> None:
        archive = b"PK\x03\x04"
        module = _module(kind="payload", params=[], run={"default": ["probe"]},
                         url="https://example.invalid/probe",
                         sha256=hashlib.sha256(archive).hexdigest())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = mf.payload_dir(module.id, root)
            target.mkdir(parents=True)
            (target / "probe.zip").write_bytes(archive)
            self.assertEqual(runner.verify_payload(module, root)["state"], "archived")
            record = runner.run_module(module, execute=True, allow_unverified=True, root=root)
            self.assertIn("payload is an archive", record.note)
            self.assertIsNone(record.exit_code)

    def test_extracted_entrypoint_is_ready_and_runs(self) -> None:
        """On the media the archive is gone and only its extracted tree remains."""
        archive = b"PK\x03\x04"
        module = _module(kind="payload", params=[], run={"default": ["probe"]},
                         url="https://example.invalid/probe", entrypoint="probe-1.0/probe.exe",
                         sha256=hashlib.sha256(archive).hexdigest())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = mf.payload_dir(module.id, root)
            (target / "probe-1.0").mkdir(parents=True)
            (target / "probe-1.0" / "probe.exe").write_bytes(b"MZ")
            self.assertEqual(runner.verify_payload(module, root)["state"], "ready")
            record = runner.run_module(module, execute=False, root=root)
            self.assertEqual(record.argv, [str(target / "probe-1.0" / "probe.exe")])
            self.assertIn("dry-run", record.note)

    def test_entrypoint_wins_over_a_leftover_archive(self) -> None:
        archive = b"PK\x03\x04"
        module = _module(kind="payload", params=[], run={"default": ["probe"]},
                         url="https://example.invalid/probe", entrypoint="probe.exe",
                         sha256=hashlib.sha256(archive).hexdigest())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = mf.payload_dir(module.id, root)
            target.mkdir(parents=True)
            (target / "probe.exe").write_bytes(b"MZ")
            (target / "probe.zip").write_bytes(archive)
            state = runner.verify_payload(module, root)
            self.assertEqual(state["state"], "ready")
            self.assertIn("extracted", state["detail"])

    def test_pe_machine_reads_the_coff_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "probe.exe"
            binary.write_bytes(_pe(0x14C))
            self.assertEqual(runner.pe_machine(binary), 0x14C)
            binary.write_bytes(_pe(0x8664))
            self.assertEqual(runner.pe_machine(binary), 0x8664)
            # Anything unreadable stays unclassified instead of being refused.
            binary.write_bytes(b"MZ")
            self.assertIsNone(runner.pe_machine(binary))
            binary.write_bytes(b"#!/bin/sh\n")
            self.assertIsNone(runner.pe_machine(binary))

    def test_native_entrypoint_is_ready(self) -> None:
        native = NATIVE_MACHINE[runner.host_arch()]
        module = _module(kind="payload", params=[], run={"default": ["probe"]},
                         url="https://example.invalid/probe", entrypoint="probe.exe")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = mf.payload_dir(module.id, root)
            target.mkdir(parents=True)
            (target / "probe.exe").write_bytes(_pe(native))
            self.assertEqual(runner.verify_payload(module, root)["state"], "ready")

    def test_foreign_architecture_entrypoint_is_incompatible(self) -> None:
        """A 32-bit entrypoint on amd64 WinPE is dead on arrival, not ready."""
        host = runner.host_arch()
        foreign = 0x8664 if host == "i386" else 0x14C
        module = _module(kind="payload", params=[], run={"default": ["probe"]},
                         url="https://example.invalid/probe", entrypoint="probe.exe")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = mf.payload_dir(module.id, root)
            target.mkdir(parents=True)
            (target / "probe.exe").write_bytes(_pe(foreign))
            state = runner.verify_payload(module, root)
            self.assertEqual(state["state"], "incompatible", state)
            self.assertIn("probe.exe is", state["detail"])
            self.assertEqual(state["host_arch"], host)
            record = runner.run_module(module, execute=True, root=root)
            self.assertIn("incompatible", record.note)
            self.assertIsNone(record.exit_code)

    def test_entrypoint_arch_gate_compares_to_the_media(self) -> None:
        """The stager uses this, so the media arch is what matters, not the host."""
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "probe.exe"
            binary.write_bytes(_pe(0x14C))
            problem = runner.entrypoint_arch_problem(binary, "amd64")
            self.assertIn("32-bit i386", problem or "")
            self.assertIn("media is amd64", problem or "")
            self.assertIsNone(runner.entrypoint_arch_problem(binary, "i386"))
            binary.write_bytes(_pe(0x8664))
            self.assertIsNone(runner.entrypoint_arch_problem(binary, "amd64"))
            self.assertIn("64-bit amd64", runner.entrypoint_arch_problem(binary, "arm64") or "")
            # An entrypoint that is not a PE image cannot be classified, so it passes.
            binary.write_bytes(b"MZ")
            self.assertIsNone(runner.entrypoint_arch_problem(binary, "amd64"))

    def test_detached_launch_returns_before_the_tool_exits(self) -> None:
        """The launcher cannot block on TestDisk for the whole session."""
        module = _module(params=[], run={"default": ["probe"]})
        fake = mock.Mock(pid=4242)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(runner, "_spawn_detached", return_value=fake) as spawn:
                record = runner.run_module(module, execute=True, detach=True, root=Path(tmp))
            spawn.assert_called_once_with(["probe"])
            self.assertTrue(record.executed)
            self.assertIsNone(record.exit_code)
            self.assertIn("pid 4242", record.note)
            self.assertTrue(Path(record.log).is_file())
            self.assertIn("started detached", Path(record.log).read_text(encoding="utf-8"))

    def test_windows_detach_opens_a_new_console(self) -> None:
        new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        with mock.patch.object(runner.pi, "os_family", return_value="windows"), \
                mock.patch.object(runner.subprocess, "Popen") as popen:
            runner._spawn_detached(["probe.exe"])
        self.assertEqual(popen.call_args.kwargs.get("creationflags"), new_console)

    def test_detach_does_not_bypass_the_payload_gate(self) -> None:
        module = _module(kind="payload", params=[], run={"default": ["probe"]},
                         url="https://example.invalid/probe")
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(runner, "_spawn_detached") as spawn:
                record = runner.run_module(module, execute=True, detach=True, root=Path(tmp))
            spawn.assert_not_called()
            self.assertIn("payload missing", record.note)

    def test_run_records_do_not_collide(self) -> None:
        module = _module()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for _ in range(4):
                runner.run_module(module, params={"target": "x"}, root=root)
            self.assertEqual(len(list((root / "work" / "runs").glob("*.json"))), 4)


if __name__ == "__main__":
    unittest.main()
