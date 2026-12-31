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
MAX_RESULT_ROWS = 500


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
    return tree


def _row_count(clause):
    """Only ordinary literal LIMIT/OFFSET have unambiguous row semantics."""
    value = clause.expression
    if (
        not isinstance(value, exp.Literal)
        or value.is_string
        or not re.fullmatch(r"[0-9]+", value.this)
        or clause.expressions
        or clause.args.get("limit_options")
    ):
        raise ValueError("Expected a non-negative integer LIMIT or OFFSET")
    return int(value.this)


def prepare_sql(sql: str, dialect: str) -> str:
    """Bound the final result only. One extra row distinguishes 500 from >500."""
    tree = check_query(sql, dialect)
    limit = tree.args.get("limit")
    offset = tree.args.get("offset")
    if offset is not None:
        if limit is None or not isinstance(offset, exp.Offset):
            raise ValueError("OFFSET requires a literal LIMIT")
        _row_count(offset)

    probe = MAX_RESULT_ROWS + 1
    if limit is None:
        # A new line keeps the cap outside any trailing line comment.
        bounded = sql.rstrip().removesuffix(";") + f"\nLIMIT {probe}"
    else:
        if not isinstance(limit, exp.Limit):
            raise ValueError("Unsupported row limit")
        if _row_count(limit) <= probe:
            return sql
        # Only replace the outer count, even for LIMIT offset,count. Reprinting
        # the whole AST could change unaliased column names or dialect syntax.
        count = limit.expression
        start, end = count.meta.get("start"), count.meta.get("end")
        if start is None or end is None or sql[start : end + 1] != count.this:
            raise ValueError("Cannot locate LIMIT count")
        bounded = sql[:start] + str(probe) + sql[end + 1 :]

    outer = check_query(bounded, dialect).args.get("limit")
    if not isinstance(outer, exp.Limit) or _row_count(outer) != probe:
        raise ValueError("Cannot enforce result size")
    return bounded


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
        bounded = prepare_sql(sql, self.dialect)
        await self.session.execute(text(f"EXPLAIN {bounded}"))

    async def run_page(self, sql: str) -> tuple[list[dict], bool]:
        bounded = prepare_sql(sql, self.dialect)
        result = await self.session.execute(text(bounded))
        rows = result.mappings().fetchmany(MAX_RESULT_ROWS + 1)
        return [dict(row) for row in rows[:MAX_RESULT_ROWS]], len(
            rows
        ) > MAX_RESULT_ROWS

    async def run(self, sql):
        rows, _ = await self.run_page(sql)
        return rows
