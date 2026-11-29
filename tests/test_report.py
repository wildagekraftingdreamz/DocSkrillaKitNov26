"""Report generation and HTML escaping."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from docskrilla import diagnostics as diag
from docskrilla import report as rp


def sample_results() -> list[diag.CheckResult]:
    return [
        diag.CheckResult("os", "Operating system", diag.OK, "Windows 11", {"elevated": True}),
        diag.CheckResult("disk", "Disk health", diag.FAIL, "<script>alert(1)</script>", {"dev": "/dev/sda"}),
    ]


class ReportTest(unittest.TestCase):
    def test_report_shape(self) -> None:
        report = rp.build_report(sample_results())
        self.assertEqual(report["schema"], rp.SCHEMA_VERSION)
        self.assertEqual(report["toolkit"]["name"], "DocSkrillaKit")
        self.assertEqual(report["summary"]["counts"][diag.FAIL], 1)
        self.assertEqual(len(report["checks"]), 2)
        self.assertIn("host", report)

    def test_html_is_self_contained_and_escaped(self) -> None:
        html_text = rp.render_html(rp.build_report(sample_results()))
        self.assertTrue(html_text.startswith("<!DOCTYPE html>"))
        self.assertNotIn("<script>alert(1)</script>", html_text)
        self.assertIn("&lt;script&gt;", html_text)
        self.assertIn("FAIL", html_text)
        self.assertNotIn("http://", html_text)  # no external assets
        self.assertNotIn("<link", html_text)

    def test_bundle_writes_json_and_html(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            json_path, html_path = rp.write_report_bundle(sample_results(), Path(tmp), stem="unit")
            self.assertEqual(json_path.name, "unit.json")
            self.assertTrue(html_path.exists())
            data = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(data["summary"]["total"], 2)


if __name__ == "__main__":
    unittest.main()
