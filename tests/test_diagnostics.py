"""Diagnostic checks: shape, status values and graceful degradation."""

from __future__ import annotations

import unittest

from docskrilla import diagnostics as diag


class CheckRunnerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.results = diag.run_all(only=["os", "cpu", "memory", "storage", "uptime", "registry", "services"])

    def test_results_have_valid_status_and_ids(self) -> None:
        self.assertTrue(self.results)
        ids = [r.id for r in self.results]
        self.assertEqual(len(ids), len(set(ids)))
        for result in self.results:
            self.assertIn(result.status, diag.STATUSES, result.id)
            self.assertTrue(result.title)
            self.assertTrue(result.summary)

    def test_only_filter_is_respected(self) -> None:
        self.assertEqual({r.id for r in self.results}, {"os", "cpu", "memory", "storage", "uptime", "registry", "services"})

    def test_unknown_check_id_raises(self) -> None:
        with self.assertRaises(ValueError):
            diag.run_all(only=["telepathy"])

    def test_skip_filter_is_respected(self) -> None:
        results = diag.run_all(only=["os", "cpu"], skip=["cpu"])
        self.assertEqual([r.id for r in results], ["os"])

    def test_host_facts_are_sane(self) -> None:
        memory = diag.pi.memory_bytes()
        self.assertIsNotNone(memory[0])
        self.assertGreater(memory[0], 0)
        self.assertGreaterEqual(len(diag.pi.volumes()), 1)
        self.assertGreaterEqual(diag.pi.os.cpu_count() or 0, 1)

    def test_summary_counts_add_up(self) -> None:
        summary = diag.summarise(self.results)
        self.assertEqual(sum(summary["counts"].values()), len(self.results))
        self.assertIn(summary["worst"], diag.STATUSES)

    def test_summary_worst_is_fail_when_a_check_fails(self) -> None:
        results = [
            diag.CheckResult("a", "A", diag.OK, "fine"),
            diag.CheckResult("b", "B", diag.FAIL, "broken"),
        ]
        self.assertEqual(diag.summarise(results)["worst"], diag.FAIL)

    def test_a_crashing_check_is_downgraded_to_skip(self) -> None:
        def explode() -> diag.CheckResult:
            raise RuntimeError("boom")

        diag.CHECKS["explode"] = explode
        try:
            results = diag.run_all(only=["explode"])
        finally:
            del diag.CHECKS["explode"]
        self.assertEqual(results[0].status, diag.SKIP)
        self.assertIn("boom", results[0].summary)


if __name__ == "__main__":
    unittest.main()
