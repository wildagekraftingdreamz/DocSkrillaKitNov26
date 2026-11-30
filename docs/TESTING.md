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
  `memtest64.efi`). When that file exists the runner reads its PE/COFF machine
  type and reports `ready` only if it was built for the host's architecture; a
  32-bit entrypoint on the amd64 media reports `incompatible` and is refused
  instead of being started (see "32-bit payloads" below). Without an entrypoint
  it still reports `archived` and refuses to run, which is what the host tree
  does: it holds the pinned archives and nothing extracted.

Inspect the staged tree without booting:

```
vendor\7zip\_7z.exe l build\winpe\media\media\sources\boot.wim | Select-String payloads
```

## 32-bit payloads, and why the media stays amd64

The launch test below ended in "This version of ... is not compatible with the
version of Windows you're running" because `testdisk-7.2.win.zip` is an all-i386
archive and the amd64 image has no 32-bit subsystem. Two fixes were possible;
only one is worth doing.

**An x86 WinPE build is a dead end.** Microsoft stopped shipping 32-bit WinPE in
the WinPE add-on with the ADK for Windows 11 22H2; the last supported 32-bit
WinPE is the Windows 10 2004 add-on (10.1.19041), so it means pinning the whole
build to an unsupported kit. It also cannot boot 64-bit UEFI firmware, which is
most machines this kit will meet, and it cannot run the 64-bit payloads the kit
already ships (`Autoruns64.exe`, `Ventoy2Disk_X64.exe`, `memtest64.efi`). It
would trade one incompatible half of the catalogue for the other.

**A 64-bit build of the same tool is the fix.** CGSecurity publishes
`testdisk-7.2.win64.zip` beside the 32-bit archive. Its layout is identical
(`testdisk-7.2/testdisk_win.exe`) and every executable and DLL in it is
`IMAGE_FILE_MACHINE_AMD64` (`0x8664`), so the catalogue now pins that archive
(`sha256 e97e203c…`, 26.1 MB) and nothing else changes.

The rule that follows: an entrypoint must be built for the media's
architecture, and the runner enforces it instead of letting a matching checksum
imply it. Staging still proves the archive is the pinned one; the machine-type
check lives in `src/docskrilla/runner.py` (`pe_machine`, `host_arch`) because
only the runner knows what it is about to start.

For the i386 archive that prompted this check the state is now `incompatible`
rather than `ready`, with this detail:

    testdisk_win.exe is 32-bit i386 but this host is amd64; a Windows PE image
    can only start executables built for its own architecture

A 64-bit entrypoint such as `Autoruns64.exe` still reports `ready`, and the
state is also a refusal: `run` reports `payload incompatible: ...` without
starting the process, so a 32-bit tool can no longer look launchable on the host
and fail on the target machine.

The staging step applies the same rule while building: a declared entrypoint
whose PE machine is not the media architecture fails `stage-payloads.py`, so a
32-bit tool cannot reach the ISO at all rather than being discovered at launch.

The win64 build was then booted to be sure. Image `259f690e…` carries it, and
typing its path at the console paints the TestDisk 7.2 banner and its log-file
prompt (see the launch test below), so the encoding really was the whole
problem.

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
  no WoW64 component, so the image has no 32-bit subsystem at all. That
  archive has since been replaced by the win64 pin; these frames remain the
  record of the failure that motivated it. The same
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

