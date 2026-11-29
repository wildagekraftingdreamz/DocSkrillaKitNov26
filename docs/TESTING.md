# Testing the media

The ISO is unsigned, so "it built" proves very little. Every image must be
booted in **both** firmware modes before it goes near real hardware, and the
result has to be a picture of the screen, not an assumption.

## What you need

| Piece | Why | How |
| --- | --- | --- |
| Windows ADK + WinPE add-on | `copype`, `oscdimg`, `WinPE_OCs` | `winget install --id Microsoft.WindowsADK -e` then `winget install --id Microsoft.WindowsADK.WinPEAddon -e` |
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

The script runs `copype` through the ADK's own `DandISetEnv.bat`; without it
`WinPERoot`, `OSCDImgRoot` and `DISMRoot` are empty and `copype` fails with
"processor architecture was not found".

**The ISO is built with `oscdimg`, not `MakeWinPEMedia`.** WinPE media carry two
separate boot prompts, and `MakeWinPEMedia` hard-codes the prompting variant of
the UEFI one:

| Chain | Loader | Where the prompt comes from |
| --- | --- | --- |
| BIOS / El Torito | `etfsboot.com` | `\boot\bootfix.bin` on the disc (the name is also baked into `etfsboot.com`'s own name table) |
| UEFI | `efisys.bin` | the loader image itself |

The ADK ships `efisys_noprompt.bin` next to `efisys.bin` in `Oscdimg\amd64`, so
the script assembles the image itself:

```
oscdimg -m -o -u2 -udfver102 "-bootdata:2#p0,e,b<etfsboot.com>#pEF,e,b<efisys_noprompt.bin>" <media> <iso>
```

Deleting `media\boot\bootfix.bin` on its own is **not** enough. That was tried
first: the staged tree was rebuilt without the file, and the finished ISO still
stopped at "Press any key to boot from CD or DVD" because the prompt that
matters in UEFI lives in `efisys.bin`, not on the disc. The deletion is kept
anyway, since it removes the BIOS-side dependency on that file.

## Boot test

```bash
python scripts/qemu-boot.py legacy 330      # SeaBIOS, 1024x768
python scripts/qemu-boot.py uefi 330        # OVMF, 1280x800
```

Both run headless (`-display none`) and pull frames from the QEMU monitor over
**QMP** — the human monitor echoes keystrokes and parses paths as expressions, so
`screendump` must go through QMP with a JSON filename. Frames land as PNG in
`work\boot\<mode>\`, which is the evidence for "where did it stop".

The driver sends keypresses during the first 30 seconds by default, so it still
works against an ISO that prompts. Pass `--no-keypress` to send nothing at all —
that is the only way to prove the media boots unattended rather than falling
through to PXE.

## Settings that matter

* **`-accel tcg,thread=single`.** Multi-threaded TCG on Windows froze the guest
  on the Windows boot splash: ten frames from t+4s to t+420s were byte-identical.
  With single-thread TCG the same ISO booted normally.
* **1 vCPU, `-m 4096`, `-cpu max`** for the same reason — fewer moving parts in
  the emulator, more RAM than WinPE needs to unpack `boot.wim` (~525 MB).
* Timing under TCG means nothing about real hardware. A boot that takes ~150 s
  here is a few seconds on a machine with virtualisation support.

## What the current image does

* **Legacy and UEFI both reach the GUI** on build `2a5ee786…` (558.3 MB, built
  with the prompting `efisys.bin`): Windows/OVMF splash → `wpeinit.exe` console
  (t+100 s) → DocSkrillaKit at t+150 s, stable through t+270 s. It reports
  `Loaded 26 module(s) [all]` and `ready - windows host, elevated`, with
  `startnet.cmd` behind the window.
* **UEFI without a keypress stops** on that build: the prompt times out and the
  firmware falls through to PXE (`BdsDxe: failed to start Boot0001 … Time out`).
  Passing one keypress to the VM was enough to boot normally.
* **UEFI with no input at all now works** on build `377ae706…` (555.8 MB,
  `efisys_noprompt.bin`):

  ```
  python scripts/qemu-boot.py uefi 330 --no-keypress
  keypress injection disabled: the boot must proceed on its own
  ```

  The firmware goes straight to `BdsDxe: loading Boot0001 "UEFI QEMU DVD-ROM
  QM00003"` / `BdsDxe: starting Boot0001 …` (frames `01-t004` … `03-t030`) — no
  "Press any key", no `Time out`, no PXE — and DocSkrillaKit is up at t+150 s
  with byte-identical frames at t+210 s and t+270 s (35,576 B each). QEMU exited
  with code 0. Frames: `work\boot\uefi\`.
* **Legacy with no input at all also works** on the same build
  (`python scripts/qemu-boot.py legacy 330 --no-keypress`): Windows boot splash
  at t+4…30 s (frames `01-t004` … `03-t030`, 11,637 B each), animation at t+60 s,
  then the same GUI at t+150 s and byte-identical frames at t+210 s and t+270 s
  (28,416 B each), QEMU exit code 0. SeaBIOS never asked for a key, so the
  `oscdimg` rebuild kept the El Torito/BIOS entry intact — it did not merely drop
  the BIOS boot sector. Frames: `work\boot\legacy\`.

## Still unproven

* **Secure Boot.** The image is unsigned; real hardware with Secure Boot on will
  refuse it until it is signed via the Microsoft UEFI CA or Secure Boot is
  disabled (`docs/SECURITY.md`).
* **Real hardware**, including network drivers: the base WinPE image has no NIC
  driver for most machines, so anything network-dependent is untested.
* **Payload modules inside the image.** Archives report `archived` and the runner
  refuses them, so `testdisk`, `autoruns`, `ventoy` and `memtest86+` need
  extraction before they can run from the media.
