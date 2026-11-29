"""Module catalogue: loading, validation and lookup.

The catalogue is data, not code. Every third-party tool is described here so a
build can be reproduced, audited and updated without touching the engine.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,48}$")

CATEGORIES = {
    "diagnostics": "Hardware and software diagnostics",
    "repair": "System repair and recovery",
    "recovery": "Data and file recovery",
    "security": "Malware removal, encryption and hardening",
    "storage": "Partitioning, imaging and disk cloning",
    "network": "Connectivity tools",
    "utilities": "Shells, file managers and boot helpers",
}

KINDS = {"builtin", "payload", "image"}
PLATFORMS = {"windows", "linux", "darwin"}
RISK_LEVELS = {"low", "medium", "high"}
# bundle: the licence allows shipping it inside the image.
# fetch:  the builder or user must download it; we may not redistribute it.
# builtin: ships with the OS / WinPE, nothing to bundle.
DISTRIBUTIONS = {"bundle", "fetch", "builtin"}
REQUIRED_FIELDS = ("id", "name", "category", "description", "kind", "platforms", "distribution")


def repo_root() -> Path:
    """Repository root (two levels above this module: src/docskrilla/..)."""
    return Path(__file__).resolve().parents[2]


def default_manifest_path() -> Path:
    return repo_root() / "manifest" / "tools.json"


def payload_dir(module_id: str, root: Path | None = None) -> Path:
    return (root or repo_root()) / "payloads" / module_id


@dataclass
class Module:
    id: str
    name: str
    category: str
    description: str
    kind: str
    platforms: list[str]
    run: dict = field(default_factory=dict)
    params: list[str] = field(default_factory=list)
    url: str = ""
    download: str = ""
    distribution: str = "fetch"
    license: str = ""
    version: str = ""
    sha256: str = ""
    # The payload's main file inside its directory, once an archive has been
    # extracted into the media (e.g. "testdisk-7.2/testdisk_win.exe"). For an
    # image module this is the boot image rather than an executable.
    entrypoint: str = ""
    pin_source: str = ""
    size_mb: float | None = None
    risk: str = "low"
    tags: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict) -> "Module":
        return cls(
            id=data["id"],
            name=data["name"],
            category=data["category"],
            description=data.get("description", ""),
            kind=data["kind"],
            platforms=list(data.get("platforms", [])),
            run=dict(data.get("run", {}) or {}),
            params=list(data.get("params", []) or []),
            url=data.get("url", "") or "",
            download=data.get("download", "") or "",
            distribution=data.get("distribution", "") or "",
            license=data.get("license", "") or "",
            pin_source=data.get("pin_source", "") or "",
            version=data.get("version", "") or "",
            sha256=(data.get("sha256", "") or "").lower(),
            entrypoint=(data.get("entrypoint", "") or ""),
            size_mb=data.get("size_mb"),
            risk=data.get("risk", "low"),
            tags=list(data.get("tags", []) or []),
        )

    def supported_on(self, platform_key: str) -> bool:
        return platform_key in self.platforms

    def argv_for(self, platform_key: str, params: dict[str, str] | None = None) -> tuple[list[str] | None, list[str]]:
        """Resolve the command for a platform.

        Returns (argv, missing_params). argv is None when the platform has no
        command mapping (live-image modules, for example).
        """
        raw = self.run.get(platform_key) or self.run.get("default")
        if not raw:
            return None, []
        params = params or {}
        argv: list[str] = []
        missing: list[str] = []
        for token in raw:
            resolved = token
            for key in self.params:
                placeholder = "{" + key + "}"
                if placeholder in resolved:
                    value = params.get(key)
                    if value is None:
                        missing.append(key)
                    else:
                        resolved = resolved.replace(placeholder, value)
            argv.append(resolved)
        return argv, sorted(set(missing))


@dataclass
class Manifest:
    schema: int
    toolkit: dict
    modules: list[Module]
    path: Path

    def get(self, module_id: str) -> Module | None:
        for module in self.modules:
            if module.id == module_id:
                return module
        return None

    def by_category(self, category: str | None = None, platform_key: str | None = None) -> list[Module]:
        selected = self.modules
        if category:
            selected = [m for m in selected if m.category == category]
        if platform_key:
            selected = [m for m in selected if m.supported_on(platform_key)]
        return sorted(selected, key=lambda m: (m.category, m.name.lower()))

    def categories_present(self) -> list[str]:
        return sorted({m.category for m in self.modules})


def validate(data: dict) -> list[str]:
    """Return a list of human-readable problems; empty means valid."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["manifest root must be a JSON object"]
    if not isinstance(data.get("schema"), int):
        errors.append("'schema' must be an integer")
    if not isinstance(data.get("toolkit"), dict):
        errors.append("'toolkit' must be an object")
    modules = data.get("modules")
    if not isinstance(modules, list) or not modules:
        return errors + ["'modules' must be a non-empty array"]

    seen: set[str] = set()
    for index, entry in enumerate(modules):
        where = f"modules[{index}]"
        if not isinstance(entry, dict):
            errors.append(f"{where}: must be an object")
            continue
        for field_name in REQUIRED_FIELDS:
            if field_name not in entry:
                errors.append(f"{where}: missing '{field_name}'")
        module_id = entry.get("id")
        if isinstance(module_id, str):
            where = f"modules[{index}] ({module_id})"
            if not ID_PATTERN.match(module_id):
                errors.append(f"{where}: id must be lowercase kebab-case")
            if module_id in seen:
                errors.append(f"{where}: duplicate id")
            seen.add(module_id)
        if entry.get("category") not in CATEGORIES:
            errors.append(f"{where}: unknown category {entry.get('category')!r}")
        if entry.get("kind") not in KINDS:
            errors.append(f"{where}: unknown kind {entry.get('kind')!r}")
        platforms = entry.get("platforms")
        if not isinstance(platforms, list) or not platforms:
            errors.append(f"{where}: 'platforms' must be a non-empty array")
        else:
            for platform_key in platforms:
                if platform_key not in PLATFORMS:
                    errors.append(f"{where}: unknown platform {platform_key!r}")
        run = entry.get("run")
        if run is not None and not isinstance(run, dict):
            errors.append(f"{where}: 'run' must be an object")
        if entry.get("kind") == "builtin" and not entry.get("run"):
            errors.append(f"{where}: builtin modules need a 'run' command mapping")
        sha = entry.get("sha256")
        if sha and (not isinstance(sha, str) or len(sha) != 64):
            errors.append(f"{where}: 'sha256' must be 64 hex characters when present")
        entrypoint = entry.get("entrypoint")
        if entrypoint is not None:
            if not isinstance(entrypoint, str) or not entrypoint.strip():
                errors.append(f"{where}: 'entrypoint' must be a non-empty string when present")
            else:
                parts = entrypoint.replace("\\", "/").split("/")
                if (
                    entrypoint.startswith(("/", "\\"))
                    or ":" in entrypoint
                    or any(part in ("", ".", "..") for part in parts)
                ):
                    errors.append(
                        f"{where}: 'entrypoint' must be a relative path inside the payload directory"
                    )
                elif entry.get("kind") == "builtin":
                    errors.append(f"{where}: builtin modules have no payload directory to point at")
        distribution = entry.get("distribution")
        if distribution not in DISTRIBUTIONS:
            errors.append(f"{where}: 'distribution' must be one of {sorted(DISTRIBUTIONS)}")
        elif entry.get("kind") == "builtin" and distribution != "builtin":
            errors.append(f"{where}: builtin modules must have distribution 'builtin'")
        elif entry.get("kind") != "builtin" and distribution == "builtin":
            errors.append(f"{where}: only builtin modules may use distribution 'builtin'")
        download = entry.get("download")
        if download and not str(download).startswith(("http://", "https://")):
            errors.append(f"{where}: 'download' must be an http(s) URL when present")
        if entry.get("risk") and entry["risk"] not in RISK_LEVELS:
            errors.append(f"{where}: unknown risk {entry['risk']!r}")
    return errors


def load_manifest(path: Path | str | None = None) -> Manifest:
    target = Path(path) if path else default_manifest_path()
    with open(target, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    errors = validate(data)
    if errors:
        raise ValueError("invalid manifest:\n  " + "\n  ".join(errors))
    return Manifest(
        schema=int(data["schema"]),
        toolkit=dict(data["toolkit"]),
        modules=[Module.from_dict(entry) for entry in data["modules"]],
        path=target,
    )
