"""Offline regression report against a manually annotated Steam requirements sample."""
import argparse
from collections import Counter
import json
from pathlib import Path

from backlog.catalog import load_catalog
from backlog.compatibility import evaluate
from backlog.sources.machine import Machine

FIXTURE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "hardware_accuracy.json"


def measure(path: Path = FIXTURE, catalogue: Path | None = None) -> dict:
    fixture = json.loads(path.read_text())
    catalog = load_catalog(catalogue)
    cases = []
    coverage = {level: {component: Counter() for component in ("ram", "cpu", "gpu")}
                for level in ("minimum", "recommended")}
    for game in fixture["games"]:
        for (name, machine), expected in zip(fixture["machines"].items(), game["expected"], strict=True):
            result = evaluate(Machine(**machine), game["min"], game["rec"], catalog)
            for level, components in coverage.items():
                for component, counts in components.items():
                    counts[getattr(getattr(result, level), component).status] += 1
            cases.append({"game": game["name"], "machine": name, "expected": expected, "actual": result.verdict})
    known = [case for case in cases if case["expected"] != "unknown" and case["actual"] != "unknown"]
    accepted = {"runs", "excellent"}
    return {
        "catalogue": catalog.version, "retrieved": fixture["retrieved"], "count": len(cases),
        "coverage": coverage, "undetermined": sum(case["actual"] == "unknown" for case in cases),
        "known_pairs": len(known), "correct_known": sum(case["actual"] == case["expected"] for case in known),
        "false_passes": sum(case["expected"] == "no" and case["actual"] in accepted for case in known),
        "false_failures": sum(case["expected"] in accepted and case["actual"] == "no" for case in known),
        "matches": sum(case["expected"] == case["actual"] for case in cases), "games": cases,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, default=FIXTURE)
    parser.add_argument("--catalogue", type=Path)
    args = parser.parse_args()
    print(json.dumps(measure(args.fixture, args.catalogue), indent=2))


if __name__ == "__main__":
    main()
