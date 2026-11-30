"""Graphical launcher with a simple mode and an advanced mode.

Tkinter ships with CPython (and the Windows embeddable build includes the
_tkinter module when the tcl/tk folders are kept), so the launcher needs no
third-party packages on rescue media.

Initialisation order matters here: widgets are built in packing order, the log
panel is created last, but tab construction already wants to log. Log lines are
therefore buffered by LogSink until the Text widget exists. Worker threads never
touch Tk directly; they push results onto a queue that the main thread drains.
"""

from __future__ import annotations

import os
import queue
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

from docskrilla import __version__
from docskrilla import diagnostics as diag
from docskrilla import manifest as mf
from docskrilla import platform_info as pi
from docskrilla import report as rp
from docskrilla import runner

BG = "#0d1117"
PANEL = "#161b22"
FG = "#e6edf3"
MUTED = "#9aa7b4"
ACCENT = "#2f81f7"

GUIDES = {
    "Won't boot / BSOD": [
        "1. Boot DocSkrillaKit media and choose 'Diagnose this PC'.",
        "2. Run 'Disk health (SMART)' - a failing drive must be imaged before repair.",
        "3. From Windows PE run: bootrec /scanos, bootrec /rebuildbcd.",
        "4. Then: sfc /scannow /offbootdir=C:\\ /offwindir=C:\\Windows (module: sfc).",
        "5. If DISM reports corruption, apply DISM /Image:C:\\ /Cleanup-Image /RestoreHealth.",
    ],
    "Suspected malware": [
        "1. Do not boot the infected install; scan it from the rescue environment.",
        "2. Run 'ClamAV full scan' against the offline Windows volume (module: clamav).",
        "3. Check registry autoruns (module: autoruns) and disable unexpected entries.",
        "4. Run 'Windows Defender Offline' (module: defender-offline).",
        "5. Change credentials from a known-clean device before reconnecting to the network.",
    ],
    "Lost files": [
        "1. Stop writing to the affected disk - every write lowers recovery odds.",
        "2. Prefer imaging it first (module: ddrescue) and recover from the image.",
        "3. Run PhotoRec for signatures, TestDisk for partition repair (module: testdisk).",
        "4. Save recovered data to a different physical disk, never the source.",
    ],
    "Preparing the USB": [
        "1. Build the ISO: scripts/build-winpe.ps1 (needs the Windows ADK).",
        "2. Write it: scripts/make-usb.ps1 -Iso dist/DocSkrillaKit.iso -DiskNumber N.",
        "3. Fetch tool payloads: python scripts/fetch-modules.py --all.",
        "4. Verify every checksum: docskrilla verify.",
        "5. Test boot on a spare machine in both UEFI and legacy mode.",
    ],
}


class LogSink:
    """Buffers log lines until a Text widget is attached.

    This is the fix for the startup crash: the advanced tab logs while it is
    being built, which happens before the log panel exists.
    """

    def __init__(self) -> None:
        self._widget = None
        self._pending: list[str] = []

    def add(self, message: str) -> None:
        if self._widget is None:
            self._pending.append(message)
            return
        self._write(self._widget, message)

    def attach(self, widget) -> None:
        """Attach the widget and flush anything logged before it existed."""
        self._widget = widget
        pending, self._pending = self._pending, []
        for message in pending:
            self._write(widget, message)

    @staticmethod
    def _write(widget, message: str) -> None:
        widget.configure(state="normal")
        widget.insert("end", message + "\n")
        widget.see("end")
        widget.configure(state="disabled")


def display_available() -> bool:
    """Best-effort check for a usable graphical session before touching Tk."""
    if os.environ.get("DOCSKRILLA_HEADLESS") == "1":
        return False
    family = pi.os_family()
    if family == "windows":
        return True
    if family == "darwin":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _open_path(path: Path) -> None:
    """Open a file for the operator, best effort.

    WinPE has no handler registered for .html, and os.startfile raises
    WinError 1155 there instead of failing quietly; that used to surface as an
    exception inside the Tk callback right after a successful diagnostic run.
    Opening the report is a convenience, so a missing handler must not matter.
    """
    if not path.exists():
        return
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except OSError:
        return


def needs_confirmation(module: mf.Module) -> bool:
    """Anything that is not a low-risk tool gets a yes/no prompt before it runs."""
    return (module.risk or "").strip().lower() != "low"


