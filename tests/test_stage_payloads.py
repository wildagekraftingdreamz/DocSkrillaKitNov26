"""The staging step must verify payloads whose URL says nothing about the file.

SourceForge serves files from links ending in /download, so a check keyed on the
URL's suffix silently skipped those payloads (smartmontools, ventoy). These
tests pin the behaviour: a matching file passes, a tampered one fails the build.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("stage_payloads", REPO / "scripts" / "stage-payloads.py")
stager = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(stager)

PAYLOAD = b"MZ fake installer bytes"


def _manifest(payload_sha: str, download: str) -> dict:
    return {
        "schema": 1,
        "toolkit": {"name": "test"},
        "modules": [
            {
                "id": "demo-tool",
                "name": "Demo",
                "category": "diagnostics",
                "description": "demo",
                "kind": "payload",
                "platforms": ["windows"],
                "distribution": "bundle",
                "run": {"default": ["demo"]},
                "download": download,
                "sha256": payload_sha,
            }
        ],
    }


class StageChecksumTest(unittest.TestCase):
    def _tree(self, tmp: Path, content: bytes, download: str) -> tuple[Path, Path]:
        root = tmp / "repo"
        payload_dir = root / "payloads" / "demo-tool"
        payload_dir.mkdir(parents=True)
        (payload_dir / "demo-tool-setup.exe").write_bytes(content)
        (payload_dir / ".provenance.json").write_text("{}", encoding="utf-8")
        manifest = tmp / "tools.json"
        manifest.write_text(json.dumps(_manifest(hashlib.sha256(PAYLOAD).hexdigest(), download)), encoding="utf-8")
        return root, manifest

    def test_extensionless_url_still_verifies(self) -> None:
        # SourceForge shape: the URL ends in /download, so its suffix is empty.
        with tempfile.TemporaryDirectory() as tmp:
            root, manifest = self._tree(Path(tmp), PAYLOAD, "https://example.invalid/files/demo/1.0/demo.exe/download")
            code = stager.main(["--dest", str(Path(tmp) / "out"), "--root", str(root), "--manifest", str(manifest)])
            self.assertEqual(code, 0)
            self.assertTrue((Path(tmp) / "out" / "demo-tool" / "demo-tool-setup.exe").is_file())

    def test_tampered_payload_fails_even_with_extensionless_url(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, manifest = self._tree(Path(tmp), PAYLOAD + b"tampered", "https://example.invalid/files/demo/1.0/demo.exe/download")
            code = stager.main(["--dest", str(Path(tmp) / "out"), "--root", str(root), "--manifest", str(manifest)])
            self.assertEqual(code, 1)

    def test_tampered_payload_fails_with_plain_url(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, manifest = self._tree(Path(tmp), PAYLOAD + b"x", "https://example.invalid/demo-tool.zip")
            self.assertEqual(
                stager.main(["--dest", str(Path(tmp) / "out"), "--root", str(root), "--manifest", str(manifest)]),
                1,
            )


if __name__ == "__main__":
    unittest.main()
