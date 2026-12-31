"""Offline limits for the SQL shown to the user, independent of index sync."""

import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import FastAPI
from langgraph.graph import END, START, StateGraph
from sqlalchemy import event
from sqlalchemy.dialects import mysql
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agent.context import DataAgentContext
from app.agent.nodes.run_sql import run_sql
from app.agent.nodes.validate_sql import validate_sql
from app.agent.state import DataAgentState
from app.api.dependencies import get_query_service
from app.api.routers.query_router import get_session_store, query_router
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository, prepare_sql
from app.services.query_service import QueryService

ORDERS = "SELECT order_id FROM fact_order ORDER BY order_id"


class DialectLimits(unittest.IsolatedAsyncioTestCase):
    def test_preserve_original_text_and_inner_limits(self):
        cte = (
            "WITH t AS (SELECT order_id FROM fact_order LIMIT 600) "
            "SELECT order_id, 'LIMIT 900' AS note FROM t UNION ALL "
            "SELECT order_id, 'x' FROM fact_order ORDER BY order_id"
        )
        for dialect in ("sqlite", "mysql"):
            for size in (0, 5, 500, 501):
                sql = f"{ORDERS} LIMIT {size} OFFSET 3;"
                self.assertEqual(prepare_sql(sql, dialect), sql)
            self.assertEqual(prepare_sql(cte + "; ", dialect), cte + "\nLIMIT 501")
            for suffix, expected in [
                (" LIMIT 7,5000;", " LIMIT 7,501;"),
                (" LIMIT 5000 OFFSET 8", " LIMIT 501 OFFSET 8"),
                (" -- note", " -- note\nLIMIT 501"),
                (" LIMIT 999 -- 999", " LIMIT 501 -- 999"),
            ]:
                self.assertEqual(prepare_sql(cte + suffix, dialect), cte + expected)

    def test_reject_unsupported_row_counts_and_statements(self):
        for dialect in ("sqlite", "mysql"):
            for suffix in (
                " LIMIT -1",
                " LIMIT 1+1",
                " LIMIT ?",
                " LIMIT 1.5",
                " LIMIT '10'",
                " LIMIT 3 OFFSET -1",
                " OFFSET 10",
                " FETCH FIRST 2 ROWS ONLY",
                " LIMIT 1 WITH TIES",
                " LIMIT 2 BY order_id",
                "; SELECT * FROM dim_region",
            ):
                with self.subTest(dialect=dialect, suffix=suffix):
                    with self.assertRaises(ValueError):
                        prepare_sql(ORDERS + suffix, dialect)

    async def test_mysql_session_contract(self):
        session = Mock()
        session.get_bind.return_value.dialect = mysql.dialect()
        session.execute = AsyncMock(return_value=Mock())
        fetch = session.execute.return_value.mappings.return_value.fetchmany
        fetch.return_value = [{"order_id": n} for n in range(501)]
        repo = DWMySQLRepository(session)
        sql = ORDERS + " LIMIT 7,800"
        await repo.validate(sql)
        rows, truncated = await repo.run_page(sql)
        self.assertEqual(len(rows), 500)
        self.assertTrue(truncated)
        fetch.assert_called_once_with(501)
        bounded = ORDERS + " LIMIT 7,501"
        self.assertEqual(
            [str(call.args[0]) for call in session.execute.await_args_list],
            ["EXPLAIN " + bounded, bounded],
        )
        for entry in (repo.validate, repo.run, repo.run_page):
            with self.assertRaises(ValueError):
                await entry(ORDERS + " LIMIT -1")
        self.assertEqual(session.execute.await_count, 2)


