"""Exercise real retrieval, API, graph and SQL with deterministic LLM replies."""

import json
from contextlib import ExitStack
from decimal import Decimal
from unittest.mock import patch

from fastapi.testclient import TestClient
from langchain_core.runnables import RunnableLambda

from main import app

QUESTION = "本月华东地区的订单数、GMV 和平均订单金额是多少？"
QUERY = """SELECT COUNT(*) AS n, SUM(order_amount) AS gmv, ROUND(AVG(order_amount),2) AS aov
FROM fact_order JOIN dim_region USING(region_id)
WHERE region_name='华东' AND date_id BETWEEN 20250301 AND 20250331"""
BAD = "SELECT missing_column FROM fact_order"


def replay(client, first, repair):
    answers = {
        "recall_column": '["订单金额", "下单日期", "地区", "订单ID"]',
        "recall_value": '["华东"]',
        "recall_metric": '["GMV","AOV"]',
        "filter_metric": '["GMV","AOV"]',
        "filter_table": json.dumps(
            {
                "fact_order": ["order_id", "date_id", "order_amount", "region_id"],
                "dim_region": ["region_name", "region_id"],
            }
        ),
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
        response = client.post("/api/query", json={"query": QUESTION})
        response.raise_for_status()
        events = [
            json.loads(line[6:])
            for line in response.text.splitlines()
            if line.startswith("data: ")
        ]
    assert any(
        e.get("step") == "增加额外上下文" and e["status"] == "success" for e in events
    ), events
    assert "2025-03-31" in prompts["generate_sql"][0]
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


if __name__ == "__main__":
    with TestClient(app) as client:
        replay(client, QUERY, QUERY)
        replay(client, BAD, QUERY)
        replay(client, BAD, BAD)
