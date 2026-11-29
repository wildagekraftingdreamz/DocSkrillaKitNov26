# DocSkrillaKit — Security

## 1. Threat model

A rescue toolkit runs with full control over a machine that may already be
compromised, and it carries third-party binaries. The realistic threats are:

| Threat | Affected asset | Control |
| --- | --- | --- |
| Tampered ISO or payload (supply chain, mirror compromise) | every tool | pinned `sha256` per payload; signed manifest; `docskrilla verify` gate |
| Malicious/rogue tool in the catalogue | user data | catalogue review, licence + upstream URL recorded, no auto-added modules |
| Infected host attacking the toolkit | logs, recovered data | media is read-only when booted; nothing auto-executes from the target disk |
| Data leak from reports | customer privacy | reports are local files; no network code in a scan path |
| Stolen USB with recovered data | customer data | optional encrypted workspace (VeraCrypt container) |
| Unauthorised use in a shared shop | tooling abuse | optional launcher PIN; per-operator run records |

Explicitly **not** defended: physical attackers with the stick in hand and no
encryption enabled, firmware/UEFI implants, and anything requiring the user to
disable Secure Boot against policy.

## 2. Release integrity

1. `manifest/tools.json` pins `sha256` for every payload in a release build.
2. `scripts/fetch-modules.py` writes `.provenance.json` (URL, bytes, hash, time).
3. `docskrilla verify` must report `100 % ready` before media is built.
4. The manifest and the ISO hash are published with each release; the ISO is
   signed (`gpg --detach-sign`) and the public key fingerprint is published
   out-of-band.
5. The runner refuses mismatched payloads unconditionally, and unpinned payloads
   unless `--allow-unverified` is passed. That flag is for development only.

## 3. Runtime safety

* Diagnostics are read-only; no check writes to the target disk.
* Module execution is dry-run by default; destructive tools are `risk: high` and
  listed with a warning in both UI modes.
* Child processes run with inherited privileges — DocSkrillaKit never elevates on
  its own. The user is already elevated (or not) when the launcher starts.
* Run records contain argv, exit code, duration and log path. They are written
  locally under `work/runs/` and never transmitted.
* No shell interpolation: `argv` lists are executed directly (`subprocess.run`
  with a list, no `shell=True`), so a path with spaces or `&` cannot inject.

## 4. Privacy

* **No telemetry, no analytics, no phone-home.** The only network call in the
  engine is a 2-second TCP reachability probe to `1.1.1.1:53`, and its result is
  reported locally.
* Reports contain hardware identifiers (hostname, CPU model, volume labels).
  Treat them as customer data: the guided mode states this on the report.
* Payload fetching is a build-time step on a trusted machine, not something the
  rescue media does.

## 5. Encryption and authentication

| Need | Mechanism |
| --- | --- |
| Encrypt recovered data / logs on the stick | VeraCrypt container (AES-256, module `veracrypt`) |
| BitLocker volumes | `manage-bde -unlock` with recovery key (module `bitlocker`) |
| LUKS volumes | `cryptsetup luksOpen` in the Linux live session |
| Restrict launcher use | optional PIN gate (PBKDF2-HMAC-SHA256, 600k iterations, salted, stored only on the media) |
| Verify who did what | per-run records include the OS user and timestamp |

The PIN gate is a speed bump for a shared workbench, **not** a defence against
someone who can mount the USB on another machine. Never store customer data on
unencrypted media.

## 6. Secure Boot

The built WinPE image is unsigned. On a machine with Secure Boot enabled it will
not boot until either:

1. Secure Boot is disabled in firmware (documented, with screenshots, in the
   technician handbook), or
2. the boot manager is signed through the Microsoft UEFI CA — requires an EV
   code-signing certificate, an identity-validation review and re-signing on
   every binary change.

Linux media can chain through `shim` with a project-controlled key, enrolled
manually by the user. Neither option is bundled by default; the estimate carries
this as a costed option.

## 7. Supply chain

* Payload URLs are pinned to vendor download pages in the catalogue; the fetcher
  records what it actually received.
* CI rebuilds the payload set weekly and fails on any hash drift for pinned tools.
* Bundled tools are tracked for CVEs; anything unpatched for >30 days is disabled
  in the catalogue rather than shipped silently.
* Dependencies: the engine and its tests are stdlib-only. The build scripts use
  PowerShell, xorriso, mksquashfs and the Windows ADK.

## 8. Reporting a vulnerability

Report to the project maintainer privately (email listed in the release notes).
Include the toolkit version, media hash, steps to reproduce and impact. Aim for
acknowledgement within 72 hours and a fix or mitigation within 14 days for
high-severity issues. Do not open a public issue for a payload-integrity bypass.
