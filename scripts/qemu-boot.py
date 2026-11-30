"""Boot dist/DocSkrillaKit.iso headless in QEMU and capture what the screen shows.

Uses QMP (JSON) rather than the human monitor, because the human monitor echoes
keystrokes and hides the actual reply. Frames are pulled with screendump and
converted from QEMU's PPM to PNG so they can be inspected as images.

Usage: python scripts/qemu-boot.py legacy|uefi [seconds-to-run] [--iso path] [--no-keypress]
                            [--keys tab,ret,...] [--type "command"]
                            [--disk image] [--steps steps.json]

--keys drives the guest GUI from the keyboard: after the boot frames are
captured, each named key is sent in order and followed by a frame a few seconds
later. That is how a payload can be launched inside the booted image and
photographed doing it. --type sends a command line into a console the image
left open and presses Enter, which is how a payload is launched for real. Keys
go to the focused window without adding hardware; an emulated pointer is
deliberately not used, because adding a usb-tablet to this VM made WinPE restart
on its own.

--iso defaults to dist/DocSkrillaKit.iso; pass it to test an image that was
filed elsewhere (the built ISOs are kept in DocSkrillaIsos by hash).

The --no-keypress flag sends no keys at all, which is how you prove the ISO
boots unattended instead of waiting at "Press any key to boot from CD or DVD".
"""

from __future__ import annotations

import ctypes
import json
import pathlib
import socket
import struct
import subprocess
import sys
import time
import zlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
QEMU = ROOT / "vendor" / "qemu" / "qemu-system-x86_64.exe"
ISO = ROOT / "dist" / "DocSkrillaKit.iso"


def ppm_to_png(ppm: pathlib.Path, png: pathlib.Path) -> tuple[int, int]:
    data = ppm.read_bytes()
    if not data.startswith(b"P6"):
        raise ValueError(f"not a binary PPM: {data[:8]!r}")
    idx, fields = 2, []
    while len(fields) < 3:
        while data[idx : idx + 1].isspace():
            idx += 1
        if data[idx : idx + 1] == b"#":
            while data[idx : idx + 1] not in (b"\n", b"\r"):
                idx += 1
            continue
        start = idx
        while not data[idx : idx + 1].isspace():
            idx += 1
        fields.append(int(data[start:idx]))
    idx += 1
    width, height, maxval = fields
    pixels = data[idx : idx + width * height * 3]
    if maxval != 255 or len(pixels) != width * height * 3:
        raise ValueError(f"bad PPM ({maxval=}, {len(pixels)} bytes)")
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        raw += pixels[y * width * 3 : (y + 1) * width * 3]

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (struct.pack(">I", len(payload)) + tag + payload
                + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF))

    png.write_bytes(b"\x89PNG\r\n\x1a\n"
                    + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                    + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
                    + chunk(b"IEND", b""))
    return width, height


def short_path(path: pathlib.Path) -> str:
    """8.3 form of a path, because HMP screendump cannot take a quoted argument."""
    buf = ctypes.create_unicode_buffer(1024)
    if ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, 1024):
        return buf.value
    return str(path)


class Qmp:
    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.buf = b""
        self.greeting = self.read()

    def read(self) -> dict:
        while b"\n" not in self.buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                return {"error": "connection closed"}
            self.buf += chunk
        line, _, self.buf = self.buf.partition(b"\n")
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            return {"raw": line.decode(errors="replace")}

    def send(self, **payload) -> dict:
        self.sock.sendall((json.dumps(payload) + "\n").encode())
        while True:
            reply = self.read()
            if "event" in reply:
                continue
            return reply

    def hmp(self, command: str) -> str:
        reply = self.send(execute="human-monitor-command", arguments={"command-line": command})
        if "error" in reply:
            return "ERROR: " + str(reply["error"].get("desc", reply["error"]))
        return str(reply.get("return", ""))


