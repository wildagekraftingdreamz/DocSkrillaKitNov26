"""Launcher startup behaviour that must not need a display.

The original bug: the advanced tab logged during construction, before the Text
widget existed, so Launcher() raised AttributeError on every start.
"""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from docskrilla import gui
from docskrilla import manifest as mf
from docskrilla import platform_info as pi


class FakeWidget:
    """Records what a Text widget would have received."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.state = "normal"

    def configure(self, **kwargs) -> None:
        if "state" in kwargs:
            self.state = kwargs["state"]

    def insert(self, _index, text) -> None:
        assert self.state != "disabled", "insert into a disabled widget"
        self.lines.append(text)

    def see(self, _index) -> None:
        return None


def _module(**overrides) -> mf.Module:
    """A synthetic, low-risk module with no parameters."""
    data = {
        "id": "probe-demo",
        "name": "Probe demo",
        "category": "utilities",
        "description": "synthetic module for launcher tests",
        "kind": "builtin",
        "platforms": [pi.os_family()],
        "risk": "low",
        "run": {"default": ["probe", "--version"]},
    }
    data.update(overrides)
    return mf.Module.from_dict(data)


class LogSinkTest(unittest.TestCase):
    def test_lines_logged_before_attach_are_buffered_not_lost(self) -> None:
        sink = gui.LogSink()
        sink.add("first")
        sink.add("second")

        widget = FakeWidget()
        sink.attach(widget)

        self.assertEqual(widget.lines, ["first\n", "second\n"])
        self.assertEqual(widget.state, "disabled")

    def test_lines_after_attach_go_straight_through(self) -> None:
        sink = gui.LogSink()
        widget = FakeWidget()
        sink.attach(widget)
        sink.add("live")
        self.assertEqual(widget.lines, ["live\n"])

    def test_attach_flushes_once(self) -> None:
        sink = gui.LogSink()
        sink.add("buffered")
        widget = FakeWidget()
        sink.attach(widget)
        sink.attach(widget)
        self.assertEqual(widget.lines, ["buffered\n"])


class LaunchTest(unittest.TestCase):
    """The Run button has to run, behind a prompt when the tool is risky."""

    def _record(self) -> mock.Mock:
        return mock.Mock(
            executed=True, argv=["probe", "--version"],
            note="started in its own window (pid 1)",
        )

    def test_low_risk_launches_without_a_prompt(self) -> None:
        module = _module(risk="low")
        confirm = mock.Mock(return_value=True)
        with mock.patch.object(gui.runner, "run_module", return_value=self._record()) as run:
            record = gui.launch_module(module, confirm=confirm)
        confirm.assert_not_called()
        self.assertIsNotNone(record)
        self.assertTrue(run.call_args.kwargs["execute"])
        self.assertTrue(run.call_args.kwargs["detach"])

    def test_high_risk_is_confirmed_and_a_refusal_runs_nothing(self) -> None:
        module = _module(risk="high")
        with mock.patch.object(gui.runner, "run_module") as run:
            record = gui.launch_module(module, confirm=lambda *_args: False)
        self.assertIsNone(record)
        run.assert_not_called()

    def test_confirmation_sees_the_module_and_its_command(self) -> None:
        module = _module(risk="medium")
        seen: dict[str, object] = {}

        def confirm(mod, argv):
            seen["module"], seen["argv"] = mod, argv
            return True

        with mock.patch.object(gui.runner, "run_module", return_value=self._record()):
            gui.launch_module(module, confirm=confirm)
        self.assertEqual(seen["module"].id, "probe-demo")  # type: ignore[union-attr]
        self.assertEqual(seen["argv"], ["probe", "--version"])

    def test_dry_run_skips_the_prompt_and_does_not_execute(self) -> None:
        module = _module(risk="high")
        confirm = mock.Mock(return_value=True)
        with mock.patch.object(gui.runner, "run_module", return_value=self._record()) as run:
            gui.launch_module(module, confirm=confirm, dry_run=True)
        confirm.assert_not_called()
        self.assertFalse(run.call_args.kwargs["execute"])
        self.assertFalse(run.call_args.kwargs["detach"])

    def test_parameters_are_passed_through(self) -> None:
        module = _module(params=["drive"], run={"default": ["chkdsk", "{drive}"]}, risk="medium")
        with mock.patch.object(gui.runner, "run_module", return_value=self._record()) as run:
            gui.launch_module(module, {"drive": "D:"}, confirm=lambda *_args: True)
        self.assertEqual(run.call_args.kwargs["params"], {"drive": "D:"})


class ReportLocationTest(unittest.TestCase):
    """A read-only DVD drive must never be the default save target."""

    def test_cd_rom_is_ignored(self) -> None:
        # D: is the DVD the media booted from; Z: is the stick.
        self.assertEqual(gui.pick_report_root([(3, 5), (25, gui.DRIVE_FIXED)]), "Z:\\")

    def test_removable_wins_over_fixed(self) -> None:
        drives = [(3, gui.DRIVE_FIXED), (24, gui.DRIVE_REMOVABLE)]
        self.assertEqual(gui.pick_report_root(drives), "Y:\\")

    def test_highest_letter_wins_within_a_kind(self) -> None:
        drives = [(4, gui.DRIVE_FIXED), (23, gui.DRIVE_FIXED)]
        self.assertEqual(gui.pick_report_root(drives), "X:\\")

    def test_only_cd_rom_means_no_default(self) -> None:
        self.assertIsNone(gui.pick_report_root([(3, 5)]))

    def test_c_drive_is_a_valid_target(self) -> None:
        # WinPE can hand the operator's stick C:, so nothing may exclude it.
        self.assertEqual(gui.pick_report_root([(2, gui.DRIVE_FIXED)]), "C:\\")

    @unittest.skipUnless(pi.os_family() == "windows", "the scan uses the Windows drive API")
    def test_the_scan_offers_c_drive(self) -> None:
        class FakeKernel32:
            @staticmethod
            def GetLogicalDrives() -> int:
                return (1 << 2) | (1 << 23)  # C: and the X: ramdisk

            @staticmethod
            def GetDriveTypeW(root: str) -> int:
                return gui.DRIVE_FIXED

        fake = SimpleNamespace(kernel32=FakeKernel32)
        with mock.patch("ctypes.windll", fake):
            self.assertEqual(gui.suggested_report_dir(), "C:\\")


class OpenPathTest(unittest.TestCase):
    """WinPE has no .html handler; that must not raise inside a Tk callback."""

    def test_missing_handler_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "report.html"
            report.write_text("<html></html>", encoding="utf-8")
            with mock.patch.object(gui.os, "startfile", side_effect=OSError(1155, "no handler"),
                                   create=True):
                gui._open_path(report)  # must not raise


class SaveReportTest(unittest.TestCase):
    """A report that only exists in the PE ramdisk is lost at reboot."""

    def _bundle(self, root: Path) -> tuple[Path, Path]:
        reports = root / "work" / "reports"
        reports.mkdir(parents=True)
        json_path = reports / "diag-20260101-000000.json"
        json_path.write_text("{}", encoding="utf-8")
        html_path = reports / "diag-20260101-000000.html"
        html_path.write_text("<html>report</html>", encoding="utf-8")
        return json_path, html_path

    def test_save_bundle_copies_both_files_onto_the_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = self._bundle(root)
            target = root / "usb-volume"
            written = gui.save_bundle(bundle, target)
            self.assertEqual([p.name for p in written], [bundle[0].name, bundle[1].name])
            self.assertEqual((target / bundle[1].name).read_text(encoding="utf-8"), "<html>report</html>")

    def test_latest_bundle_finds_a_pair_even_after_a_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = self._bundle(root)
            self.assertEqual(gui.latest_bundle(root), bundle)

    def test_latest_bundle_is_none_without_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(gui.latest_bundle(Path(tmp)))

    def test_latest_bundle_ignores_a_json_without_html(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reports = root / "work" / "reports"
            reports.mkdir(parents=True)
            (reports / "diag-20260101-000000.json").write_text("{}", encoding="utf-8")
            self.assertIsNone(gui.latest_bundle(root))


class StartupTest(unittest.TestCase):
    def test_no_display_exits_cleanly_with_a_message(self) -> None:
        stderr = io.StringIO()
        with mock.patch.object(gui, "display_available", return_value=False), \
                redirect_stderr(stderr):
            code = gui.main([])
        self.assertEqual(code, 2)
        self.assertIn("no graphical display", stderr.getvalue())
        self.assertIn("docskrilla diag", stderr.getvalue())

    def test_headless_env_override_disables_the_gui(self) -> None:
        with mock.patch.dict("os.environ", {"DOCSKRILLA_HEADLESS": "1"}):
            self.assertFalse(gui.display_available())

    def test_tcl_error_is_reported_not_raised(self) -> None:
        import tkinter

        stderr = io.StringIO()
        with mock.patch.object(gui, "display_available", return_value=True), \
                mock.patch.object(gui, "Launcher", side_effect=tkinter.TclError("no display name")), \
                redirect_stderr(stderr):
            code = gui.main([])
        self.assertEqual(code, 2)
        self.assertIn("could not open a window", stderr.getvalue())
        self.assertIn("no display name", stderr.getvalue())

    def test_unexpected_constructor_error_is_reported_not_raised(self) -> None:
        stderr = io.StringIO()
        with mock.patch.object(gui, "display_available", return_value=True), \
                mock.patch.object(gui, "Launcher", side_effect=RuntimeError("boom")), \
                redirect_stderr(stderr):
            code = gui.main([])
        self.assertEqual(code, 2)
        self.assertIn("boom", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
