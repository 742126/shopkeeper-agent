"""Replay the local retrieval benchmark with matched column counts, no chat model."""

import argparse
import asyncio
import json
from copy import copy
from pathlib import Path

from app.evaluation.budget import ranked_pool, score_budgets
from app.evaluation.cases import CASES
from app.scripts.evaluate import evaluate, probe, run_scoped

REFERENCE = Path(__file__).resolve().parents[2] / "evaluation" / "retrieval.json"


class ScoreRecorder:
    """Observe original Qdrant responses without changing the points or their order."""

    def __init__(self, client, columns):
        self.client = client
        self.columns = columns
        self.scores = {}

    async def query_points(self, *args, **kwargs):
        response = await self.client.query_points(*args, **kwargs)
        for point in response.points:
            for name in self.columns(point.payload):
                self.scores[name] = max(self.scores.get(name, -1.0), point.score)
        return response


async def measure():
    pools = {}

    async def observe(query, context):
        observed = dict(context)
        signals = []
        for key, columns in (
            ("column_qdrant_repository", lambda p: (p["id"],)),
            ("metric_qdrant_repository", lambda p: p["relevant_columns"]),
            ("value_es_repository", lambda p: (p["column_id"],)),
        ):
            repo = copy(context[key])
            recorder = ScoreRecorder(repo.client, columns)
            repo.client = recorder
            observed[key] = repo
            signals.append(recorder.scores)
        baseline, merged, values, metrics = await run_scoped(probe, query, observed)
        pools[query] = {
            "fields_only": ranked_pool(baseline, signals[:1]),
            "three_routes": ranked_pool(merged, signals),
        }
        return baseline, merged, values, metrics

    original = await evaluate(retrieval_probe=observe)
    if original["failed_ids"]:
        errors = {r["id"]: r["error"] for r in original["records"] if "error" in r}
        raise SystemExit(f"Incomplete retrieval run: {errors}")
    result = score_budgets(CASES, pools)
    result["matches_unlimited_report"] = {
        "mode": "retrieval_no_llm",
        **original,
    } == json.loads(REFERENCE.read_text("utf-8"))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out", type=Path, help="Save all question-level results as JSON."
    )
    args = parser.parse_args()
    if args.out and args.out.resolve() == REFERENCE.resolve():
        parser.error("Choose a different output path to preserve the unbounded report")
    report = asyncio.run(measure())
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(json.dumps({k: v for k, v in report.items() if k != "records"}, indent=2))
    if not report["matches_unlimited_report"]:
        raise SystemExit(
            "Unbounded results differ from evaluation/retrieval.json. Inspect the sample index."
        )


if __name__ == "__main__":
    main()
