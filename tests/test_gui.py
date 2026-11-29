"""Launcher startup behaviour that must not need a display.

The original bug: the advanced tab logged during construction, before the Text
widget existed, so Launcher() raised AttributeError on every start.
"""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stderr
from unittest import mock

from docskrilla import gui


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
