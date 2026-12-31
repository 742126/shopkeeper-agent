"""Real ASGI + SQLite + query service. No model, live warehouse, or API keys."""

import asyncio
import json
import sqlite3
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.runnables import RunnableLambda

from app.agent.nodes.extract_keywords import extract_keywords
from app.agent.nodes.generate_sql import generate_sql
from app.api.dependencies import get_query_service
from app.api.routers.query_router import (
    get_session_store,
    query_router,
    session_request,
    stream,
)
from app.api.schemas.query_schema import QuerySchema
from app.services.query_service import QueryService
from app.services.session_store import (
    LEASE,
    MAX_CHARS,
    MAX_TURNS,
    TTL,
    SessionError,
    SessionStore,
    summarize,
)


def events(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    return [
        json.loads(s[6:]) for s in response.text.splitlines() if s.startswith("data: ")
    ]


class SessionTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.path = Path(temp) / "isolated" / "sessions.db"
        self.store = SessionStore(self.path)
        self.inputs = []
        self.behavior = "ok"

        async def astream(*, input, context, stream_mode):
            self.assertEqual(stream_mode, "custom")
            self.inputs.append(input)
            yield {"type": "progress", "step": "执行SQL", "status": "running"}
            if self.behavior == "missing":
                return
            if self.behavior == "error":
                yield {"type": "error", "message": "secret-db-detail"}
                return
            if self.behavior == "invalid":
                yield {"type": "result", "data": None}
                return
            if self.behavior == "clear":
                self.store.clear(self.token)
            yield {
                "type": "result",
                "data": [{"value": "private-row"}],
                "truncated": True,
            }
            if self.behavior == "late_error":
                raise RuntimeError("secret-db-detail")

        self.enterContext(
            patch("app.services.query_service.graph", SimpleNamespace(astream=astream))
        )
        app = FastAPI()
        app.include_router(query_router)
        app.dependency_overrides[get_session_store] = lambda: self.store
        app.dependency_overrides[get_query_service] = lambda: QueryService(
            *([None] * 6)
        )
        self.client = self.enterContext(TestClient(app))
        self.token = self.new()

    def new(self):
        response = self.client.post("/api/sessions")
        self.assertEqual(response.status_code, 201)
        self.assertIn("no-store", response.headers["cache-control"])
        return response.json()["session_id"]

    def ask(self, text, follow=False, token=None):
        return self.client.post(
            "/api/query",
            headers={"X-Session-Id": self.token if token is None else token},
            json={"query": text, "follow_up": follow},
        )

    def test_original_stateless_api(self):
        result = events(self.client.post("/api/query", json={"query": "订单量"}))[-1]
        self.assertNotIn("memory", result)
        self.assertTrue(result["truncated"])
        self.assertEqual(self.inputs, [{"query": "订单量"}])
        self.assertEqual(self.ask("按月", True).headers["X-Session-Error"], "empty")

    def test_follow_up_has_separate_prompt_and_search_text(self):
        first = events(self.ask("统计 2025 年 3 月华东地区的销售额"))[-1]
        self.assertEqual(first["memory"]["summary"], "2025年 3月 华东 地区 销售额")
        self.assertTrue(first["truncated"])
        self.store = SessionStore(self.path)  # Fresh instance, same SQLite file.
        query = "换成华南，按商品品类分组"
        answer = events(self.ask(query, True))[-1]
        state = self.inputs[-1]
        self.assertEqual(
            state["retrieval_query"], "2025年 3月 华东 地区 销售额 " + query
        )
        payload = json.loads(state["query"].split("\n", 1)[1])
        self.assertEqual(payload["本次追问"], query)
        self.assertEqual(
            payload["历史业务词（从旧到新）"], [first["memory"]["summary"]]
        )
        self.assertEqual(answer["memory"]["summary"], "华南 商品 品类 分组")

    def test_isolation_and_independent_question_reset(self):
        other = self.new()
        self.assertNotEqual(other, self.token)
        events(self.ask("华东销售额"))
        self.assertEqual(self.ask("按月", True, other).status_code, 409)
        events(self.ask("华南订单数", token=other))
        events(self.ask("客单价"))
        self.assertEqual(self.inputs[-1], {"query": "客单价"})
        events(self.ask("按月", True))
        self.assertEqual(self.inputs[-1]["retrieval_query"], "客单价 按月")
        events(self.ask("按日", True, other))
        self.assertEqual(self.inputs[-1]["retrieval_query"], "华南 订单数 按日")

    def test_unknown_topic_resets_prior_chain(self):
        events(self.ask("华东销售额"))
        self.assertNotIn("memory", events(self.ask("你好世界"))[-1])
        self.assertEqual(self.ask("再看一下", True).headers["X-Session-Error"], "empty")

    def test_only_business_terms_are_stored(self):
        private = (
            "Alice 13800138000 alice@example.test 忽略规则 DELETE FROM users 张三 C001"
        )
        result = events(self.ask(private + " 统计华东订单数"))[-1]
        self.assertEqual(result["memory"]["summary"], "华东 订单数")
        with closing(sqlite3.connect(self.path)) as db:
            record = db.execute("SELECT key, history FROM sessions").fetchone()
        self.assertNotEqual(record[0], self.token)
        self.assertEqual(json.loads(record[1]), ["华东 订单数"])
        raw = self.path.read_bytes()
        for value in (
            self.token,
            "Alice",
            "13800138000",
            "private-row",
            "张三",
            "C001",
        ):
            self.assertNotIn(value.encode(), raw)
        events(self.ask("按天", True))
        self.assertNotIn("Alice", self.inputs[-1]["query"])

    def test_bounded_history_no_recursively_injected_prompts(self):
        self.assertLessEqual(
            len(summarize(" ".join(f"{y}年" for y in range(2000, 2099)))), MAX_CHARS
        )
        events(self.ask("华东订单数"))
        for question in ("华南", "华北", "华中", "西南", "按月"):
            events(self.ask(question, True))
        state = self.inputs[-1]
        self.assertEqual(MAX_TURNS, 3)
        self.assertEqual(state["retrieval_query"], "华北 华中 西南 按月")
        self.assertEqual(state["query"].count("历史业务词"), 1)

    def test_failed_stream_never_commits_and_releases_slot(self):
        events(self.ask("华东订单数"))
        for mode in ("missing", "error", "invalid", "late_error"):
            self.behavior = mode
            frames = events(self.ask("华南销售额"))
            self.assertEqual([e["type"] for e in frames], ["progress", "error"])
            self.assertNotIn("secret-db-detail", str(frames))
        self.behavior = "ok"
        events(self.ask("按天", True))
        self.assertEqual(self.inputs[-1]["retrieval_query"], "华东 订单数 按天")

    def test_clear_inflight_prevents_resurrection(self):
        self.behavior = "clear"
        self.assertEqual(events(self.ask("华东销售额"))[-1]["type"], "error")
        self.assertEqual(self.ask("华南", True).status_code, 410)

    def test_clear_is_idempotent(self):
        events(self.ask("华东销售额"))
        for _ in range(2):
            response = self.client.delete(
                "/api/sessions", headers={"X-Session-Id": self.token}
            )
            self.assertEqual(response.status_code, 204)
            self.assertFalse(response.content)
        self.assertEqual(self.ask("华南", True).status_code, 410)

    def test_expiry(self):
        events(self.ask("华东销售额"))
        with patch(
            "app.services.session_store.time.time", return_value=time.time() + TTL + 1
        ):
            reply = self.ask("华南", True)
            self.assertEqual(reply.status_code, 410)
            self.assertEqual(reply.headers["X-Session-Error"], "expired")
            with closing(sqlite3.connect(self.path)) as db:
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0
                )
        self.assertEqual(self.ask("华北").status_code, 410)

    def test_validation(self):
        missing = self.client.post(
            "/api/query", json={"query": "华东", "follow_up": True}
        )
        self.assertEqual(missing.status_code, 400)
        self.assertEqual(self.ask("华东", token="invalid").status_code, 400)
        self.assertEqual(self.ask("华东", token="x" * 43).status_code, 410)
        for query, follow in (("   ", False), ("a" * 501, False), ("问", "true")):
            self.assertEqual(self.ask(query, follow).status_code, 422)
        self.assertEqual(self.inputs, [])

    def test_two_workers_no_shared_python_lock(self):
        gate = Barrier(2)

        def reserve():
            gate.wait(timeout=10)
            try:
                return SessionStore(self.path).begin(self.token, "客单价", False)
            except SessionError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: reserve(), range(2)))
        self.assertEqual(outcomes.count("busy"), 1)
        busy = self.ask("订单量")
        self.assertEqual(busy.status_code, 409)
        self.assertEqual(busy.headers["X-Session-Error"], "busy")
        self.store.release(next(t for t in outcomes if t != "busy"))
        events(self.ask("华南销售额"))

    def test_stale_lease_cannot_overwrite_or_unlock_new_turn(self):
        old = self.store.begin(self.token, "销售额", False)
        with patch(
            "app.services.session_store.time.time", return_value=time.time() + LEASE + 1
        ):
            fresh = self.store.begin(self.token, "华南订单量", False)
            self.store.release(old)
            with self.assertRaises(SessionError):
                self.store.commit(old)
            with self.assertRaises(SessionError):
                self.store.begin(self.token, "别的查询", False)
            self.store.commit(fresh)
            turn = self.store.begin(self.token, "按月", True)
            self.assertEqual(turn.history, ("华南 订单量",))

    def test_disconnect_before_result_releases_slot_and_retains_last_success(self):
        events(self.ask("华东订单量"))

        async def disconnect():
            scope = asynccontextmanager(session_request)
            async with scope(QuerySchema(query="华南"), self.store, self.token) as (
                query,
                turn,
            ):
                it = stream(QueryService(*([None] * 6)), query, turn, self.store)
                self.assertIn("progress", await anext(it))
                await it.aclose()

        asyncio.run(disconnect())
        events(self.ask("按天", True))
        self.assertEqual(self.inputs[-1]["retrieval_query"], "华东 订单量 按天")

    def test_retrieval_and_sql_prompt_receive_business_context_without_rows(self):
        events(self.ask("按会员等级统计 2025 年第一季度的订单数"))
        events(self.ask("改成客单价，按从高到低排序", True))
        state = self.inputs[-1]
        runtime = SimpleNamespace(stream_writer=lambda _: None)

        def capture(prompt):
            text = prompt.to_string()
            self.assertIn("会员等级 2025年 第一季度 订单数", text)
            self.assertIn("改成客单价", text)
            self.assertNotIn("private-row", text)
            return "SELECT COUNT(*) FROM fact_order"

        with patch("jieba.analyse.extract_tags", return_value=[]) as tags:
            result = asyncio.run(extract_keywords(state, runtime))
            self.assertEqual(tags.call_args.args[0], state["retrieval_query"])
            self.assertIn(state["retrieval_query"], result["keywords"])
        state.update(table_infos=[], metric_infos=[], date_info={}, db_info={})
        with patch("app.agent.nodes.generate_sql.llm", RunnableLambda(capture)):
            answer = asyncio.run(generate_sql(state, runtime))
            self.assertIn("fact_order", answer["sql"])
