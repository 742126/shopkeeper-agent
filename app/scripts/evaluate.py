"""Reproducible shopkeeper evaluation. Default run never calls the chat model."""

import argparse
import asyncio
import json
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch

from app.clients.request_embeddings import RequestEmbeddings
from app.evaluation.cases import CASES, reference_rows
from app.evaluation.scoring import describe_retrieval, score_answers, score_retrieval

SEED = Path(__file__).resolve().parents[2] / "data" / "dw_init.sql"


def reference():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(SEED.read_text("utf-8"))
        db.execute("PRAGMA query_only=ON")
        return {c.id: reference_rows(db, c) for c in CASES}


def read_predictions(path):
    results = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        if record["id"] in results:
            raise ValueError("Duplicate prediction id")
        results[record["id"]] = record
    return results


def names(state):
    return {
        f"{table['name']}.{column['name']}"
        for table in state["table_infos"]
        for column in table["columns"]
    }


async def probe(query, context):
    """No gold fields, values, SQL or metric names are supplied to the graph."""
    from langgraph.runtime import Runtime

    from app.agent.graph import graph
    from app.agent.nodes.merge_retrieved_info import merge_retrieved_info

    # Both sides use shared keyword extraction and the same post-recall key expansion.
    result = await graph.ainvoke(
        {"query": query},
        context=context,
        interrupt_before=["filter_table", "filter_metric"],
    )
    ablated = {**result, "retrieved_metric_infos": [], "retrieved_value_infos": []}
    base = await merge_retrieved_info(
        ablated, Runtime(context=context, stream_writer=lambda _: None)
    )
    return (
        names(base),
        names(result),
        {(v.column_id, v.value) for v in result["retrieved_value_infos"]},
        {m.id for m in result["retrieved_metric_infos"]},
    )


async def online(query, context):
    from app.agent.graph import graph

    out = {"rows": None, "repair_attempted": False}
    async for event in graph.astream(
        {"query": query}, context=context, stream_mode="custom"
    ):
        if event.get("step") == "校正SQL":
            out["repair_attempted"] = True
        if event.get("type") == "result":
            out["rows"] = event["data"]
    if out["rows"] is None:
        out["error"] = "no_result"
    return out


async def run_scoped(fn, query, context):
    async with RequestEmbeddings(context["embedding_client"]) as encoder:
        return await fn(query, {**context, "embedding_client": encoder})


async def evaluate(live=False, *, retrieval_probe=None):
    from langchain_core.runnables import RunnableLambda

    from app.api.lifespan import lifespan
    from app.clients.embedding_client_manager import embedding_client_manager
    from app.clients.es_client_manager import es_client_manager
    from app.clients.mysql_client_manager import (
        DATA,
        MODE,
        dw_client_manager,
        meta_client_manager,
    )
    from app.clients.qdrant_client_manager import qdrant_client_manager
    from app.conf.app_config import app_config
    from app.repositories.es.value_es_repository import ValueESRepository
    from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository
    from app.repositories.mysql.meta.meta_mysql_repository import MetaMySQLRepository
    from app.repositories.qdrant.column_qdrant_repository import ColumnQdrantRepository
    from app.repositories.qdrant.metric_qdrant_repository import MetricQdrantRepository
    from main import app

    if MODE != "local" or not all(
        (DATA / file).exists() for file in ("meta.db", "dw.db", "qdrant", "values")
    ):
        raise SystemExit(
            "Use SHOP_MODE=local and build_meta_knowledge with the sample data first."
        )
    if live and app_config.llm.api_key in (None, "", "not-configured", "offline-test"):
        raise SystemExit("--live requires an explicitly configured chat API key")
    retrieval = []
    answers = {}
    async with lifespan(app):
        with ExitStack() as patches:
            if not live:
                for node in ("recall_column", "recall_metric", "recall_value"):
                    patches.enter_context(
                        patch(
                            "app.agent.nodes." + node + ".llm",
                            RunnableLambda(lambda _: "[]"),
                        )
                    )

                def unexpected(_):
                    raise RuntimeError("Generation outside retrieval stage")

                for node in (
                    "filter_table",
                    "filter_metric",
                    "generate_sql",
                    "correct_sql",
                ):
                    patches.enter_context(
                        patch(
                            "app.agent.nodes." + node + ".llm",
                            RunnableLambda(unexpected),
                        )
                    )
            for case in CASES:
                async with (
                    meta_client_manager.session_factory() as meta,
                    dw_client_manager.session_factory() as dw,
                ):
                    context = dict(
                        embedding_client=embedding_client_manager.client,
                        column_qdrant_repository=ColumnQdrantRepository(
                            qdrant_client_manager.client
                        ),
                        metric_qdrant_repository=MetricQdrantRepository(
                            qdrant_client_manager.client
                        ),
                        value_es_repository=ValueESRepository(es_client_manager.client),
                        meta_mysql_repository=MetaMySQLRepository(meta),
                        dw_mysql_repository=DWMySQLRepository(dw),
                    )
                    if live:
                        try:
                            answers[case.id] = await asyncio.wait_for(
                                run_scoped(online, case.question, context), timeout=90
                            )
                        except Exception as exc:
                            answers[case.id] = {"error": type(exc).__name__}
                        continue
                    try:
                        if retrieval_probe is None:
                            observed = await run_scoped(probe, case.question, context)
                        else:
                            observed = await retrieval_probe(case.question, context)
                        retrieval.append(describe_retrieval(case, *observed))
                    except Exception as exc:
                        failure = describe_retrieval(case, set(), set(), set(), set())
                        failure["error"] = type(exc).__name__
                        retrieval.append(failure)
    if live:
        return score_answers(CASES, reference(), answers)
    return score_retrieval(retrieval)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--live",
        action="store_true",
        help="Run the complete graph with your configured chat API. May incur charges.",
    )
    group.add_argument(
        "--predictions",
        type=Path,
        help="Score saved {id, rows} JSONL. No SQL executed from this file.",
    )
    group.add_argument(
        "--questions",
        action="store_true",
        help="Print only IDs and question text for a separate predictor.",
    )
    parser.add_argument("--out", type=Path, help="Save the full report as JSON.")
    args = parser.parse_args()
    if args.questions:
        for case in CASES:
            print(
                json.dumps(
                    {"id": case.id, "question": case.question}, ensure_ascii=False
                )
            )
        return
    if args.predictions:
        mode = "saved_predictions"
        report = score_answers(CASES, reference(), read_predictions(args.predictions))
    else:
        mode = "full_graph" if args.live else "retrieval_no_llm"
        report = asyncio.run(evaluate(args.live))
    report = {"mode": mode, **report}
    if args.out:
        args.out.parent.mkdir(exist_ok=True, parents=True)
        args.out.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
        )
    print(
        json.dumps(
            {k: v for k, v in report.items() if k != "records"},
            ensure_ascii=False,
            indent=2,
        )
    )
    if report.get("failed_ids"):
        raise SystemExit("Incomplete retrieval run. Inspect error types in the report.")


if __name__ == "__main__":
    main()
