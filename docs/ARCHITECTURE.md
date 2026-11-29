# DocSkrillaKit — Architecture

## 1. Layers

```
┌──────────────────────────────────────────────────────────────────┐
│  Boot layer        WinPE 11 amd64            Debian live amd64    │
│                    (wpeinit → startnet.cmd)  (GRUB → systemd)     │
├──────────────────────────────────────────────────────────────────┤
│  Runtime layer     embedded Python 3.13 + Tk        system Python │
├──────────────────────────────────────────────────────────────────┤
│  Engine            diagnostics · manifest · runner · report       │
│  (src/docskrilla)  platform_info · cli · gui                      │
├──────────────────────────────────────────────────────────────────┤
│  Catalogue         manifest/tools.json  ──►  payloads/<id>/       │
├──────────────────────────────────────────────────────────────────┤
│  Tool layer        builtin (sfc, chkdsk, manage-bde, ddrescue)    │
│                    payload (testdisk, clamav, veracrypt, …)       │
│                    image   (memtest86+, clonezilla, gparted)      │
└──────────────────────────────────────────────────────────────────┘
```

Two media, one engine. Windows PE cannot repair ext4 and cannot image a dying
drive as safely as `ddrescue`; Linux cannot run `sfc`, `dism` or `bootrec`.
Shipping both and sharing the engine is the only honest way to cover the matrix.

## 2. Why Windows PE + a Linux live image

| Need | PE | Linux live |
| --- | --- | --- |
| `sfc`, `dism`, `bootrec`, `manage-bde`, registry hive access | yes | no |
| ext4/btrfs/xfs repair, `fsck` | no | yes |
| `ddrescue` with mapfile, bad-sector imaging | awkward | yes |
| Secure Boot chain (signed primary) | signable (EV + UEFI CA) | signable (shim) |
| Tkinter GUI on the media | needs embedded Python bundled | native |

## 3. Engine modules

* `platform_info` — OS family, CPU model/cores, memory, uptime, firmware mode,
  volumes, elevation. All stdlib; each probe degrades to `None` rather than
  raising, because it must work inside a stripped PE where `wmic` may be absent.
* `diagnostics` — eleven read-only checks returning `CheckResult(id, title,
  status, summary, details)` with statuses `ok|warn|fail|skip`. A check that
  raises is downgraded to `skip` with the exception text: a broken probe never
  aborts a scan.
* `manifest` — validates and loads the catalogue. Validation is structural:
  kebab-case unique ids, known category/kind/platform, `sha256` length,
  `distribution` present and consistent with `kind`, and `run` required for
  `builtin` modules.
* `runner` — resolves `run[platform]` (falling back to `run.default`), substitutes
  `{param}` placeholders, gates on payload presence/checksum, writes a JSON run
  record per invocation and streams child output to `work/logs/`.
* `report` — one JSON artefact (schema 1) plus a single-file HTML view with inline
  CSS, no external assets, everything HTML-escaped.
* `cli` — `info`, `modules`, `show`, `diag`, `run`, `verify`, `report`, `gui`.
* `gui` — Tkinter launcher: **Guided** tab (one button to diagnose, plain-language
  fix guides, opens the HTML report) and **Advanced** tab (module table with
  kind/risk/licence/state, dry-run, payload verification).

## 4. Module model

```json
{
  "id": "chkdsk",
  "name": "CHKDSK surface scan",
  "category": "repair",
  "kind": "builtin",
  "distribution": "builtin",
  "platforms": ["windows"],
  "params": ["drive"],
  "run": { "windows": ["chkdsk", "{drive}", "/scan"] },
  "risk": "medium",
  "license": "Windows component"
}
```

* `kind: builtin` — a binary already on the media; `runner` checks `PATH`.
* `kind: payload` — downloaded into `payloads/<id>/`; `argv[0]` is replaced with
  the resolved payload path so the on-disk copy always wins over `PATH`.
* `kind: image` — a bootable ISO/IMG entry (MemTest86+, Clonezilla, GParted);
  launched via the boot menu, not from the shell, so it has no `run` mapping.

### Distribution, download and pins