# Key names accepted by --keys and --steps, mapped to the qcodes QEMU's
# send-key wants. alt-tab matters because the console behind the launcher only
# receives typing when it has focus.
QCODES = {
    "tab": ["tab"], "ret": ["ret"], "enter": ["ret"], "esc": ["esc"],
    "spc": ["spc"], "space": ["spc"], "up": ["up"], "down": ["down"],
    "left": ["left"], "right": ["right"], "f5": ["f5"], "f6": ["f6"],
    "home": ["home"], "end": ["end"], "del": ["delete"],
    "altf4": ["alt", "f4"], "stab": ["shift", "tab"],
    "alttab": ["alt", "tab"], "ctrltab": ["ctrl", "tab"],
}
# Characters --type and --steps can send, as the qcodes each one needs.
TYPEMAP = {
    " ": ["spc"], "\\": ["backslash"], ":": ["shift", "semicolon"],
    ".": ["dot"], "-": ["minus"], "_": ["shift", "minus"],
    "/": ["slash"], "=": ["equal"], "\"": ["shift", "apostrophe"],
    "(": ["shift", "9"], ")": ["shift", "0"], "&": ["shift", "7"],
    ">": ["shift", "dot"], "<": ["shift", "comma"], "|": ["shift", "backslash"],
    "'": ["apostrophe"], "*": ["shift", "8"], ",": ["comma"],
    ";": ["semicolon"], "+": ["shift", "equal"], "!": ["shift", "1"],
    "?": ["shift", "slash"], "%": ["shift", "5"], "$": ["shift", "4"],
    "#": ["shift", "3"], "@": ["shift", "2"], "^": ["shift", "6"],
}
for _char in "abcdefghijklmnopqrstuvwxyz0123456789":
    TYPEMAP[_char] = [_char]
for _letter in "abcdefghijklmnopqrstuvwxyz":
    QCODES[_letter] = [_letter]
for _digit in "0123456789":
    QCODES[_digit] = [_digit]


