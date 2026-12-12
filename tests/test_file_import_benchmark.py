"""PERF01–PERF10: фактические показатели в stdout штатной unit-regression."""
import json
import unittest

from tests.file_import_benchmark import SCENARIOS, environment, run_scenario


class FileImportBenchmarkTests(unittest.TestCase):
    def test_synthetic_benchmark(self):
        print("\nPERF_ENV " + json.dumps(environment(), sort_keys=True), flush=True)
        for case in SCENARIOS:
            with self.subTest(scenario=case.name):
                # Один метод/10 сценариев/30 измерений, не 30 независимых тестов.
                results = list(run_scenario(case, repeats=3))
                self.assertEqual(len(results), 3)
                for result in results:
                    self.assertGreater(result["median_seconds"], 0)
                    self.assertGreater(result["peak_traced_bytes"], 0)
                    print("PERF_RESULT " + json.dumps(result, sort_keys=True), flush=True)
