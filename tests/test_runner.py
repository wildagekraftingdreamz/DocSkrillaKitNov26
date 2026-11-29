"""Runner safety behaviour: dry-run default, checksum gating, run records."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from docskrilla import manifest as mf
from docskrilla import platform_info
from docskrilla import runner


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
            self.assertTrue(list((Path(tmp) / "work" / "runs").glob("*.json")))

    def test_unsupported_platform_is_refused(self) -> None:
        module = self.manifest.get("chkdsk")
        with tempfile.TemporaryDirectory() as tmp:
            record = runner.run_module(module, params={"drive": "D:"}, root=Path(tmp))
            if platform_info.os_family() != "windows":
                self.assertIn("does not support platform", record.note)
            else:
                self.assertIn("dry-run", record.note)
                self.assertEqual(record.argv, ["chkdsk", "D:", "/scan"])

    def test_missing_parameter_blocks_the_run(self) -> None:
        module = self.manifest.get("chkdsk")
        with tempfile.TemporaryDirectory() as tmp:
            record = runner.run_module(module, params={}, execute=True, root=Path(tmp))
            self.assertEqual(record.exit_code, None)
            self.assertIn("missing required parameter", record.note)

    def test_missing_payload_blocks_execution(self) -> None:
        module = self.manifest.get("testdisk")
        with tempfile.TemporaryDirectory() as tmp:
            record = runner.run_module(module, execute=True, root=Path(tmp))
            self.assertIn("payload missing", record.note)

    def test_unpinned_payload_needs_explicit_opt_in(self) -> None:
        module = mf.Module.from_dict(
            {
                "id": "demo",
                "name": "Demo",
                "category": "utilities",
                "description": "d",
                "kind": "payload",
                "platforms": ["windows", "linux", "darwin"],
                "run": {"default": ["demo"]},
                "url": "https://example.invalid/demo",
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = mf.payload_dir(module.id, root)
            target.mkdir(parents=True)
            (target / "demo.bin").write_bytes(b"payload")
            record = runner.run_module(module, execute=True, root=root)
            self.assertIn("no pinned sha256", record.note)

            state = runner.verify_payload(module, root)
            self.assertEqual(state["state"], "unverified")
            self.assertEqual(len(state["actual_sha256"]), 64)

    def test_checksum_mismatch_is_refused(self) -> None:
        module = mf.Module.from_dict(
            {
                "id": "demo2",
                "name": "Demo 2",
                "category": "utilities",
                "description": "d",
                "kind": "payload",
                "platforms": ["windows", "linux", "darwin"],
                "run": {"default": ["demo2"]},
                "url": "https://example.invalid/demo2",
                "sha256": "0" * 64,
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = mf.payload_dir(module.id, root)
            target.mkdir(parents=True)
            (target / "demo2.bin").write_bytes(b"payload")
            self.assertEqual(runner.verify_payload(module, root)["state"], "mismatch")
            record = runner.run_module(module, execute=True, root=root)
            self.assertIn("checksum mismatch", record.note)


if __name__ == "__main__":
    unittest.main()
