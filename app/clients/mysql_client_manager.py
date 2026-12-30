"""Both profiles share the same repository and session lifecycle."""

import os
from pathlib import Path

from sqlalchemy import URL, event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.conf.app_config import app_config, project_root

MODE = os.getenv("SHOP_MODE", "local")
if MODE not in {"local", "services"}:
    raise ValueError("SHOP_MODE must be local or services")
DATA = Path(os.getenv("SHOP_DATA_DIR", project_root / "data")) / MODE


def readonly(dbapi, _):
    with_cursor = dbapi.cursor()
    try:
        with_cursor.execute(
            "PRAGMA query_only = ON"
            if MODE == "local"
            else "SET SESSION TRANSACTION READ ONLY"
        )
    finally:
        with_cursor.close()


class DatabaseManager:
    def __init__(self, cfg):
        self.cfg = cfg
        self.engine = self.session_factory = None

    def init(self):
        c = self.cfg
        if MODE == "local":
            DATA.mkdir(parents=True, exist_ok=True)
            url = URL.create(
                "sqlite+aiosqlite", database=str(DATA / (c.database + ".db"))
            )
        else:
            if not c.password:
                raise ValueError("Set SHOP_MYSQL_PASSWORD first")
            url = URL.create(
                "mysql+aiomysql",
                username=c.user,
                password=c.password,
                host=c.host,
                port=c.port,
                database=c.database,
                query={"charset": "utf8mb4"},
            )
        self.engine = create_async_engine(url, pool_recycle=1800)
        if c.database == app_config.db_dw.database:
            event.listen(self.engine.sync_engine, "connect", readonly)
        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False)

    async def close(self):
        if self.engine:
            await self.engine.dispose()


meta_client_manager = DatabaseManager(app_config.db_meta)
dw_client_manager = DatabaseManager(app_config.db_dw)