def main() -> int:
    argv = sys.argv[1:]
    iso = ISO
    if "--iso" in argv:
        at = argv.index("--iso")
        if at + 1 >= len(argv):
            print("--iso needs a path")
            return 2
        iso = pathlib.Path(argv[at + 1])
        del argv[at : at + 2]
    disk = None
    if "--disk" in argv:
        at = argv.index("--disk")
        if at + 1 >= len(argv):
            print("--disk needs a path")
            return 2
        disk = pathlib.Path(argv[at + 1])
        del argv[at : at + 2]
    steps: list[dict] = []
    if "--steps" in argv:
        at = argv.index("--steps")
        if at + 1 >= len(argv):
            print("--steps needs a JSON file")
            return 2
        try:
            steps = json.loads(pathlib.Path(argv[at + 1]).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"--steps could not be read: {exc}")
            return 2
        del argv[at : at + 2]
    typed = ""
    if "--type" in argv:
        at = argv.index("--type")
        if at + 1 >= len(argv):
            print("--type needs a string")
            return 2
        typed = argv[at + 1]
        unsupported = {ch for ch in typed if ch not in TYPEMAP}
        if unsupported:
            print(f"--type cannot send: {', '.join(sorted(unsupported))!r}")
            return 2
        del argv[at : at + 2]
    keys: list[str] = []
    if "--keys" in argv:
        at = argv.index("--keys")
        if at + 1 >= len(argv):
            print("--keys needs a comma separated list, e.g. tab,tab,ret")
            return 2
        keys = [item.strip().lower() for item in argv[at + 1].split(",") if item.strip()]
        unknown_keys = set(keys) - set(QCODES)
        if unknown_keys:
            print(f"unknown key(s): {', '.join(sorted(unknown_keys))}")
            return 2
        del argv[at : at + 2]
    flags = [arg for arg in argv if arg.startswith("--")]
    positional = [arg for arg in argv if not arg.startswith("--")]
    no_keypress = "--no-keypress" in flags
    usb_disk = "--usb-disk" in flags
    unknown = set(flags) - {"--no-keypress", "--usb-disk"}
    if unknown:
        print(f"unknown flag(s): {', '.join(sorted(unknown))}")
        return 2
    if not positional:
        print("usage: qemu-boot.py legacy|uefi [seconds] [--iso path] [--no-keypress]")
        return 2
    mode = positional[0].lower()
    run_for = int(positional[1]) if len(positional) > 1 else 200
    if mode not in {"legacy", "uefi"}:
        print("usage: qemu-boot.py legacy|uefi [seconds]")
        return 2
    for path, label in ((QEMU, "QEMU"), (iso, "ISO")):
        if not path.is_file():
            print(f"{label} missing: {path}")
            return 2
    if disk is not None and not disk.is_file():
        print(f"disk image missing: {disk}")
        return 2
    print(f"iso      : {iso.name} ({iso.stat().st_size / (1024 * 1024):.1f} MB)")

    outdir = ROOT / "work" / "boot" / mode
    outdir.mkdir(parents=True, exist_ok=True)
    for stale in list(outdir.glob("*.ppm")) + list(outdir.glob("*.png")):
        stale.unlink()
    qemu_log = ROOT / "work" / f"qemu-{mode}.out"
    qemu_log.write_text("")

    port = 4444 if mode == "legacy" else 4445
    # No -no-reboot: a guest reset should loop visibly, not end the observation.
    # thread=single: multi-threaded TCG on Windows is a known source of guest
    # hangs, which is what froze the first legacy attempt on the boot splash.
    args = [str(QEMU), "-m", "4096", "-smp", "1", "-accel", "tcg,thread=single",
            "-cpu", "max", "-vga", "std", "-display", "none", "-cdrom", str(iso),
            "-boot", "d", "-qmp", f"tcp:127.0.0.1:{port},server,nowait"]
    if disk is not None:
        # IDE, not virtio: WinPE has no virtio storage driver, so a virtio disk
        # would simply not appear. This is the second disk a report is saved to.
        # --usb-disk attaches it as a stick instead, which WinPE mounts on its
        # own with a drive letter; a plain IDE disk is left unlettered until
        # diskpart is run, and keyboard input cannot reach the console while the
        # launcher owns the window.
        target_disk = disk.resolve()
        if usb_disk:
            # -usb gives the machine its default USB controller; without it the
            # usb-storage device has no bus to attach to.
            args += ["-usb", "-drive", f"file={target_disk},format=raw,if=none,id=usbstick",
                     "-device", "usb-storage,drive=usbstick"]
        else:
            args += ["-drive", f"file={target_disk},format=raw,if=ide"]
        print(f"second disk: {disk.name} ({disk.stat().st_size / (1024 * 1024):.0f} MB)")

    if mode == "uefi":
        ovmf = ROOT / "vendor" / "qemu" / "share" / "edk2-x86_64-code.fd"
        if not ovmf.is_file():
            print(f"OVMF missing: {ovmf}")
            return 2
        args += ["-drive", f"if=pflash,format=raw,readonly=on,file={ovmf}"]
        print(f"firmware : OVMF ({ovmf.name})")
    else:
        print("firmware : SeaBIOS (default)")

    started = time.time()
    with open(qemu_log, "wb") as log_handle:
        proc = subprocess.Popen(args, cwd=str(QEMU.parent), stdout=log_handle, stderr=subprocess.STDOUT)

        sock = None
        for _ in range(60):
            if proc.poll() is not None:
                break
            try:
                sock = socket.create_connection(("127.0.0.1", port), timeout=3)
                break
            except OSError:
                time.sleep(0.5)
        if sock is None:
            print(f"QEMU never opened QMP (exit {proc.returncode})")
            print(qemu_log.read_text(errors="replace")[-600:])
            return 1
        sock.settimeout(15)
        qmp = Qmp(sock)
        qmp.send(execute="qmp_capabilities")

        # An ISO with boot\bootfix.bin prompts "Press any key to boot from CD or
        # DVD"; without a key the firmware gives up and falls through to PXE.
        # --no-keypress proves the media no longer needs that key.
        if no_keypress:
            print("  keypress injection disabled: the boot must proceed on its own")
        else:
            for key_at in (2, 5, 8, 12, 16, 20, 25, 30):
                while time.time() - started < key_at:
                    time.sleep(0.2)
                qmp.send(execute="send-key",
                         arguments={"keys": [{"type": "qcode", "data": "spc"}]})
            print("  keypresses sent for the boot prompt")

        marks = [4, 15, 30, 60, 100, 150, 210, 270, 340, 420, 500]
        marks = [m for m in marks if m <= run_for]
        for index, mark in enumerate(marks, 1):
            while time.time() - started < mark:
                if proc.poll() is not None:
                    break
                time.sleep(1)
            if proc.poll() is not None:
                print(f"  QEMU exited before t+{mark}s (code {proc.returncode})")
                break
            ppm = outdir / f"{index:02d}-t{mark:03d}.ppm"
            # QMP screendump takes a JSON string filename; the HMP variant parses
            # its argument as an expression and rejects Windows paths.
            reply = qmp.send(execute="screendump", arguments={"filename": str(ppm)})
            if "error" in reply:
                reply = reply["error"].get("desc", str(reply["error"]))
            else:
                reply = ""
            status = qmp.hmp("info status").strip().replace("\r\n", " ")
            if ppm.is_file():
                try:
                    w, h = ppm_to_png(ppm, ppm.with_suffix(".png"))
                    print(f"  t+{mark:>3}s  {ppm.with_suffix('.png').name}  {w}x{h}  [{status[:40]}]")
                except ValueError as exc:
                    print(f"  t+{mark:>3}s  {ppm.name}: {exc}")
            else:
                print(f"  t+{mark:>3}s  no frame (reply={reply.strip()[:80]!r}, {status[:40]})")

        # Drive the GUI from the keyboard: every key is followed by a frame, so
        # the effect of each key is on disk even when the interaction fails.
        for index, key in enumerate(keys, 1):
            if proc.poll() is not None:
                print(f"  QEMU exited before key {index} ({key})")
                break
            qmp.send(execute="send-key", arguments={
                "keys": [{"type": "qcode", "data": qcode} for qcode in QCODES[key]]})
            print(f"  key {index}: {key}")
            time.sleep(4)
            shot = outdir / f"k{index:02d}-after-{key}.ppm"
            reply = qmp.send(execute="screendump", arguments={"filename": str(shot)})
            if "error" in reply:
                print(f"  key {index}: screendump failed {reply['error']}")
            elif shot.is_file():
                w, h = ppm_to_png(shot, shot.with_suffix(".png"))
                print(f"  key {index}: {shot.with_suffix('.png').name}  {w}x{h}")

        if typed and proc.poll() is None:
            for char in typed:
                qmp.send(execute="send-key", arguments={
                    "keys": [{"type": "qcode", "data": code} for code in TYPEMAP[char]]})
                time.sleep(0.03)
            qmp.send(execute="send-key", arguments={"keys": [{"type": "qcode", "data": "ret"}]})
            print(f"  typed {len(typed)} chars + Enter")
            for wait in (8, 12, 20):
                time.sleep(wait)
                shot = outdir / f"typed-{wait:02d}.ppm"
                reply = qmp.send(execute="screendump", arguments={"filename": str(shot)})
                if "error" not in reply and shot.is_file():
                    w, h = ppm_to_png(shot, shot.with_suffix(".png"))
                    print(f"  typed: {shot.with_suffix('.png').name}  {w}x{h}")

        # Arbitrary scripted interaction: the launcher has to be driven through
        # several steps (tab around, type, confirm, screenshot) to prove a button
        # works, which one --keys list and one --type line cannot express.
        step_index = 0
        for action in steps:
            if proc.poll() is not None:
                print("  steps: QEMU exited before the script finished")
                break
            if "wait" in action:
                time.sleep(float(action["wait"]))
            if "keys" in action:
                for name in action["keys"]:
                    qmp.send(execute="send-key", arguments={
                        "keys": [{"type": "qcode", "data": code} for code in QCODES[name]]})
                    # WinPE under TCG is slow enough to drop closely spaced keys.
                    time.sleep(0.6)
                print(f"  steps: keys {','.join(action['keys'])}")
            if "type" in action:
                line = action["type"]
                unsupported = {ch for ch in line if ch not in TYPEMAP}
                if unsupported:
                    print(f"  steps: cannot type {sorted(unsupported)!r}; step skipped")
                else:
                    for char in line:
                        qmp.send(execute="send-key", arguments={
                            "keys": [{"type": "qcode", "data": code} for code in TYPEMAP[char]]})
                        time.sleep(0.03)
                    qmp.send(execute="send-key", arguments={"keys": [{"type": "qcode", "data": "ret"}]})
                    print(f"  steps: typed {len(line)} chars + Enter")
            if "shot" in action:
                step_index += 1
                shot = outdir / f"step{step_index:02d}-{action['shot']}.ppm"
                reply = qmp.send(execute="screendump", arguments={"filename": str(shot)})
                if "error" in reply:
                    print(f"  steps: screendump failed {reply['error']}")
                elif shot.is_file():
                    w, h = ppm_to_png(shot, shot.with_suffix(".png"))
                    print(f"  steps: {shot.with_suffix('.png').name}  {w}x{h}")

        if proc.poll() is None:
            qmp.send(execute="quit")
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
    sock.close()

    frames = sorted(outdir.glob("*.png"))
    print(f"\nframes   : {len(frames)} in {outdir}")
    print(f"exit code: {proc.returncode}")
    text = qemu_log.read_text(errors="replace").strip()
    if text:
        print("qemu log :\n" + text[-800:])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
