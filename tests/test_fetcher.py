"""Fetcher file naming: SourceForge URLs end in a verb, not a file name."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path


def _load_fetcher():
    path = Path(__file__).resolve().parents[1] / "scripts" / "fetch-modules.py"
    spec = importlib.util.spec_from_file_location("fetch_modules", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fetch = _load_fetcher()


class FilenameTest(unittest.TestCase):
    def test_plain_file_url_keeps_its_name(self) -> None:
        url = "https://www.cgsecurity.org/testdisk-7.2.win.zip"
        self.assertEqual(fetch.filename_for(url), "testdisk-7.2.win.zip")

    def test_sourceforge_download_suffix_is_not_a_file_name(self) -> None:
        url = (
            "https://sourceforge.net/projects/ventoy/files/v1.1.18/"
            "ventoy-1.1.18-windows.zip/download"
        )
        self.assertEqual(fetch.filename_for(url), "")

    def test_generic_verb_only_url_has_no_name(self) -> None:
        self.assertEqual(fetch.filename_for("https://example.com/latest"), "")

    def test_content_disposition_name_is_used(self) -> None:
        class Response:
            headers = {"Content-Disposition": 'attachment; filename="smartmontools-7.5.win32-setup.exe"'}

        self.assertEqual(
            fetch.disposition_name(Response()), "smartmontools-7.5.win32-setup.exe"
        )


if __name__ == "__main__":
    unittest.main()