def launch_module(
    module: mf.Module,
    params: dict[str, str] | None = None,
    confirm: Callable[[mf.Module, list[str]], bool] | None = None,
    dry_run: bool = False,
    root: Path | None = None,
) -> runner.RunRecord | None:
    """Run or preview a module for the launcher; None means the operator refused.

    `confirm` is injected so the yes/no decision stays out of Tk and can be
    tested without a display. Execution is detached: `runner.run_module` would
    otherwise block the Tk main loop for up to its timeout while an interactive
    tool's window never appeared.
    """
    argv, _missing = module.argv_for(pi.os_family(), params or {})
    if not dry_run and confirm is not None and needs_confirmation(module):
        if not confirm(module, argv or []):
            return None
    return runner.run_module(
        module, params=params, execute=not dry_run, detach=not dry_run, root=root
    )


# GetDriveTypeW values worth offering: a rescue report goes to a USB stick or
# an internal disk, never to the DVD drive the rescue media booted from.
DRIVE_REMOVABLE = 2
DRIVE_FIXED = 3


def pick_report_root(drives: list[tuple[int, int]]) -> str | None:
    """Highest-letter writable volume from (drive index, drive type) pairs.

    Removable volumes win over fixed ones: the stick the operator brought for
    the job is a better default than the failing machine's own disk. Letters
    count down from Z: so a freshly plugged stick is preferred over C:.
    """
    for wanted in (DRIVE_REMOVABLE, DRIVE_FIXED):
        for index, kind in sorted(drives, reverse=True):
            if kind == wanted:
                return f"{chr(65 + index)}:\\"
    return None


def suggested_report_dir() -> str:
    """A writable disk to start the save dialog in, never the PE ramdisk.

    Everything under X: on the rescue media lives in RAM, so offering X: would
    invite the operator to save a report that disappears at reboot. The DVD
    drive is excluded too: it is the media itself, read-only, and it is what an
    earlier "first existing letter" rule picked. If nothing qualifies the
    dialog still opens, just somewhere harmless.
    """
    if pi.os_family() == "windows":
        drives: list[tuple[int, int]] = []
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            mask = kernel32.GetLogicalDrives()
            # C: is a normal letter for the operator's USB stick inside WinPE,
            # where the PE ramdisk is X:; skipping C: made the scan miss it.
            for index in range(2, 26):  # C: .. Z:
                if not mask & (1 << index):
                    continue
                root = f"{chr(65 + index)}:\\"
                if root.upper() == "X:\\":
                    continue
                drives.append((index, kernel32.GetDriveTypeW(root)))
        except Exception:
            drives = []
        if not drives:
            # ctypes is not guaranteed in the embedded runtime, so fall back to
            # "a letter that exists and has free space". A DVD reports zero free
            # and is excluded, which is what the report must not be saved to.
            for index in range(25, 1, -1):  # Z: .. C:
                root = f"{chr(65 + index)}:\\"
                if root.upper() == "X:\\":
                    continue
                try:
                    usage = shutil.disk_usage(root)
                except OSError:
                    continue
                if usage.free > 0:
                    drives.append((index, DRIVE_FIXED))
        chosen = pick_report_root(drives)
        if chosen:
            return chosen
    return str(Path.home())


def latest_bundle(root: Path | None = None) -> tuple[Path, Path] | None:
    """Newest JSON+HTML pair written by a diagnostics run, if one exists."""
    reports = (root or mf.repo_root()) / "work" / "reports"
    if not reports.is_dir():
        return None
    pairs = [p for p in reports.glob("*.json") if p.with_suffix(".html").is_file()]
    if not pairs:
        return None
    newest = max(pairs, key=lambda p: p.stat().st_mtime)
    return newest, newest.with_suffix(".html")


def save_bundle(bundle: tuple[Path, Path], target: Path | str) -> list[Path]:
    """Copy a report bundle onto a real volume, returning the written files."""
    destination = Path(target)
    destination.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for source in bundle:
        copy = destination / source.name
        shutil.copy2(source, copy)
        written.append(copy)
    return written


