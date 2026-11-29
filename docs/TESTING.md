# Testing the media

The ISO is unsigned, so "it built" proves very little. Every image must be
booted in **both** firmware modes before it goes near real hardware, and the
result has to be a picture of the screen, not an assumption.

## What you need

| Piece | Why | How |
| --- | --- | --- |
| Windows ADK + WinPE add-on | `copype`, `MakeWinPEMedia`, `WinPE_OCs` | `winget install --id Microsoft.WindowsADK -e` then `winget install --id Microsoft.WindowsADK.WinPEAddon -e` |
| Elevated shell | `dism` mounts `boot.wim`; `oscdimg` writes the ISO | UAC prompt per command |
| Portable QEMU in `vendor\qemu` | boot test without installing a hypervisor | see below |
| The ISO | `dist\DocSkrillaKit.iso` | `scripts\build-winpe.ps1` |

The ADK installs to `C:\Program Files (x86)\Windows Kits\10` (~3.4 GB) and is
the only thing this workflow puts outside the repository. `vendor\`, `build\`
and `dist\` are all git-ignored.

## Portable QEMU, no installation

`vendor\qemu` is a plain unpacked tree: `qemu-system-x86_64.exe`, its DLLs, and
`share\` with `edk2-x86_64-code.fd` (UEFI/OVMF) and `bios-256k.bin` (SeaBIOS).
Nothing is registered, no PATH entry, no Program Files. To rebuild it from the
upstream Windows installer:

```
7z x -y -ovendor\qemu vendor\qemu-setup.exe
```

Any 7-Zip with NSIS support works. Note that `7za.exe` from the *Extra* package
does **not** have it, and the 7-Zip MSI refuses `msiexec /a` here, so the working
route was: pull the CAB out of the MSI (scan for the `MSCF` header, take
`cbCabinet` bytes at `+8`), `expand.exe -F:*` it, and use the resulting
`_7z.exe` (the MSI prefixes payloads with an underscore).

## Build

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build-winpe.ps1   # elevated
```

The script runs `copype` and `MakeWinPEMedia` through the ADK's own
`DandISetEnv.bat`; without it `WinPERoot`, `OSCDImgRoot` and `DISMRoot` are empty
and `copype` fails with "processor architecture was not found".

It also deletes `media\boot\bootfix.bin` from the staged tree. That file is the
reason a fresh WinPE ISO stops at **"Press any key to boot from CD or DVD"** — in
UEFI, a firmware that gets no key times out
(`BdsDxe: failed to start Boot0001 … Time out`) and falls through to PXE.

## Boot test

```bash
python scripts/qemu-boot.py legacy 330      # SeaBIOS, 1024x768
python scripts/qemu-boot.py uefi 330        # OVMF, 1280x800
```

Both run headless (`-display none`) and pull frames from the QEMU monitor over
**QMP** — the human monitor echoes keystrokes and parses paths as expressions, so
`screendump` must go through QMP with a JSON filename. Frames land as PNG in
`work\boot\<mode>\`, which is the evidence for "where did it stop".

The driver sends keypresses during the first 30 seconds, so it still works
against an ISO that has `bootfix.bin` and prompts.

## Settings that matter

* **`-accel tcg,thread=single`.** Multi-threaded TCG on Windows froze the guest
  on the Windows boot splash: ten frames from t+4s to t+420s were byte-identical.
  With single-thread TCG the same ISO booted normally.
* **1 vCPU, `-m 4096`, `-cpu max`** for the same reason — fewer moving parts in
  the emulator, more RAM than WinPE needs to unpack `boot.wim` (~525 MB).
* Timing under TCG means nothing about real hardware. A boot that takes ~150 s
  here is a few seconds on a machine with virtualisation support.

## What the current image does

Build `2a5ee786…` (558.3 MB), booted in this VM:

* **Legacy:** Windows splash (t+4…30 s) → `wpeinit.exe` console (t+100 s) →
  DocSkrillaKit GUI at t+150 s, stable through t+270 s. It reports
  `Loaded 26 module(s) [all]` and `ready - windows host, elevated`, with
  `startnet.cmd` behind the window.
* **UEFI:** TianoCore splash → boot prompt (removed in later builds) → black while
  loading → the same GUI at t+150 s, stable through t+270 s.

## Still unproven

* **Secure Boot.** The image is unsigned; real hardware with Secure Boot on will
  refuse it until it is signed via the Microsoft UEFI CA or Secure Boot is
  disabled (`docs/SECURITY.md`).
* **Real hardware**, including network drivers: the base WinPE image has no NIC
  driver for most machines, so anything network-dependent is untested.
* **Payload modules inside the image.** Archives report `archived` and the runner
  refuses them, so `testdisk`, `autoruns`, `ventoy` and `memtest86+` need
  extraction before they can run from the media.
