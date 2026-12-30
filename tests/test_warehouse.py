import json
import unittest
from pathlib import Path

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.entities.value_info import ValueInfo
from app.repositories.es.value_es_repository import ValueESRepository
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository, check_query


class Warehouse(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite://")
        async with self.engine.connect() as conn:
            raw = await conn.get_raw_connection()
            await raw.driver_connection.executescript(
                Path("data/dw_init.sql").read_text("utf-8")
            )
        self.session = async_sessionmaker(self.engine)()
        self.repo = DWMySQLRepository(self.session)

    async def asyncTearDown(self):
        await self.session.close()
        await self.engine.dispose()

    async def test_aggregate(self):
        sql = """SELECT COUNT(*) AS n, SUM(order_amount) AS gmv, ROUND(AVG(order_amount),2) AS aov
                 FROM fact_order JOIN dim_region USING(region_id)
                 WHERE region_name='华东' AND date_id BETWEEN 20250301 AND 20250331"""
        await self.repo.validate(sql)
        self.assertEqual(
            await self.repo.run(sql), [{"n": 17, "gmv": 27011, "aov": 1588.88}]
        )

    async def test_range(self):
        self.assertEqual(await self.repo.get_date_range(), (20250101, 20250331))

    async def test_complete_dictionary(self):
        values = self.repo.get_column_values
        self.assertEqual(len(await values("dim_customer", "customer_name")), 10)
        self.assertEqual(len(await values("dim_customer", "customer_name", None)), 20)

    async def test_guards_both_entrypoints(self):
        for fn in (self.repo.validate, self.repo.run):
            for bad in [
                "DELETE FROM fact_order",
                "SELECT * FROM fact_order; SELECT 2",
                "SELECT * FROM meta.column_info",
                "SELECT * FROM sqlite_master",
                "UPDATE fact_order SET order_amount=0",
            ]:
                with self.assertRaises(ValueError):
                    await fn(bad)
        self.assertEqual(
            await self.session.scalar(text("SELECT COUNT(*) FROM fact_order")), 112
        )

    async def test_mysql_dialect(self):
        check_query(
            "WITH t AS (SELECT order_id FROM fact_order) SELECT COUNT(*) FROM t",
            "mysql",
        )
        with self.assertRaises(ValueError):
            check_query("SELECT * FROM fact_order FOR UPDATE", "mysql")

    async def test_unknown_column(self):
        from sqlalchemy.exc import OperationalError

        with self.assertRaises(OperationalError):
            await self.repo.validate("SELECT unknown_field FROM fact_order")


class ValueIndex(unittest.IsolatedAsyncioTestCase):
    async def test_es_roundtrip_contract(self):
        ids = []
        item = ValueInfo(
            "dim_region.region_name.华东", "华东", "dim_region.region_name"
        )

        def handle(req):
            if req.method == "HEAD":
                return httpx.Response(404)
            if req.method == "PUT":
                self.assertIn(
                    "raw",
                    json.loads(req.content)["mappings"]["properties"]["value"][
                        "fields"
                    ],
                )
                return httpx.Response(200)
            if req.url.path.endswith("/_bulk"):
                key, doc = map(json.loads, req.content.splitlines())
                ids.append(key["index"]["_id"])
                self.assertEqual(doc, vars(item))
                return httpx.Response(200, json={"errors": False})
            query = json.loads(req.content)["query"]["bool"]["should"]
            self.assertEqual(query[0]["term"]["value.raw"]["value"], "华东")
            self.assertIn("match", query[1])
            return httpx.Response(
                200, json={"hits": {"hits": [{"_source": vars(item)}]}}
            )

        async with httpx.AsyncClient(
            base_url="http://test", transport=httpx.MockTransport(handle)
        ) as client:
            repo = ValueESRepository(client)
            await repo.ensure_collection()
            await repo.index([item])
            await repo.index([item])
            self.assertEqual(ids[0], ids[1])
            self.assertEqual(await repo.search("华东"), [item])

    async def test_partial_bulk_failure(self):
        async with httpx.AsyncClient(
            base_url="http://test",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"errors": True})
            ),
        ) as client:
            with self.assertRaises(RuntimeError):
                await ValueESRepository(client).index([ValueInfo("a", "1", "x")])


class FixtureChecks(unittest.TestCase):
    def test_index_coverage(self):
        import sqlite3

        import yaml

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript(Path("data/dw_init.sql").read_text("utf-8"))
        config = yaml.safe_load(Path("conf/meta_config.yaml").read_text("utf-8"))
        counts = []
        for table in config["tables"]:
            for col in table["columns"]:
                if col["sync"] and col["role"] == "dimension":
                    sql = f"SELECT COUNT(DISTINCT {col['name']}) FROM {table['name']}"
                    counts.append(db.execute(sql).fetchone()[0])
        self.assertEqual(
            (len(counts), sum(min(n, 10) for n in counts), sum(counts)), (10, 58, 74)
        )

    def test_frontend_event_names(self):
        import re

        page = Path("frontend/src/components/StepRail.tsx").read_text(encoding="utf-8")
        labels = set(re.findall(r'step: "([^"]+)"', page))
        emitted = set()
        for path in Path("app/agent/nodes").glob("*.py"):
            emitted.update(
                re.findall(r'step = "([^"]+)"', path.read_text(encoding="utf-8"))
            )
        self.assertEqual(len(labels), 12)
        self.assertEqual(labels, emitted)
