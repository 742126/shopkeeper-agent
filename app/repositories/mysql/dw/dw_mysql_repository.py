"""Read-only queries for the sample order warehouse."""

import re
from pathlib import Path

import aiosqlite
import sqlglot
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlglot import exp

from app.clients.mysql_client_manager import DATA, MODE

TABLES = {"fact_order", "dim_date", "dim_region", "dim_customer", "dim_product"}


def check_query(sql, dialect):
    # Defense in depth. The database must enforce read-only access as well.
    if not sql.strip() or "/*" in sql or "@" in sql:
        raise ValueError("Only plain read queries are supported")
    statements = sqlglot.parse(sql, read=dialect)
    if len(statements) != 1 or not isinstance(statements[0], (exp.Select, exp.Union)):
        raise ValueError("Expected a single SELECT")
    tree = statements[0]
    aliases = {cte.alias for cte in tree.find_all(exp.CTE)}
    tables = list(tree.find_all(exp.Table))
    if not tables or any(
        t.db or t.catalog or t.name not in TABLES | aliases for t in tables
    ):
        raise ValueError("Query must use the sample warehouse tables")
    for node in tree.walk():
        if isinstance(node, (exp.DDL, exp.DML, exp.Into, exp.Lock, exp.Command)) or (
            isinstance(node, exp.Func)
            and node.name.upper()
            in {
                "LOAD_FILE",
                "LOAD_EXTENSION",
                "SLEEP",
                "BENCHMARK",
                "GET_LOCK",
                "RELEASE_LOCK",
            }
        ):
            raise ValueError("Unsupported operation")


class DWMySQLRepository:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.dialect = session.get_bind().dialect.name

    async def init_data(self):
        if MODE != "local":
            return
        script = Path(__file__).resolve().parents[4] / "data" / "dw_init.sql"
        async with aiosqlite.connect(DATA / "dw.db") as db:
            existing = await db.execute_fetchall(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
            if not existing:
                await db.executescript(
                    "BEGIN;\n" + script.read_text(encoding="utf-8") + "\nCOMMIT;"
                )

    async def get_column_types(self, table_name):
        conn = await self.session.connection()
        cols = await conn.run_sync(lambda c: inspect(c).get_columns(table_name))
        return {c["name"]: str(c["type"]) for c in cols}

    async def get_column_values(self, table_name, column_name, limit=10):
        if table_name not in TABLES or not re.fullmatch(r"[a-zA-Z_]\w*", column_name):
            raise ValueError("Invalid identifier")
        sql = f"SELECT DISTINCT `{column_name}` FROM `{table_name}` WHERE `{column_name}` IS NOT NULL ORDER BY 1"
        if limit is not None:
            sql += f" LIMIT {int(limit)}"
        rows = await self.session.execute(text(sql))
        return [
            v if isinstance(v, (int, str, float)) else str(v) for v in rows.scalars()
        ]

    async def get_db_info(self):
        version = "sqlite_version()" if self.dialect == "sqlite" else "VERSION()"
        return {
            "dialect": self.dialect,
            "version": await self.session.scalar(text("SELECT " + version)),
        }

    async def get_date_range(self):
        row = (
            await self.session.execute(
                text("SELECT MIN(date_id), MAX(date_id) FROM fact_order")
            )
        ).one()
        return tuple(row)

    async def validate(self, sql):
        check_query(sql, self.dialect)
        await self.session.execute(text(f"EXPLAIN {sql}"))

    async def run(self, sql):
        check_query(sql, self.dialect)
        result = await self.session.execute(text(sql))
        return [dict(row) for row in result.mappings()]