class SQLiteLimits(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_async_engine("sqlite+aiosqlite://")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.exec_driver_sql("CREATE TABLE fact_order (order_id INTEGER)")
            await conn.exec_driver_sql(
                "INSERT INTO fact_order VALUES (?)", [(n,) for n in range(1, 606)]
            )
        session = async_sessionmaker(engine)()
        self.addAsyncCleanup(session.close)
        self.repo = DWMySQLRepository(session)
        self.executed = []
        event.listen(
            engine.sync_engine,
            "before_cursor_execute",
            lambda conn, cursor, sql, *args: self.executed.append(sql),
        )

    async def test_cutoff_before_buffering_and_unchanged_aggregate(self):
        for size in (0, 499, 500, 501, 605):
            sql = f"SELECT order_id FROM fact_order WHERE order_id <= {size}"
            await self.repo.validate(sql)
            rows, truncated = await self.repo.run_page(sql)
            bounded = sql + "\nLIMIT 501"
            self.assertEqual(self.executed[-2:], ["EXPLAIN " + bounded, bounded])
            self.assertEqual(len(rows), min(500, size))
            self.assertIs(truncated, size > 500)
        self.assertEqual(len(await self.repo.run(ORDERS)), 500)
        # Keep the DB's unaliased output name, including whitespace.
        self.assertEqual(
            await self.repo.run_page("SELECT count( * ) FROM fact_order;"),
            ([{"count( * )": 605}], False),
        )

    async def test_preserve_offset_and_no_session_leak(self):
        rows, truncated = await self.repo.run_page(ORDERS + " LIMIT 5,700")
        self.assertTrue(truncated)
        self.assertEqual([r["order_id"] for r in rows], list(range(6, 506)))
        self.assertEqual(await self.repo.run_page(ORDERS + " LIMIT 0"), ([], False))
        self.assertEqual(
            await self.repo.run_page(ORDERS + " LIMIT 5 OFFSET 604"),
            ([{"order_id": 605}], False),
        )
        self.assertEqual(
            len(await self.repo.get_column_values("fact_order", "order_id", None)), 605
        )

    async def test_inner_limit_and_union_are_evaluated_before_outer_cap(self):
        sql = (
            "WITH t AS (SELECT order_id FROM fact_order LIMIT 600) "
            "SELECT COUNT(*) AS n FROM t UNION ALL SELECT COUNT(*) FROM fact_order;"
        )
        self.assertEqual(
            await self.repo.run_page(sql), ([{"n": 600}, {"n": 605}], False)
        )

    async def test_execution_failure_logs_only_error_type(self):
        runtime = Mock(context={"dw_mysql_repository": self.repo})
        with patch("app.agent.nodes.run_sql.logger") as logger:
            with self.assertRaises(ValueError):
                await run_sql({"sql": ORDERS + " LIMIT -1"}, runtime)
            logger.error.assert_called_once_with(
                "{} failed: {}", "执行SQL", "ValueError"
            )
        self.assertEqual(self.executed, [])
        self.assertEqual(runtime.stream_writer.call_args.args[0]["status"], "error")

    async def test_http_sse_with_real_validation_and_execution_nodes(self):
        # Only the upstream retrieval and generation stages use fixtures.
        queries = {"前五百笔订单": ORDERS + " LIMIT 500", "所有订单": ORDERS}
        graph = StateGraph(DataAgentState, context_schema=DataAgentContext)
        graph.add_node("fixture", lambda state: {"sql": queries[state["query"]]})
        graph.add_node("validate", validate_sql)
        graph.add_node("execute", run_sql)
        graph.add_edge(START, "fixture")
        graph.add_edge("fixture", "validate")
        graph.add_conditional_edges(
            "validate", lambda state: END if state["error"] else "execute"
        )
        graph.add_edge("execute", END)
        service = QueryService(None, None, self.repo, None, None, None)
        api = FastAPI()
        api.include_router(query_router)
        api.dependency_overrides[get_query_service] = lambda: service
        api.dependency_overrides[get_session_store] = lambda: None
        with patch("app.services.query_service.graph", graph.compile()):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=api), base_url="http://test"
            ) as client:
                for query, truncated in (("前五百笔订单", False), ("所有订单", True)):
                    result = await client.post("/api/query", json={"query": query})
                    result.raise_for_status()
                    self.assertIn("text/event-stream", result.headers["content-type"])
                    events = [
                        json.loads(frame.removeprefix("data: "))
                        for frame in result.text.strip().split("\n\n")
                    ]
                    self.assertEqual(events[-1]["type"], "result")
                    self.assertIs(events[-1]["truncated"], truncated)
                    self.assertEqual(len(events[-1]["data"]), 500)
                    self.assertEqual(events[-1]["data"][-1], {"order_id": 500})
