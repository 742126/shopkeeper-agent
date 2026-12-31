"""Exercise real retrieval, API, graph and SQL with deterministic LLM replies."""

import json
import sqlite3
from contextlib import ExitStack, closing
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from langchain_core.runnables import RunnableLambda

from app.clients.mysql_client_manager import DATA, MODE
from main import app

QUESTION = "本月华东地区的订单数、GMV 和平均订单金额是多少？"
QUERY = """SELECT COUNT(*) AS n, SUM(order_amount) AS gmv, ROUND(AVG(order_amount),2) AS aov
FROM fact_order JOIN dim_region USING(region_id)
WHERE region_name='华东' AND date_id BETWEEN 20250301 AND 20250331"""
BAD = "SELECT missing_column FROM fact_order"


def run_graph(
    client, first, repair, *, question=QUESTION, region="华东", token=None, follow=False
):
    tables = {"fact_order": ["order_id", "date_id", "order_amount", "region_id"]}
    if region:
        tables["dim_region"] = ["region_name", "region_id"]
    answers = {
        "recall_column": '["订单金额", "下单日期", "地区", "订单ID"]',
        "recall_value": json.dumps([region] if region else [], ensure_ascii=False),
        "recall_metric": '["GMV","AOV"]',
        "filter_metric": '["GMV","AOV"]',
        "filter_table": json.dumps(tables),
        "generate_sql": first,
        "correct_sql": repair,
    }
    prompts = {}

    def mock_model(node):
        def answer(prompt):
            prompts.setdefault(node, []).append(prompt.to_string())
            return answers[node]

        return RunnableLambda(answer)

    with ExitStack() as stack:
        for node in answers:
            stack.enter_context(
                patch("app.agent.nodes." + node + ".llm", mock_model(node))
            )
        response = client.post(
            "/api/query",
            headers={"X-Session-Id": token} if token else {},
            json={"query": question, "follow_up": follow}
            if token
            else {"query": question},
        )
        response.raise_for_status()
        assert response.headers["content-type"].startswith("text/event-stream")
        events = [
            json.loads(line[6:])
            for line in response.text.splitlines()
            if line.startswith("data: ")
        ]
    assert any(
        e.get("step") == "增加额外上下文" and e["status"] == "success" for e in events
    ), events
    assert "2025-03-31" in prompts["generate_sql"][0]
    return events, prompts


def replay(client, first, repair):
    events, prompts = run_graph(client, first, repair)
    assert (
        "region_name" in prompts["generate_sql"][0]
        and "order_amount" in prompts["generate_sql"][0]
    )
    assert "GMV" in prompts["generate_sql"][0] and "AOV" in prompts["generate_sql"][0]
    assert len(prompts.get("correct_sql", [])) == int(first != QUERY)
    result = [e["data"] for e in events if e["type"] == "result"]
    if repair != QUERY and first != QUERY:
        assert not result and any(e["type"] == "error" for e in events), events
        print("PASS: failed repair stopped without execution")
    else:
        assert len(result) == 1 and len(result[0]) == 1, events
        row = result[0][0]
        assert (
            row["n"] == 17
            and Decimal(str(row["gmv"])) == 27011
            and Decimal(str(row["aov"])) == Decimal("1588.88")
        ), row
        print("PASS:", "direct" if first == QUERY else "one repair", row)


def reference_rows():
    """Recompute from pristine sample rows in Python, without the candidate SQL."""
    seed = Path(__file__).resolve().parents[2] / "data" / "dw_init.sql"
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(seed.read_text(encoding="utf-8"))
        regions = dict(db.execute("SELECT region_id, region_name FROM dim_region"))
        rows = db.execute(
            "SELECT region_id, date_id, order_amount FROM fact_order"
        ).fetchall()
    expected = {}
    for region in ("华东", "华南", None):
        amounts = [
            Decimal(str(amount))
            for key, day, amount in rows
            if region is None or (regions[key] == region and day // 100 == 202503)
        ]
        total = sum(amounts)
        average = (total / len(amounts)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        expected[region] = (len(amounts), total, average)
    return expected


def replay_session(client):
    """Verify context delivery and execution separately from model reasoning."""
    expected = reference_rows()
    turns = [
        ("2025 年 3 月华东地区的订单数、GMV 和平均订单金额是多少？", "华东", QUERY),
        ("换成华南呢？", "华南", QUERY.replace("华东", "华南")),
        (
            "全库所有日期的订单数、GMV 和平均订单金额是多少？",
            None,
            "SELECT COUNT(*) AS n, SUM(order_amount) AS gmv, ROUND(AVG(order_amount),2) AS aov FROM fact_order",
        ),
    ]
    created = client.post("/api/sessions")
    created.raise_for_status()
    token = created.json()["session_id"]
    try:
        for index, (question, region, sql) in enumerate(turns):
            events, prompts = run_graph(
                client,
                sql,
                BAD,
                question=question,
                region=region,
                token=token,
                follow=index == 1,
            )
            assert len(prompts["generate_sql"]) == 1 and not prompts.get("correct_sql")
            assert [e["type"] for e in events if e["type"] != "progress"] == ["result"]
            result = events[-1]
            assert result["truncated"] is False and len(result["data"]) == 1
            row = result["data"][0]
            actual = (row["n"], Decimal(str(row["gmv"])), Decimal(str(row["aov"])))
            assert actual == expected[region], (actual, expected[region])
            summary = result["memory"]["summary"]
            if index == 0:
                assert all(
                    term in summary
                    for term in ("2025年", "3月", "华东", "GMV", "订单数")
                )
                previous = summary
            if index == 1:
                assert summary == "华南"
                for node in (
                    "recall_column",
                    "recall_value",
                    "recall_metric",
                    "generate_sql",
                ):
                    # Inspect the actual prompt, not the SQL supplied by our fixture.
                    text = prompts[node][0]
                    start = text.index('{"历史业务词')
                    payload, _ = json.JSONDecoder().raw_decode(text[start:])
                    assert payload == {
                        "历史业务词（从旧到新）": [previous],
                        "本次追问": question,
                    }, node
            else:
                for node in (
                    "recall_column",
                    "recall_value",
                    "recall_metric",
                    "generate_sql",
                ):
                    text = prompts[node][0]
                    assert question in text and "历史业务词" not in text, node
                if index == 2:
                    assert "华东" not in summary and "华南" not in summary
                    assert "换成华南呢？" not in prompts["generate_sql"][0]
            print("PASS: session", index + 1, region or "all dates/regions", row)
    finally:
        cleared = client.delete("/api/sessions", headers={"X-Session-Id": token})
        assert cleared.status_code == 204, cleared.status_code
    print("PASS: follow-up prompts, independent reset, session cleared")


if __name__ == "__main__":
    if MODE == "local" and not all(
        (DATA / f).exists() for f in ("dw.db", "meta.db", "qdrant", "values")
    ):
        raise SystemExit(
            "Build the local sample warehouse and indices first."
        )
    with TestClient(app) as client:
        replay(client, QUERY, QUERY)
        replay(client, BAD, QUERY)
        replay(client, BAD, BAD)
        replay_session(client)
