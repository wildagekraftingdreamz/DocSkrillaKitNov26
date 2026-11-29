# DocSkrillaKit

A bootable computer diagnostic and recovery toolkit: hardware and software
diagnostics, system repair, file recovery, malware triage and disk imaging — all
from one USB stick, fully offline.

DocSkrillaKit is organised like a small operating system for repair work:

* **Rescue media** — Windows PE (amd64) for Windows repairs, plus a Linux live
  image for filesystem, imaging and hardware work that PE cannot do.
* **Engine** (`src/docskrilla`) — a dependency-free Python core that runs the
  checks, resolves tools from a signed catalogue, enforces safety gates and
  writes reports. It runs on the media *and* on a normal desktop for triage.
* **Catalogue** (`manifest/tools.json`) — every tool, its licence, its command
  line and its checksum, as data. Adding a tool is a pull request to JSON, not a
  code change. Each entry also states whether the tool may ship inside the image
  (`distribution: bundle`) or must be downloaded by the builder
  (`distribution: fetch`), which direct URL to download from, and the `sha256`
  that URL has to produce.
* **Launcher** — a guided mode for non-technical users and an advanced mode with
  full tool access. Tools start in a console of their own, anything above low
  risk asks before it runs, and the report can be saved to any attached disk or
  USB volume instead of staying in the PE ramdisk.

## Current status

| Area | State |
| --- | --- |
| Diagnostic engine (11 checks: OS, CPU, RAM, storage, uptime, SMART, boot, services, registry, security, network) | working |
| JSON + self-contained HTML reports | working |
| Module catalogue + validator (26 modules, 7 categories) | working |
| Safe module runner (dry-run default, checksum gating, run records) | working |
| Payload fetcher with provenance records | working |
| Tkinter launcher (guided + advanced modes, launches tools, saves reports to a real volume) | working |
| WinPE ISO build script (Windows ADK) | written, needs ADK + embedded Python to produce media |
| Linux live ISO build script | written, needs a prepared rootfs (`vendor/linux-root`) |
| USB writer with system-disk guards | written, destructive — read the script before running it |
| Signed releases, auto-update channel, stable/beta split | planned (see `docs/ROADMAP.md`) |

Nothing here talks to a network during a scan. Nothing collects telemetry.

## Quickstart (development host)

```bash
# no dependencies; Python 3.10+
PYTHONPATH=src python -m docskrilla info
PYTHONPATH=src python -m docskrilla diag          # writes work/reports/*.json + *.html
PYTHONPATH=src python -m docskrilla modules --category repair
PYTHONPATH=src python -m docskrilla show testdisk
PYTHONPATH=src python -m docskrilla run chkdsk --param drive=D:     # dry-run
PYTHONPATH=src python -m docskrilla verify
PYTHONPATH=src python -m docskrilla gui     # exits 2 with a message when no display is available
```

On a headless box (SSH, CI, a server) the launcher refuses to start and points at
the CLI instead; set `DOCSKRILLA_HEADLESS=1` to force that path explicitly.

Or install it properly: `python -m pip install -e .` then call `docskrilla ...`.

Run the tests:

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
```

## Building the media

```powershell
# 1. Windows PE ISO (elevated shell, Windows ADK + WinPE add-on installed)
powershell -ExecutionPolicy Bypass -File scripts\build-winpe.ps1
# -> dist\DocSkrillaKit.iso

# 2. Tool payloads, checksum-verified from each module's direct 'download' URL
#    (an HTML download page is refused, never hashed as a payload)
python scripts\fetch-modules.py --all

# 3. Write to a USB stick (DESTRUCTIVE - pick the right disk number)
Get-Disk | Format-Table Number, FriendlyName, Size, BusType
powershell -ExecutionPolicy Bypass -File scripts\make-usb.ps1 -Iso dist\DocSkrillaKit.iso -DiskNumber 3
```

Linux live media: `bash scripts/build-linux-iso.sh` (requires a prepared rootfs,
see `docs/ARCHITECTURE.md`).

The ISO is assembled with `oscdimg` and the ADK's `efisys_noprompt.bin` rather
than `MakeWinPEMedia`: the latter always uses the prompting `efisys.bin`, which
stops at "Press any key to boot from CD or DVD" and, in UEFI, times out into PXE
when nobody is at the keyboard. Deleting `boot\bootfix.bin` alone does not fix
that — the UEFI prompt is inside the loader, not on the disc.

The build also stages `payloads\` into the image: `scripts/stage-payloads.py`
verifies every file against its pinned `sha256` and unpacks the archives, so the
media boots with `testdisk`, `autoruns`, `ventoy` and `memtest86+` already
extracted and reported `ready` instead of shipping zips the runner refuses.

The same step reads the PE header of every declared entrypoint and fails the
build when one is built for another machine type (`--target-arch`, `amd64` by
default, or `arm64`). amd64 WinPE ships no WoW64, so a 32-bit tool would
otherwise stage cleanly, checksum-verify and ship, and only be refused by the
runner once someone tried to start it on the media.

Before trusting the ISO, boot it in both **UEFI** and **legacy** mode.
`scripts/qemu-boot.py` does that headless with a portable QEMU and saves screen
dumps; see [`docs/TESTING.md`](docs/TESTING.md) for the setup and what the
current image is known to do.

**Secure Boot:** the built PE image is unsigned, so Secure Boot must be disabled
on the target (or the media signed via the Microsoft UEFI CA — an EV certificate
plus submission process). This is documented, not hidden, in
`docs/SECURITY.md`.

## Layout

```
src/docskrilla/        engine: platform facts, diagnostics, manifest, runner, report, CLI, GUI
manifest/tools.json    module catalogue (the source of truth for tools)
scripts/               WinPE build, USB writer, Linux ISO build, payload fetcher
tests/                 unittest suite (stdlib only)
docs/                  architecture, roadmap, security
work/                  runtime reports, logs and run records (git-ignored)
payloads/              downloaded tool payloads (git-ignored)
```

## Safety model

* Diagnostics are **read-only**.
* Module execution is **dry-run by default** on the CLI; `--execute` is required
  to run. The launcher executes on a clicked Run, and asks first for any tool
  above `risk: low`.
* Payload modules must be present and checksum-matched; unpinned payloads need
  `--allow-unverified`.
* Every invocation is recorded under `work/runs/`, with child output in
  `work/logs/`.
* Destructive tools (`bootrec`, `diskpart`, `gparted`, `testdisk`, `ventoy`) carry
  `risk: high` in the catalogue and are surfaced as such in the UI.

## Planning

Milestones, phasing and acceptance criteria are in
[`docs/ROADMAP.md`](docs/ROADMAP.md). Commercial scope, team shape and cost bands
are kept privately, outside this repository, and can be shared on request.

## Licensing

DocSkrillaKit's own code is proprietary to the project. Bundled tools keep their
own licences (GPL, MIT, Apache-2.0, freeware, commercial EULAs) and are not
re-licensed here; several cannot be redistributed inside a paid image without a
commercial licence. Run the licence audit described in Phase 0 of
[`docs/ROADMAP.md`](docs/ROADMAP.md) before shipping, and get legal review for the
redistributed freeware entries.
