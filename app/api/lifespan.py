"""
FastAPI 应用生命周期管理
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.clients.embedding_client_manager import embedding_client_manager
from app.clients.es_client_manager import es_client_manager
from app.clients.mysql_client_manager import (
    dw_client_manager,
    meta_client_manager,
)
from app.clients.qdrant_client_manager import qdrant_client_manager
from app.core.log import logger
from app.repositories.mysql.meta.meta_mysql_repository import MetaMySQLRepository


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        qdrant_client_manager.init()
        embedding_client_manager.init()
        es_client_manager.init()
        meta_client_manager.init()
        dw_client_manager.init()

        async with meta_client_manager.session_factory() as session:
            repo = MetaMySQLRepository(session)
            await repo.init_schema()
        logger.info("应用启动完成，所有服务已就绪")

        yield

    finally:
        await qdrant_client_manager.close()
        await es_client_manager.close()
        await meta_client_manager.close()
        await dw_client_manager.close()
