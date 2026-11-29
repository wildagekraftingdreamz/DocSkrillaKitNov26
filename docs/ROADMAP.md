# DocSkrillaKit — Roadmap

Weeks are elapsed calendar weeks for the team in `docs/ESTIMATE.md`. Phases 2–5
overlap; the critical path is Phase 1 → Phase 3 → Phase 6.

## Phase 0 — Foundations (weeks 1–2)

**Goal:** decisions locked, legal exposure understood before code.

- Tool licence audit: which tools may be redistributed in a free image, which in a
  paid image, which must be fetched by the end user.
- Secure Boot strategy chosen (documented "disable Secure Boot" vs UEFI CA signing).
- Repo, CI skeleton, issue templates, versioning scheme (`YY.MM.patch`).
- Threat model signed off (`docs/SECURITY.md`).

**Exit:** written licence matrix; go/no-go on distribution model.

## Phase 1 — Boot media (weeks 2–6)

- WinPE 11 amd64 build: `copype`, package set (PowerShell, WMI, DISM, NetFx,
  Scripting), embedded Python, `startnet.cmd` launcher handoff.
- Linux live image: Debian rootfs, GRUB, UEFI + legacy, Tk session, ext4/btrfs
  tooling.
- USB writer with system-disk guards; Ventoy-compatible layout.
- Boot matrix: UEFI/legacy × NTFS/FAT32 × 4 vendor machines.

**Exit:** both ISOs boot to the launcher on all four reference machines, UEFI and
legacy; media boots with Secure Boot disabled; no missing driver on storage.

## Phase 2 — Catalogue and tool integration (weeks 4–9)

- 26 starter modules (already coded) grow to ~60: hardware, Windows repair,
  imaging, data recovery, malware, encryption, network.
- Payload fetcher + provenance records + checksum pinning in CI.
- Per-tool smoke scripts: launch, confirm version string, capture screenshot for
  the release notes.

**Exit:** `docskrilla verify` reports 100 % ready on a clean build; every module
launches on the media it claims to support.

## Phase 3 — Engine and reports (weeks 5–9)

- Diagnostics beyond v0.1: SMART self-test scheduling, event log triage, pending
  update detection, driver inventory, battery/thermal where available.
- Report formats: HTML, JSON, and a technician-friendly PDF/print view.
- Localisation scaffolding (`en` first, then `de`, `es`, `fr`, `pt-BR`).
- Machine-readable report schema frozen at v1 with a migration path.

**Exit:** scan on a machine with a failing disk produces correct FAIL/WARN with no
false OK; report readable by a non-technical user in under a minute.

## Phase 4 — Launcher UI (weeks 6–11)

- Guided mode: symptom → read-only scan → ranked next steps → one-click tool.
- Advanced mode: search, filters, risk badges, licence/version, run history.
- Accessibility: keyboard-only navigation, 200 % scaling on 1366×768 panels,
  high-contrast theme.
- Optional PIN gate for shared-shop machines.

**Exit:** usability test with 5 non-technical users: 4/5 complete "diagnose and
explain what is wrong" unaided.

## Phase 5 — Security hardening (weeks 8–11)

- Release signing: engine + payload hashes in a signed manifest; optional code
  signing for the launcher.
- Encrypted workspace option (VeraCrypt container) for logs/recovered data.
- Update channel: signed manifest fetch, staged rollout, offline `.dskp` patch
  bundle for air-gapped shops.
- Secret hygiene: no telemetry, no phone-home, verified with a network capture.

**Exit:** tampered payload is refused with a clear message; capture shows zero
outbound traffic during a full scan.

## Phase 6 — Test matrix and release (weeks 10–15)

- Hardware: 4 vendors × 3 chipset generations, NVMe/SATA/RAID-on, 2 failing disks.
- Filesystems: NTFS (incl. BitLocker), FAT32, exFAT, ext4, btrfs, xfs, HFS+ read.
- Virtual: Hyper-V Gen1/Gen2, VMware, VirtualBox.
- Docs: technician handbook, quick-start card, recovery playbooks.
- Release: `1.0.0`, checksums published, known-issues list.

**Exit:** 100 % of P1/P2 test cases pass; no P1 open; rollback path documented.

## Phase 7 — Post-1.0 (ongoing)

- Monthly tool refresh; quarterly media rebuild; CVE watch on bundled tools.
- Modular `.dskp` packages so shops can add a tool without a full rebuild.
- Optional remote-assist mode (explicit opt-in, user-initiated session) — **not**
  in 1.0 scope.
