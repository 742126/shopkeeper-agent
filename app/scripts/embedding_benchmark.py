"""Paired, offline comparison of query-encoder calls, before and after reuse."""

import argparse
import asyncio
import json
from collections import Counter
from pathlib import Path

from app.evaluation.cases import CASES
from app.scripts.evaluate import evaluate, probe, run_scoped


class CountingEncoder:
    def __init__(self, encoder):
        self.encoder = encoder
        self.calls = Counter()

    async def aembed_query(self, text):
        self.calls[text] += 1
        return await self.encoder.aembed_query(text)


async def compare():
    records = []
    ids = {case.question: case.id for case in CASES}

    async def paired(question, context):
        runs = {}
        # Alternate order to avoid always running the same arm first.
        for reuse in (True, False) if len(records) % 2 else (False, True):
            counter = CountingEncoder(context["embedding_client"])
            ctx = {**context, "embedding_client": counter}
            seen = (
                await run_scoped(probe, question, ctx)
                if reuse
                else await probe(question, ctx)
            )
            runs[reuse] = (seen, counter.calls)
        control, before = runs[False]
        candidate, after = runs[True]
        records.append(
            {
                "id": ids[question],
                "calls_before": sum(before.values()),
                "calls_after": sum(after.values()),
                "same_sets": control == candidate,
                "once_per_term": bool(before) and dict.fromkeys(before, 1) == after,
            }
        )
        return candidate

    scored = await evaluate(retrieval_probe=paired)
    if (
        scored["failed_ids"]
        or [row["id"] for row in records] != [case.id for case in CASES]
        or not all(row["same_sets"] and row["once_per_term"] for row in records)
    ):
        raise RuntimeError("Incomplete comparison, unequal retrieval or encoder counts")
    return {
        "scope": "local Qdrant, no chat expansion, no SQL generation",
        "questions": len(records),
        "calls_before": sum(row["calls_before"] for row in records),
        "calls_after": sum(row["calls_after"] for row in records),
        "same_sets": sum(row["same_sets"] for row in records),
        "records": records,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    out = parser.parse_args().out
    report = asyncio.run(compare())
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "records"}))


if __name__ == "__main__":
    main()