* `distribution` — what we may do with the tool, driven by its licence:
  * `bundle` — permissive (GPL, MIT, Apache-2.0): may be shipped inside the image.
  * `fetch` — freeware, Sysinternals EULA, NPSL, Windows components: the builder
    downloads it and the project never redistributes it.
  * `builtin` — already on the media; nothing to fetch.
  The validator enforces the pairing: a `builtin` module cannot claim `bundle`, and
  a payload cannot claim `builtin`. Redistributing a `fetch` tool in a paid image
  needs a commercial licence first (`docs/SECURITY.md`, ROADMAP Phase 0).
* `download` — the **direct file** URL used by the fetcher. `url` stays the
  human-facing landing page. The fetcher refuses a response whose content type is
  `text/html`, so a download page can never be hashed as if it were a binary.
* `version` — the release the `download` URL points at.
* `sha256` + `pin_source` — the digest the downloaded file must produce, and how
  that digest was established. Anything carrying a `sha256` must use a
  **version-pinned** URL: `.../latest/download` re-points on every upstream
  release, which would silently invalidate the pin.
* Archive payloads (`zip`, `msi`, `iso`, …) cannot be executed directly: `verify`
  reports them as `archived` and `runner` refuses them with an actionable note
  until extraction (or a declared entrypoint) exists.

`risk` drives UI treatment only; it never silently blocks a tool, because a
technician must be able to run `testdisk` on purpose.

## 5. Safety model

1. Diagnostics are read-only.
2. `run` is a dry-run unless `--execute`. The launcher is the deliberate
   exception: a click on Run executes, and anything above `risk: low` has to be
   confirmed first with its command shown, because there is no `--execute` to
   type on the rescue media.
3. Payload modules need a present, checksum-matching payload. Unpinned payloads
   require `--allow-unverified`; mismatches are always refused.
4. Placeholders must be supplied — a missing `{drive}` aborts instead of running
   `chkdsk` against nothing.
5. Every invocation is logged with argv, exit code, duration and log path.
6. Advisory ordering in the guided mode: **image before repair**, because
   `chkdsk /f` and `testdisk` write to media that may be failing.

## 6. Build pipeline

```
manifest/tools.json ──► fetch-modules.py ──► payloads/<id>/ + .provenance.json
        │                                             │
        │                                             ▼
        │                                     docskrilla verify  (sha256 gate)
        ▼
build-winpe.ps1 ──► copype ──► mount boot.wim ──► stage src/manifest/python
        │                              │
        │                              └─► startnet.cmd (wpeinit → launcher)
        ▼
dist/DocSkrillaKit.iso ──► make-usb.ps1 (guard: not system/boot disk)
                       └─► make-winpemedia /USB (alternative)
```

Linux: `build-linux-iso.sh` squashfs-es the prepared rootfs, writes a hybrid
GRUB ISO with UEFI + legacy El Torito entries.

A release is: manifests pinned to `sha256`, engine version bumped, media built,
checksums published, ISO signed.

## 7. Decisions and trade-offs

| Decision | Why | Cost |
| --- | --- | --- |
| Python (stdlib only) for the engine | runs on both media unchanged, no packaging ecosystem inside PE, easy for contributors | needs the embeddable runtime ~15 MB on PE |
| Manifest-driven tools | tool updates without rebuilding the engine; auditable licences/checksums | catalogue must be maintained |
| Dry-run default | a rescue tool that runs `bootrec` on a click is a liability | one extra flag for power users |
| Tkinter UI | ships with Python, no bundled Qt/Electron on media | plainer look than a web UI |
| Both PE and Linux media | neither alone covers Windows + ext4 + imaging | two build pipelines, ~2× media QA |
| No auto-update inside the engine | write-once media should be immutable; updates mean re-imaging | update flow is a rebuild, not a background task |

## 8. Known limits

* **macOS is a target for the engine, not for boot media.** Apple's licence does
  not permit redistributing bootable macOS images, so Intel/Apple Silicon Macs are
  supported by running the engine from a normal macOS install (or a supported
  external installer the user creates themselves), not from DocSkrillaKit media.
* **Secure Boot** blocks unsigned PE unless disabled or signed via the Microsoft
  UEFI CA (EV certificate + submission).
* **Firmware/BIOS flashing is out of scope** — model-specific and brick-risk.
* Single-file Windows tools are wrapped one per directory; there is no general
  "portable app" sandbox yet.
