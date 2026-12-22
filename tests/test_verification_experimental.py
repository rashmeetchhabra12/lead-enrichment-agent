import unittest

from benchmarks.run_verification import metrics, run
from enrichment.coverage_experimental import field_coverage
from enrichment.models import Company, Evidence, Leader
from enrichment.nli_experimental import NLIReview


class ExperimentalTests(unittest.TestCase):
    def test_empty_coverage(self):
        self.assertEqual(field_coverage(Company())["core_coverage"], 0)

    def test_founder_not_current(self):
        evidence = Evidence(source_url="https://acme.example/about", quote="Founded by Alex.")
        leader = Leader(name="Alex", role="Founder", relationship="founder", evidence=evidence)
        report = field_coverage(Company(leadership=[leader]))
        self.assertEqual(report["leadership"]["total_found"], 1)
        self.assertEqual(report["fields"]["current_leadership"]["found"], 0)

    def test_current_with_role(self):
        evidence = Evidence(source_url="https://acme.example/about", quote="Alex is CEO.")
        leader = Leader(name="Alex", role="CEO", relationship="current", evidence=evidence)
        self.assertEqual(field_coverage(Company(leadership=[leader]))["core_coverage"], 0.25)

    def test_metrics(self):
        rows = [{"expected": True, "x": True}, {"expected": True, "x": False},
                {"expected": False, "x": False}, {"expected": False, "x": True}]
        result = metrics(rows, "x")
        self.assertEqual(result["f1"], 0.5)

    def test_dataset(self):
        report = run()
        self.assertEqual(report["cases"], 36)
        self.assertEqual(sum(report["baseline"][k] for k in ("tp", "fp", "fn", "tn")), 36)

    def test_nli_score_order(self):
        class FakeModel:
            def predict(self, pairs, **kwargs):
                return [[0.2, 0.7, 0.1]] * len(pairs)
        reviewer = NLIReview.__new__(NLIReview)
        reviewer.model = FakeModel()
        reviewer.labels = {0:"contradiction", 1:"entailment", 2:"neutral"}
        self.assertAlmostEqual(reviewer.predict([("a", "b")])[0]["entailment"], 0.7)
        self.assertEqual(reviewer.predict([]), [])


if __name__ == "__main__":
    unittest.main()
