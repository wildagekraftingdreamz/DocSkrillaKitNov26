"""Stage catalogued payloads into a media tree.

The build copies this output to X:\\DocSkrillaKit\\payloads, one directory per
module, which is where the runner looks for them (payloads/<id>). Bundled
payloads that arrive as zip archives are extracted here: the media has no unzip
step at boot, and the runner refuses to execute an archive.

Every entry is checked against its pinned sha256 first, so a build cannot ship a
payload that was swapped after the manifest was pinned.

A declared entrypoint is then read as a PE image and must match the media
architecture (`--target-arch`): amd64 WinPE ships no WoW64, so a 32-bit tool
would otherwise stage, verify and ship, and only be refused at launch.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from docskrilla import manifest as mf  # noqa: E402
from docskrilla.runner import entrypoint_arch_problem, sha256_file  # noqa: E402


def extract_zip(archive: Path, dest: Path) -> int:
    """Extract members, refusing anything that would land outside dest."""
    root = dest.resolve()
    written = 0
    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.infolist():
            target = (dest / member.filename).resolve()
            if target != root and root not in target.parents:
                raise SystemExit(f"refusing path traversal in {archive.name}: {member.filename}")
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(member) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            written += 1
    return written


def verify_source(module: mf.Module, source: Path) -> list[str]:
    """Check the payload files against the module's pinned sha256.

    The filename is deliberately not used to pick the candidate: SourceForge
    download links end in /download and say nothing about the extension, so the
    old rule (compare the URL's suffix with the file's and only then complain)
    skipped exactly those payloads and never verified them.
    """
    if not module.sha256:
        return []
    candidates = [p for p in sorted(source.iterdir()) if p.is_file() and not p.name.startswith(".")]
    if not candidates:
        return [f"{module.id}: no payload file to verify in {source}"]
    digests = {path.name: sha256_file(path) for path in candidates}
    if module.sha256 in digests.values():
        return []
    seen = ", ".join(f"{name}={digest[:12]}" for name, digest in digests.items())
    return [f"{module.id}: no file matches the pinned sha256 ({seen})"]


def stage_module(source: Path, dest: Path) -> tuple[int, int]:
    """Copy one payload directory, replacing zip archives with their contents."""
    dest.mkdir(parents=True, exist_ok=True)
    copied = extracted = 0
    for item in sorted(source.iterdir()):
        if item.name.startswith("."):
            continue
        if item.is_dir():
            shutil.copytree(item, dest / item.name, dirs_exist_ok=True)
            copied += 1
        elif item.suffix.lower() == ".zip":
            extract_zip(item, dest)
            extracted += 1
        else:
            shutil.copy2(item, dest / item.name)
            copied += 1
    return copied, extracted


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dest", required=True, help="payloads directory inside the media tree")
    parser.add_argument("--manifest", help="path to an alternative tools.json")
    parser.add_argument("--root", help="repository root holding payloads/ (default: repo root)")
    parser.add_argument(
        "--target-arch",
        default="amd64",
        choices=["amd64", "arm64"],
        help="architecture of the media being built; declared entrypoints must match it",
    )
    args = parser.parse_args(argv)

    dest_root = Path(args.dest)
    repo = Path(args.root) if args.root else mf.repo_root()
    catalogue = mf.load_manifest(args.manifest)

    staged: list[str] = []
    problems: list[str] = []
    archives = 0
    entrypoints = 0

    for module in catalogue.modules:
        if module.kind == "builtin":
            continue
        source = repo / "payloads" / module.id
        if not source.is_dir():
            continue
        problems.extend(verify_source(module, source))
        dest = dest_root / module.id
        copied, extracted = stage_module(source, dest)
        archives += extracted
        staged.append(f"{module.id:<20} {copied} copied, {extracted} archive(s) extracted")
        if module.entrypoint:
            entry = dest / module.entrypoint
            if not entry.is_file():
                problems.append(f"{module.id}: entrypoint '{module.entrypoint}' missing after staging")
            else:
                mismatch = entrypoint_arch_problem(entry, args.target_arch)
                if mismatch:
                    problems.append(f"{module.id}: entrypoint {mismatch}")
                else:
                    entrypoints += 1

    for line in staged:
        print(f"  {line}")
    print(f"  {len(staged)} payload module(s) staged, {archives} archive(s) extracted")
    print(f"  {entrypoints} declared entrypoint(s) match the {args.target_arch} media")
    for problem in problems:
        print(f"  PROBLEM {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
