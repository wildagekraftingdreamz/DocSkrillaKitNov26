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

## Payloads

The media ships its bundled tools **extracted**, not as archives:

* `scripts/stage-payloads.py` reads the manifest, checks each payload file
  against its pinned `sha256`, and unpacks the zips into `payloads/<id>/` in the
  mounted `boot.wim`. The build calls it right after copying `src` and
  `manifest`, and fails the build if a declared entrypoint is missing.
* `boot.wim` grows by ~50 MB even though the payloads are 137 MB on disk — the
  WIM compresses them.
* A module may declare an `entrypoint` (`testdisk-7.2/testdisk_win.exe`,
  `Autoruns64.exe`, `ventoy-1.1.18/altexe/Ventoy2Disk_X64.exe`,
  `memtest64.efi`). The entrypoint must be a 64-bit binary: the amd64 media
  carries no 32-bit subsystem, so a 32-bit entrypoint is present and verified
  but cannot run (see the launch test below). When that
  file exists the runner reports `ready` and starts it directly. Without one it
  still reports `archived` and refuses to run, which is what the host tree does:
  it holds the pinned archives and nothing extracted.

Inspect the staged tree without booting:

```
vendor\7zip\_7z.exe l build\winpe\media\media\sources\boot.wim | Select-String payloads
```

## Boot test

```bash
python scripts/qemu-boot.py legacy 330      # SeaBIOS, 1024x768
python scripts/qemu-boot.py uefi 330        # OVMF, 1280x800
```

Both default to `dist\DocSkrillaKit.iso`; add `--iso <path>` to test an image
that was filed elsewhere.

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
* **The payload build `73e27214…` (634.5 MB) boots in both modes with no input**
  and carries the extracted tools:

  ```
  python scripts/qemu-boot.py legacy 330 --no-keypress --iso <path>
  python scripts/qemu-boot.py uefi   330 --no-keypress --iso <path>
  ```

  Legacy: 8 frames, 11,637 B splash frames, GUI at 28,416 B from t+150 s on,
  exit 0. UEFI: 8 frames, 11,828 B firmware hand-off frames, GUI at 35,576 B,
  exit 0. The GUI still reports `Loaded 26 module(s) [all]` and
  `ready - windows host, elevated`. Inside the shipped `boot.wim` the payload
  tree has 121 entries, all four entrypoints resolve, and no `.zip` ships except
  `python\python313.zip`. Frames: `work\boot\{legacy,uefi}-73e27214\`.

* **`8574c91b…` (634.4 MB) launches a payload from the console, but only a
  64-bit one.** `startnet.cmd` now always ends on `cmd.exe`, so closing the
  launcher leaves a usable prompt ("launcher closed. Type a tool path to run it,
  or 'exit' to restart."). Driven from the keyboard:

  ```bash
  python scripts/qemu-boot.py legacy 330 --no-keypress --iso <path> \
      --keys altf4 \
      --type 'x:\docskrillakit\payloads\testdisk\testdisk-7.2\testdisk_win.exe'
  ```

  `k01-after-altf4.png` shows the GUI gone and `X:\Windows\System32>` under the
  console banner; `typed-08.png` shows the echoed path and Windows refusing it:

  ```
  This version of x:\docskrillakit\payloads\testdisk\testdisk-7.2\testdisk_win.exe
  is not compatible with the version of Windows you're running.
  ```

  That is not a staging fault: all four executables in `testdisk-7.2.win.zip`
  are `IMAGE_FILE_MACHINE_I386` (`0x14c`), and the ADK's amd64 `WinPE_OCs` ships
  no WoW64 component, so the image has no 32-bit subsystem at all. The same
  mechanism does run a 64-bit payload — `--type
  'x:\docskrillakit\payloads\autoruns\autoruns64.exe'` loads `Autoruns64.exe`
  (`0x8664`, extracted from its zip into `boot.wim`) and paints the Sysinternals
  license dialog over the console (`typed-08.png`, `typed-20.png`). Keep the
  path lower case: `--type` maps only lower-case characters, so `Autoruns64.exe`
  is refused before the VM even starts.

  Frames: the driver empties `work\boot\legacy\` at the start of each run, so
  the second run overwrote the TestDisk screenshots; the Autoruns ones are kept
  in `work\boot\legacy-8574c91b\`. Logs, including the frame sizes of the
  TestDisk run: `work\boot-run-8574.log` and `work\boot-run-autoruns.log`.

## Still unproven

* **Secure Boot.** The image is unsigned; real hardware with Secure Boot on will
  refuse it until it is signed via the Microsoft UEFI CA or Secure Boot is
  disabled (`docs/SECURITY.md`).
* **Real hardware**, including network drivers: the base WinPE image has no NIC
  driver for most machines, so anything network-dependent is untested.
* **Most payloads are still unlaunched, and 32-bit ones cannot run at all.**
  `Autoruns64.exe` is the only staged tool started inside the booted VM, and
  only as far as its license dialog. TestDisk for Windows is 32-bit only
  upstream, so its entrypoint is present, checksum-verified and reported
  `ready`, yet the amd64 image cannot execute it; the same applies to any
  other 32-bit payload. Closing that needs an x86 WinPE build or 64-bit
  builds of the tools.
