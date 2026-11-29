#!/usr/bin/env python3
"""Download, checksum and inventory third-party tool payloads.

Usage:
    python scripts/fetch-modules.py --all
    python scripts/fetch-modules.py --ids testdisk,photorec
    python scripts/fetch-modules.py --all --include-images
    python scripts/fetch-modules.py --check

Payloads land in payloads/<module-id>/ with a .provenance.json next to them.
Nothing is executed. Checksums are verified when the manifest pins one.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from docskrilla import manifest as mf  # noqa: E402

USER_AGENT = "DocSkrillaKit-fetch/0.1 (+offline toolkit builder)"
MAX_BYTES = 4 * 1024 * 1024 * 1024  # 4 GiB safety cap per payload


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ".../smartmontools-7.5.win32-setup.exe/download" ends in a verb, not a file.
GENERIC_SEGMENTS = {"download", "file", "files", "latest", "get"}


def filename_for(url: str) -> str:
    """The file name a URL implies, or '' when it only ends in a generic verb."""
    name = Path(urllib.parse.urlparse(url).path).name
    if not name or name.lower() in GENERIC_SEGMENTS or "." not in name:
        return ""
    return name


def disposition_name(response) -> str:
    header = response.headers.get("Content-Disposition") or ""
    match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', header, re.IGNORECASE)
    if not match:
        return ""
    return filename_for(match.group(1)) or Path(match.group(1)).name


def download(url: str, directory: Path) -> tuple[Path, int, str]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    total = 0
    digest = hashlib.sha256()
    directory.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(request, timeout=60) as response:
        # The redirect target (or Content-Disposition) carries the real file
        # name; the manifest URL usually ends in "/download".
        name = (
            filename_for(response.geturl())
            or disposition_name(response)
            or filename_for(url)
            or "payload.bin"
        )
        target = directory / name
        tmp = target.with_suffix(target.suffix + ".part")
        # A download *page* is not a payload. Refuse it rather than hashing HTML
        # into the manifest as if it were a binary.
        content_type = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if content_type in {"text/html", "application/xhtml+xml"}:
            raise ValueError(
                f"serves {content_type}, which is a download page, not a binary; "
                "put a direct file URL in the module's 'download' field"
            )
        with open(tmp, "wb") as handle:
            while True:
                chunk = response.read(1024 * 512)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_BYTES:
                    raise ValueError(f"payload exceeds the {MAX_BYTES // (1024**3)} GiB cap")
                digest.update(chunk)
                handle.write(chunk)
    tmp.replace(target)
    return target, total, digest.hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch DocSkrillaKit tool payloads.")
    parser.add_argument("--all", action="store_true", help="fetch every payload module")
    parser.add_argument("--ids", help="comma separated module ids")
    parser.add_argument("--category", choices=sorted(mf.CATEGORIES))
    parser.add_argument("--include-images", action="store_true", help="also fetch bootable ISO modules")
    parser.add_argument("--check", action="store_true", help="verify what is already on disk; download nothing")
    parser.add_argument("--force", action="store_true", help="re-download payloads that already exist")
    parser.add_argument("--manifest")
    args = parser.parse_args(argv)

    catalogue = mf.load_manifest(args.manifest)
    if args.ids:
        wanted = {part.strip() for part in args.ids.split(",") if part.strip()}
        modules = [m for m in catalogue.modules if m.id in wanted]
        unknown = wanted - {m.id for m in modules}
        if unknown:
            print(f"error: unknown module id(s): {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2
    else:
        modules = catalogue.by_category(args.category)

    if not (args.all or args.ids or args.category or args.check):
        parser.print_help()
        return 2

    failures = 0
    for module in modules:
        if module.kind == "builtin":
            continue
        if module.kind == "image" and not (args.include_images or args.check):
            continue
        url = module.download or module.url
        if not url:
            print(f"skip   {module.id}: no url in the manifest")
            continue
        target_dir = mf.payload_dir(module.id)
        existing = [p for p in target_dir.iterdir() if p.is_file() and p.suffix not in {".json", ".part"}] \
            if target_dir.is_dir() else []

        if args.check:
            if not existing:
                print(f"missing    {module.id}")
                failures += 1
                continue
            actual = sha256_of(existing[0])
            if not module.sha256:
                print(f"unverified {module.id}  {actual}")
            elif actual == module.sha256:
                print(f"ok         {module.id}")
            else:
                print(f"MISMATCH   {module.id}  expected {module.sha256} got {actual}")
                failures += 1
            continue

        if existing and not args.force:
            print(f"present {module.id} ({existing[0].name}); use --force to refresh")
            continue

        print(f"fetch  {module.id} [{module.distribution}] <- {url}")
        try:
            target, size, digest = download(url, target_dir)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print(f"  FAILED: {exc}", file=sys.stderr)
            failures += 1
            continue

        provenance = {
            "module": module.id,
            "distribution": module.distribution,
            "url": url,
            "file": target.name,
            "bytes": size,
            "sha256": digest,
            "pinned_sha256": module.sha256 or None,
            "fetched_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        (target_dir / ".provenance.json").write_text(json.dumps(provenance, indent=2), encoding="utf-8")
        print(f"  {size / (1024*1024):.1f} MiB  sha256={digest}")
        if module.sha256 and digest != module.sha256:
            print("  CHECKSUM MISMATCH - do not use this payload", file=sys.stderr)
            failures += 1
        elif not module.sha256:
            print("  note: unpinned payload; pin this sha256 in manifest/tools.json before a release build")

    print(f"\n{'FAILED' if failures else 'OK'}: {failures} problem(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
