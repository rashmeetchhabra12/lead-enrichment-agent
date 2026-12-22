"""Offline claim-level benchmark; optional local NLI comparison.
Run from repo root: python -m benchmarks.run_verification
"""
import argparse
import json
from pathlib import Path
from time import perf_counter

from enrichment.evidence import check_claim
from enrichment.models import CompanyIdentity, Evidence

CASES = Path(__file__).with_name("verification_cases.json")


def metrics(rows, key):
    tp = sum(r["expected"] and r[key] for r in rows)
    fp = sum(not r["expected"] and r[key] for r in rows)
    fn = sum(r["expected"] and not r[key] for r in rows)
    tn = sum(not r["expected"] and not r[key] for r in rows)
    precision = tp / (tp + fp) if tp + fp else 0
    recall = tp / (tp + fn) if tp + fn else 0
    return dict(tp=tp, fp=fp, fn=fn, tn=tn, precision=round(precision, 4),
                recall=round(recall, 4), f1=round(2*precision*recall/(precision+recall), 4)
                if precision+recall else 0,
                accuracy=round((tp+tn)/len(rows), 4))


def run(use_nli=False, threshold=0.8):
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    identity = CompanyIdentity(display_name="Acme")
    rows = []
    baseline_elapsed = 0.0
    for case_id, relation, category, premise, hypothesis in cases:
        start = perf_counter()
        claim, reason = check_claim(hypothesis, Evidence(source_url="https://acme.example/product",
                                   quote=premise), "capabilities", identity)
        baseline_elapsed += perf_counter() - start
        rows.append(dict(id=case_id, relation=relation, category=category, premise=premise,
                         hypothesis=hypothesis, expected=relation == "entailment",
                         baseline=claim is not None, baseline_reason=reason,
                         accepted_text=claim.text if claim else None))
    report = dict(dataset="synthetic-capability-claims-v1", cases=len(rows),
                  baseline=metrics(rows, "baseline"), baseline_seconds=round(baseline_elapsed, 4))
    if use_nli:
        from enrichment.nli_experimental import NLIReview
        model = NLIReview()
        start = perf_counter()
        predictions = model.predict([(r["premise"], r["hypothesis"]) for r in rows])
        report["nli_inference_seconds"] = round(perf_counter() - start, 4)
        for row, prediction in zip(rows, predictions, strict=True):
            row["nli_scores"] = prediction
            row["nli_only"] = prediction["entailment"] >= threshold
            # Conservative experimental gate: never override a baseline rejection.
            row["hybrid_gate"] = row["baseline"] and row["nli_only"]
        report.update(nli_only=metrics(rows, "nli_only"),
                      hybrid_gate=metrics(rows, "hybrid_gate"), threshold=threshold)
    report["rows"] = rows
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nli", action="store_true", help="Load optional local NLI model")
    parser.add_argument("--threshold", type=float, default=0.8)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not 0 <= args.threshold <= 1:
        parser.error("threshold must be between 0 and 1")
    report = run(args.nli, args.threshold)
    if args.output:
        args.output.write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
    print(json.dumps({k:v for k,v in report.items() if k not in {"rows", "baseline_seconds", "nli_inference_seconds"}}, indent=2))
    for row in report["rows"]:
        if row["expected"] != row["baseline"]:
            print(f'{row["id"]}: expected={row["expected"]} baseline={row["baseline"]}: {row["baseline_reason"]}')


if __name__ == "__main__":
    main()