class Launcher:
    def __init__(self) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.ttk = ttk
        self.log_sink = LogSink()
        self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self.last_html: Path | None = None
        self.last_bundle: tuple[Path, Path] | None = None
        self.manifest = mf.load_manifest()

        self.root = tk.Tk()
        try:
            self.root.title(f"DocSkrillaKit {__version__}")
            self.root.configure(bg=BG)
            self.root.geometry("960x640")
            self.root.minsize(820, 560)
            self._style()
            self._build()
        except Exception:
            # Never leave a half-built window behind on a constructor failure.
            try:
                self.root.destroy()
            except Exception:
                pass
            raise

        self.root.after(100, self._poll_ui)
        self._log(f"DocSkrillaKit {__version__} ready - {pi.os_family()} host, "
                  f"{'elevated' if pi.is_elevated() else 'not elevated'}")

    # -- chrome ---------------------------------------------------------
    def _style(self) -> None:
        style = self.ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=FG, font=("Segoe UI", 10))
        style.configure("Title.TLabel", background=BG, foreground=FG, font=("Segoe UI Semibold", 18))
        style.configure("Muted.TLabel", background=BG, foreground=MUTED, font=("Segoe UI", 9))
        style.configure("Panel.TLabel", background=PANEL, foreground=FG, font=("Segoe UI", 10))
        style.configure("TButton", font=("Segoe UI", 10), padding=6)
        style.configure("Accent.TButton", font=("Segoe UI Semibold", 11), padding=(10, 10))
        style.configure(
            "Treeview", background=PANEL, fieldbackground=PANEL, foreground=FG,
            rowheight=24, borderwidth=0,
        )
        style.configure("Treeview.Heading", background=PANEL, foreground=MUTED,
                        font=("Segoe UI", 9, "bold"))
        style.map("Treeview", background=[("selected", ACCENT)])

    def _build(self) -> None:
        tk, ttk = self.tk, self.ttk
        header = ttk.Frame(self.root, padding=(24, 20, 24, 8))
        header.pack(fill="x")
        ttk.Label(header, text="DocSkrillaKit", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="Offline diagnostics, repair and recovery - casual mode for quick answers, "
                 "advanced mode for every tool.",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(2, 0))

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=24, pady=12)
        self.simple = ttk.Frame(self.notebook, padding=16)
        self.advanced = ttk.Frame(self.notebook, padding=16)
        self.notebook.add(self.simple, text="  Guided  ")
        self.notebook.add(self.advanced, text="  Advanced  ")
        self._build_simple()
        self._build_advanced()

        # Log panel is created last because it sits at the bottom, so anything the
        # tabs logged above was buffered by LogSink and is flushed by attach().
        self.log = tk.Text(self.root, height=7, bg="#0b0f14", fg="#c9d1d9",
                           insertbackground=FG, relief="flat", font=("Consolas", 9), wrap="word")
        self.log.pack(fill="x", padx=24, pady=(0, 4))
        self.log.configure(state="disabled")
        self.log_sink.attach(self.log)

        self.status = ttk.Label(self.root, text="Ready", style="Muted.TLabel")
        self.status.pack(anchor="w", padx=24, pady=(0, 12))

    def _build_simple(self) -> None:
        ttk = self.ttk
        intro = ttk.Label(
            self.simple,
            text="Pick what is happening. DocSkrillaKit runs read-only checks and tells you "
                 "the next step in plain language.",
            style="Panel.TLabel", wraplength=820, justify="left",
        )
        intro.pack(anchor="w", pady=(0, 12))

        actions = ttk.Frame(self.simple)
        actions.pack(fill="x")
        ttk.Button(actions, text="Diagnose this PC", style="Accent.TButton",
                   command=self.run_diagnostics).pack(side="left", padx=(0, 8))
        ttk.Button(actions, text="Open last report",
                   command=self.open_last_report).pack(side="left", padx=(0, 8))
        ttk.Button(actions, text="Save report to disk...",
                   command=self.save_report_to_disk).pack(side="left", padx=(0, 8))
        ttk.Button(actions, text="Advanced tools", command=lambda: self.notebook.select(1)).pack(side="left")

        ttk.Label(self.simple, text="Guided fixes", style="Panel.TLabel").pack(anchor="w", pady=(20, 6))
        self.guides = ttk.Treeview(
            self.simple, columns=("steps",), show="tree headings", height=6, selectmode="browse"
        )
        self.guides.heading("#0", text="Situation")
        self.guides.heading("steps", text="First step")
        self.guides.column("#0", width=220)
        self.guides.column("steps", width=560)
        for name, steps in GUIDES.items():
            self.guides.insert("", "end", text=name, values=(steps[0],))
        self.guides.pack(fill="x")
        self.guides.bind("<<TreeviewSelect>>", self._show_guide)
        self.guide_text = ttk.Label(self.simple, text="", style="Panel.TLabel",
                                    wraplength=820, justify="left")
        self.guide_text.pack(anchor="w", pady=(8, 0))

    def _build_advanced(self) -> None:
        ttk = self.ttk
        bar = ttk.Frame(self.advanced)
        bar.pack(fill="x", pady=(0, 8))
        ttk.Label(bar, text="Category", style="Panel.TLabel").pack(side="left")
        self.category = ttk.Combobox(
            bar, values=["all", *sorted(mf.CATEGORIES)],
            state="readonly", width=16,
        )
        self.category.set("all")
        self.category.pack(side="left", padx=(8, 16))
        self.category.bind("<<ComboboxSelected>>", lambda _e: self._refresh_modules())
        ttk.Button(bar, text="Run tool", command=self.run_selected).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="Dry run", command=self.run_dry).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="Show details", command=self.show_selected).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="Verify payloads", command=self.verify_payloads).pack(side="left")

        columns = ("kind", "risk", "license", "state")
        self.tree = ttk.Treeview(self.advanced, columns=columns, show="tree headings")
        self.tree.heading("#0", text="Module")
        for col, label, width in (
            ("kind", "Kind", 90), ("risk", "Risk", 70),
            ("license", "Licence", 150), ("state", "State", 110),
        ):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, anchor="w")
        self.tree.column("#0", width=320)
        self.tree.pack(fill="both", expand=True)
        self._refresh_modules()

    # -- behaviour ------------------------------------------------------
    def _log(self, message: str) -> None:
        self.log_sink.add(message)

    def _poll_ui(self) -> None:
        """Run queued worker callbacks on the main thread (Tk is not thread safe)."""
        while True:
            try:
                job = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            job()
        self.root.after(100, self._poll_ui)

    def _show_guide(self, _event=None) -> None:
        selection = self.guides.selection()
        if not selection:
            return
        name = self.guides.item(selection[0], "text")
        self.guide_text.configure(text="\n".join(GUIDES.get(name, [])))

    def _refresh_modules(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        category = self.category.get()
        modules = self.manifest.by_category(None if category == "all" else category)
        for module in modules:
            self.tree.insert(
                "", "end", iid=module.id, text=f"{module.name}  ({module.id})",
                values=(module.kind, module.risk, module.license, "?"),
            )
        self._log(f"Loaded {len(modules)} module(s) [{category}]")

    def _selected_module(self) -> mf.Module | None:
        selection = self.tree.selection()
        if not selection:
            self._log("Select a module first.")
            return None
        return self.manifest.get(selection[0])

    def run_diagnostics(self) -> None:
        self.status.configure(text="Running diagnostics...")
        self._log("Running read-only diagnostic checks...")

        def work() -> None:
            try:
                results = diag.run_all()
                json_path, html_path = rp.write_report_bundle(
                    results, mf.repo_root() / "work" / "reports"
                )
                counts = diag.summarise(results)["counts"]
                self._ui_queue.put(
                    lambda: self._diag_done(results, counts, json_path, html_path)
                )
            except Exception as exc:  # surface, never die silently in a thread
                # Bind the text: `exc` itself is unbound once this block exits.
                message = f"Diagnostics failed: {exc}"
                self._ui_queue.put(lambda: self._diagnostics_failed(message))

        threading.Thread(target=work, daemon=True).start()

    def _diagnostics_failed(self, message: str) -> None:
        self._log(message)
        self.status.configure(text=message)

    def _diag_done(self, results, counts, json_path, html_path) -> None:
        for result in results:
            self._log(f"{result.status.upper():<5} {result.title:<24} {result.summary}")
        self._log(
            f"{counts.get(diag.OK, 0)} pass, {counts.get(diag.WARN, 0)} warn, "
            f"{counts.get(diag.FAIL, 0)} fail, {counts.get(diag.SKIP, 0)} skipped"
        )
        self._log(f"report: {html_path}")
        self._log("On the rescue media this sits in the RAM disk - use 'Save report to disk' "
                  "to keep a copy on a USB stick or internal disk.")
        self.status.configure(text=f"Report ready: {json_path.name}")
        self.last_html = html_path
        self.last_bundle = (json_path, html_path)
        _open_path(html_path)

    def save_report_to_disk(self) -> None:
        """Copy the current report bundle onto a disk or USB volume."""
        from tkinter import filedialog

        bundle = self.last_bundle or latest_bundle()
        if bundle is None:
            self._log("No report yet - run 'Diagnose this PC' first.")
            return
        chosen = filedialog.askdirectory(
            title="Save the report to a disk or USB volume",
            initialdir=suggested_report_dir(),
            mustexist=True,
            parent=self.root,
        )
        if not chosen:
            self._log("Report not saved (dialog cancelled).")
            return
        try:
            written = save_bundle(bundle, chosen)
        except OSError as exc:
            self._log(f"could not save the report to {chosen}: {exc}")
            self.status.configure(text="Report not saved")
            return
        for path in written:
            self._log(f"saved: {path}")
        self.status.configure(text=f"Report saved to {chosen}")

    def open_last_report(self) -> None:
        if self.last_html and self.last_html.exists():
            _open_path(self.last_html)
            return
        bundle = latest_bundle()
        if bundle is None:
            self._log("No report yet - run 'Diagnose this PC' first.")
            return
        _open_path(bundle[1])

    def _set_row_state(self, module_id: str, state: str) -> None:
        """Update a row only if it is currently displayed (filters hide rows)."""
        if not self.tree.exists(module_id):
            return
        values = self.tree.item(module_id, "values")
        self.tree.item(module_id, values=(values[0], values[1], values[2], state))

    def show_selected(self) -> None:
        module = self._selected_module()
        if not module:
            return
        state = runner.verify_payload(module)
        self._log(f"--- {module.name} ({module.id}) ---")
        self._log(f"kind={module.kind} risk={module.risk} licence={module.license}")
        self._log(module.description)
        for platform_key, argv in module.run.items():
            self._log(f"run[{platform_key}]: {' '.join(argv)}")
        self._log(f"payload: {state['state']} - {state['detail']}")
        self._set_row_state(module.id, state["state"])

    def run_selected(self) -> None:
        self._launch(dry_run=False)

    def run_dry(self) -> None:
        self._launch(dry_run=True)

    def _launch(self, dry_run: bool) -> None:
        module = self._selected_module()
        if not module:
            return
        params = self._ask_params(module)
        if params is None:
            self._log(f"{module.id}: cancelled before launch")
            return
        record = launch_module(module, params, confirm=self._confirm_run, dry_run=dry_run)
        if record is None:
            self._log(f"{module.id}: cancelled at the risk prompt")
            return
        verb = "launched" if record.executed else "dry-run"
        self._log(f"{verb} {module.id}: {' '.join(record.argv) or '(no command)'} -> {record.note}")
        if record.executed:
            self.status.configure(text=f"{module.name}: {record.note}")

    def _ask_params(self, module: mf.Module) -> dict[str, str] | None:
        """Collect the parameters a module needs, or None when cancelled.

        chkdsk, dism, clamav and friends cannot be launched without one, so the
        launcher asks instead of handing them to the runner to refuse.
        """
        if not module.params:
            return {}
        from tkinter import simpledialog

        values: dict[str, str] = {}
        for name in module.params:
            answer = simpledialog.askstring(
                f"{module.name}: {name}",
                f"Value for '{name}' ({module.id}):",
                parent=self.root,
            )
            if answer is None:
                return None
            values[name] = answer.strip()
        return values

    def _confirm_run(self, module: mf.Module, argv: list[str]) -> bool:
        """Yes/no before anything that is not a read-only low-risk tool."""
        from tkinter import messagebox

        command = " ".join(argv) or "(no command)"
        warning = (
            "This tool can destroy data if it is pointed at the wrong volume."
            if (module.risk or "").lower() == "high"
            else "This is not a read-only scan - check the command before it runs."
        )
        return messagebox.askyesno(
            f"Run {module.name}?",
            f"Risk: {module.risk}\nCommand: {command}\n\n{warning}\n\nRun it now?",
            parent=self.root,
        )

    def verify_payloads(self) -> None:
        tally: dict[str, int] = {}
        for module in self.manifest.modules:
            state = runner.verify_payload(module)
            tally[state["state"]] = tally.get(state["state"], 0) + 1
            self._set_row_state(module.id, state["state"])
        self._log("payload verification: " + ", ".join(f"{k}={v}" for k, v in sorted(tally.items())))

    def run(self) -> int:
        self.root.mainloop()
        return 0


def main(args=None) -> int:
    """Start the launcher, or exit non-zero with a readable message."""
    if not display_available():
        print(
            "error: no graphical display detected. Use the CLI instead, for example:\n"
            "  docskrilla diag        (read-only scan, writes an HTML report)\n"
            "  docskrilla modules     (list tools)\n"
            "Set DOCSKRILLA_HEADLESS=1 to force CLI-only behaviour in CI.",
            file=sys.stderr,
        )
        return 2
    try:
        import tkinter
    except Exception as exc:
        print(f"error: tkinter is unavailable in this Python build ({exc}); use the CLI instead",
              file=sys.stderr)
        return 2

    try:
        launcher = Launcher()
    except tkinter.TclError as exc:
        print(f"error: could not open a window ({exc}); use the CLI instead", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"error: launcher failed to initialise ({exc}); use the CLI instead", file=sys.stderr)
        return 2

    try:
        return launcher.run()
    finally:
        try:
            launcher.root.destroy()
        except Exception:
            pass
