"""Manifest loading, validation and command resolution."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from docskrilla import manifest as mf


class BundledManifestTest(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest = mf.load_manifest()

    def test_bundled_manifest_is_valid(self) -> None:
        data = json.loads(mf.default_manifest_path().read_text(encoding="utf-8"))
        self.assertEqual(mf.validate(data), [])

    def test_licence_based_distribution_is_consistent(self) -> None:
        for module in self.manifest.modules:
            self.assertIn(module.distribution, mf.DISTRIBUTIONS, module.id)
            if module.kind == "builtin":
                self.assertEqual(module.distribution, "builtin", module.id)
            else:
                # freeware / EULA tools must never be marked redistributable
                licence = module.license.lower()
                restrictive = any(
                    tag in licence for tag in ("freeware", "eula", "npsl")
                )
                if restrictive:
                    self.assertEqual(module.distribution, "fetch", module.id)

    def test_pinned_modules_have_direct_downloads(self) -> None:
        for module in self.manifest.modules:
            if module.sha256:
                self.assertTrue(module.download.startswith("https://"), module.id)
                self.assertEqual(len(module.sha256), 64, module.id)

    def test_every_category_has_at_least_one_module(self) -> None:
        present = set(self.manifest.categories_present())
        self.assertEqual(present, set(mf.CATEGORIES))

    def test_ids_are_unique_and_kebab_case(self) -> None:
        ids = [m.id for m in self.manifest.modules]
        self.assertEqual(len(ids), len(set(ids)))
        for module_id in ids:
            self.assertRegex(module_id, mf.ID_PATTERN)

    def test_builtin_modules_resolve_to_a_command(self) -> None:
        for module in self.manifest.modules:
            if module.kind != "builtin":
                continue
            placeholders = {name: f"<{name}>" for name in module.params}
            argv, missing = module.argv_for("windows", placeholders)
            self.assertTrue(argv, f"{module.id} has no windows command")
            self.assertFalse(missing, f"{module.id} left placeholders unresolved: {missing}")
            for token in argv:
                self.assertNotIn("{", token, f"{module.id} has an undeclared placeholder in {token}")

    def test_archived_payloads_declare_an_entrypoint(self) -> None:
        # These four ship as zip archives; without an entrypoint the extracted
        # media would still be unable to launch them.
        for module_id in ("testdisk", "autoruns", "ventoy"):
            module = self.manifest.get(module_id)
            self.assertTrue(module.entrypoint, f"{module_id} has no entrypoint")
            self.assertFalse(module.entrypoint.startswith(("/", "\\")), module_id)

    def test_lookup_and_category_filter(self) -> None:
        self.assertIsNotNone(self.manifest.get("testdisk"))
        self.assertIsNone(self.manifest.get("does-not-exist"))
        repair = self.manifest.by_category("repair")
        self.assertTrue(repair)
        self.assertTrue(all(m.category == "repair" for m in repair))

    def test_platform_filter_drops_foreign_modules(self) -> None:
        linux = self.manifest.by_category(platform_key="linux")
        self.assertTrue(all("linux" in m.platforms for m in linux))
        self.assertNotIn("chkdsk", [m.id for m in linux])


class ValidationTest(unittest.TestCase):
    def _base(self) -> dict:
        return {
            "schema": 1,
            "toolkit": {"name": "x"},
            "modules": [
                {
                    "id": "sample-mod",
                    "name": "Sample",
                    "category": "diagnostics",
                    "description": "d",
                    "kind": "builtin",
                    "platforms": ["windows"],
                    "distribution": "builtin",
                    "run": {"windows": ["cmd"]},
                }
            ],
        }

    def test_valid_minimal_manifest(self) -> None:
        self.assertEqual(mf.validate(self._base()), [])

    def test_duplicate_ids_rejected(self) -> None:
        data = self._base()
        data["modules"].append(dict(data["modules"][0]))
        self.assertTrue(any("duplicate id" in e for e in mf.validate(data)))

    def test_builtin_without_run_rejected(self) -> None:
        data = self._base()
        del data["modules"][0]["run"]
        self.assertTrue(any("run" in e for e in mf.validate(data)))

    def test_bad_sha256_rejected(self) -> None:
        data = self._base()
        data["modules"][0]["sha256"] = "abc"
        self.assertTrue(any("sha256" in e for e in mf.validate(data)))

    def test_unknown_category_rejected(self) -> None:
        data = self._base()
        data["modules"][0]["category"] = "magic"
        self.assertTrue(any("category" in e for e in mf.validate(data)))

    def test_missing_distribution_rejected(self) -> None:
        data = self._base()
        del data["modules"][0]["distribution"]
        self.assertTrue(any("distribution" in e for e in mf.validate(data)))

    def test_builtin_must_use_builtin_distribution(self) -> None:
        data = self._base()
        data["modules"][0]["distribution"] = "bundle"
        self.assertTrue(any("distribution 'builtin'" in e for e in mf.validate(data)))

    def test_payload_may_not_claim_builtin_distribution(self) -> None:
        data = self._base()
        data["modules"][0].update(
            {"kind": "payload", "platforms": ["windows"], "run": {"windows": ["x"]}}
        )
        data["modules"][0]["distribution"] = "builtin"
        self.assertTrue(any("only builtin modules" in e for e in mf.validate(data)))

    def test_entrypoint_must_stay_inside_the_payload_directory(self) -> None:
        for bad in ("../escape.exe", "/abs.exe", "C:\\abs.exe", "dir//x.exe"):
            data = self._base()
            data["modules"][0].update(
                {"kind": "payload", "distribution": "bundle", "entrypoint": bad,
                 "platforms": ["windows"], "run": {"windows": ["x"]}}
            )
            self.assertTrue(
                any("entrypoint" in e for e in mf.validate(data)), f"{bad} was accepted"
            )

    def test_entrypoint_rejected_on_builtin(self) -> None:
        data = self._base()
        data["modules"][0]["entrypoint"] = "x.exe"
        self.assertTrue(any("builtin modules have no payload" in e for e in mf.validate(data)))

    def test_empty_modules_rejected(self) -> None:
        data = self._base()
        data["modules"] = []
        self.assertIn("'modules' must be a non-empty array", mf.validate(data))

    def test_load_rejects_invalid_file(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text('{"schema": "one"}', encoding="utf-8")
            with self.assertRaises(ValueError):
                mf.load_manifest(path)


class ArgvResolutionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest = mf.load_manifest()

    def test_parameter_substitution(self) -> None:
        module = self.manifest.get("chkdsk")
        argv, missing = module.argv_for("windows", {"drive": "D:"})
        self.assertEqual(argv, ["chkdsk", "D:", "/scan"])
        self.assertEqual(missing, [])

    def test_missing_parameter_is_reported(self) -> None:
        module = self.manifest.get("chkdsk")
        argv, missing = module.argv_for("windows", {})
        self.assertEqual(missing, ["drive"])
        self.assertIn("{drive}", argv)

    def test_no_mapping_for_unlisted_platform(self) -> None:
        module = self.manifest.get("chkdsk")
        argv, missing = module.argv_for("linux")
        self.assertIsNone(argv)
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