* **`259f690e…` (633.6 MB) runs the 64-bit TestDisk inside the booted VM.** It
  is `4946cd7` plus the win64 pin, built with the same script, and boots legacy
  with no keypress before launching TestDisk from the console:

  ```bash
  python scripts/qemu-boot.py legacy 330 --no-keypress --iso <path> \
      --keys altf4 \
      --type 'x:\docskrillakit\payloads\testdisk\testdisk-7.2\testdisk_win.exe'
  ```

  QEMU exited 0 after 12 frames. `k01-after-altf4.png` (22,622 B) shows the
  launcher gone and `X:\Windows\System32>` under the banner, with the host line
  `minint-3iufqk9 (Windows 11, AMD64)`, `firmware: bios`, `elevated: yes` and
  `26 modules`. `typed-08.png`, `typed-12.png` and `typed-20.png` (27,408 B
  each, byte-identical) show the window title

  ```
  Administrator: X:\windows\system32\cmd.exe - startnet.cmd - x:\docskrillakit\payloads\testdisk\testdisk-7.2\testdisk_win.exe
  ```

  and, below it, TestDisk running:

  ```
  TestDisk 7.2, Data Recovery Utility, February 2024
  Christophe GRENIER <grenier@cgsecurity.org>
  https://www.cgsecurity.org
  ...
  [ Create ] Create a new log file
  ```

  It stops on that first question, which is where an operator takes over. The
  i386 archive's "not compatible with the version of Windows you're running" is
  gone, so the 64-bit pin was the whole fix. Frames:
  `work\boot\legacy-259f690e\`; log: `work\boot-run-259f.log`.

  The same image is intact on the UEFI side of `efisys_noprompt.bin`:

  ```bash
  python scripts/qemu-boot.py uefi 330 --no-keypress --iso <path>
  ```

  8 frames, QEMU exit 0. `04-t060.png` (11,828 B) is the firmware hand-off,
  `BdsDxe: loading Boot0001 "UEFI QEMU DVD-ROM QM00003" from
  PciRoot(0x0)/Pci(0x1,0x0)/Ata(Secondary,Master,0x0)`, with no "press any key"
  before it. The GUI is up at t+150 s (12,117 B) and byte-identical at t+210 s
  and t+270 s (35,576 B), reporting `Loaded 26 module(s) [all]` and
  `DocSkrillaKit 0.1.0 ready - windows host, elevated`. Swapping in the win64
  TestDisk touched neither the ISO layout nor the boot loaders, so the UEFI
  chain behaved exactly as on `73e27214…`. Frames:
  `work\boot\uefi-259f690e\`; log: `work\boot-uefi-259f.log`.

* **`e6fe15c3…` (633.9 MB) is driven through the launcher from the keyboard,
  and the save lands on the wrong volume.** The proof boot attaches the NTFS
  stick as USB storage and scripts the guided flow:

  ```bash
  python scripts/qemu-boot.py legacy 330 --no-keypress --iso <path> \
      --disk work/savedisk.img --usb-disk --steps work/steps-prove.json
  ```

  17 frames, QEMU exit 0. `tab,tab,spc` runs **Diagnose this PC** and
  `step01-diagnosed.png` shows the result — `6 pass, 2 warn, 1 fail, 2 skipped`,
  `report: X:\DocSkrillaKit\work\reports\diag-20261130-192944.html` and the
  RAM-disk hint — with no `WinError 1155` traceback, so the crash that used to
  follow a successful run is gone. `tab,tab,spc` then opens **Save report to
  disk…** (`step02-dialog.png`) and `spc` accepts the folder it opened on
  (`step03-saved.png`):

  ```
  saved: X:\windows\system32\config\systemprofile\diag-20261130-192944.json
  saved: X:\windows\system32\config\systemprofile\diag-20261130-192944.html
  ```

  That is the ramdisk's SYSTEM profile, not the stick: a byte scan of
  `work/savedisk.img` finds zero `diag-` names, ASCII or UTF-16. **The copy
  works; the target is wrong.** A console boot with `mountvol` shows the guest
  has `C:\` (the stick), `X:\` (ramdisk) and two optical letters, so the
  volume was mounted and the launcher missed it — the drive scan enumerated
  `range(3, 26)` and `range(25, 2, -1)`, and both skip **C:**, which is the
  letter WinPE gave the stick. The scan now starts at C:
  (`tests/test_gui.py`: `test_c_drive_is_a_valid_target`,
  `test_the_scan_offers_c_drive`), but the media has not been rebuilt with that
  fix, so a save that lands on the stick is still unproven.
* **The Run button does not reach a tool in this script.** Six tabs from the
  Advanced tab leave focus on **Run tool** (`step07-run-focused.png`); the
  intended `end`,`up` never selected a row (`step05-tree-focused.png` and
  `step06-selected.png` are byte-identical), so `spc` logged
  `Select a module first.` in `step08-launched.png` instead of opening a
  confirmation dialog. The console-typed launches above remain the only in-VM
  launch evidence.

## Still unproven

* **Secure Boot.** The image is unsigned; real hardware with Secure Boot on will
  refuse it until it is signed via the Microsoft UEFI CA or Secure Boot is
  disabled (`docs/SECURITY.md`).
* **Real hardware**, including network drivers: the base WinPE image has no NIC
  driver for most machines, so anything network-dependent is untested.
* **The launcher's Save dialog now runs in the VM, but not against a USB
  stick.** `launch_module`, the risk-prompt decision, the report copy and the
  detached spawn are covered by `tests/test_gui.py`, and the guided flow above
  proves the dialog opens and copies the bundle — to the ramdisk's SYSTEM
  profile, because the drive scan skipped C:. The fix is in `gui.py` and
  unit-tested, but no rebuilt image has booted with it, and no frame yet shows
  a tool launched by the Run button (the scripted selection never left the
  button, so Run logged `Select a module first.`).
* **Most payloads are still unlaunched.** TestDisk and `Autoruns64.exe` are the
  only staged tools started inside the booted VM, and only as far as their first
  prompt (TestDisk's log-file question, Autoruns' license dialog) — no scan or
  repair has been driven through. Any 32-bit payload is now reported
  `incompatible` by the runner rather than `ready`, so the media cannot quietly
  ship one again.
