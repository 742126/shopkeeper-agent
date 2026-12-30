"""
元数据知识库构建脚本入口
"""

import argparse
import asyncio
from pathlib import Path

from app.clients.embedding_client_manager import embedding_client_manager
from app.clients.es_client_manager import es_client_manager
from app.clients.mysql_client_manager import (
    dw_client_manager,
    meta_client_manager,
)
from app.clients.qdrant_client_manager import qdrant_client_manager
from app.core.log import logger
from app.repositories.es.value_es_repository import ValueESRepository
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta.meta_mysql_repository import MetaMySQLRepository
from app.repositories.qdrant.column_qdrant_repository import ColumnQdrantRepository
from app.repositories.qdrant.metric_qdrant_repository import MetricQdrantRepository
from app.services.meta_knowledge_service import MetaKnowledgeService


async def build(config_path: Path):
    try:
        meta_client_manager.init()
        dw_client_manager.init()
        qdrant_client_manager.init()
        embedding_client_manager.init()
        es_client_manager.init()

        async with (
            meta_client_manager.session_factory() as meta_session,
            dw_client_manager.session_factory() as dw_session,
        ):
            dw_repo = DWMySQLRepository(dw_session)
            await dw_repo.init_data()
            logger.info("DW 数据已初始化")

            meta_mysql_repository = MetaMySQLRepository(meta_session)
            await meta_mysql_repository.init_schema()
            logger.info("Meta 表结构已创建")

            column_qdrant_repository = ColumnQdrantRepository(
                qdrant_client_manager.client
            )
            embedding_client = embedding_client_manager.client
            value_es_repository = ValueESRepository(es_client_manager.client)
            metric_qdrant_repository = MetricQdrantRepository(
                qdrant_client_manager.client
            )

            meta_knowledge_service = MetaKnowledgeService(
                meta_mysql_repository=meta_mysql_repository,
                dw_mysql_repository=dw_repo,
                column_qdrant_repository=column_qdrant_repository,
                embedding_client=embedding_client,
                value_es_repository=value_es_repository,
                metric_qdrant_repository=metric_qdrant_repository,
            )

            await meta_knowledge_service.build(config_path)
            logger.info("元数据知识库构建完成！")

    finally:
        await qdrant_client_manager.close()
        await es_client_manager.close()
        await meta_client_manager.close()
        await dw_client_manager.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("-c", "--conf", required=True)
    args = parser.parse_args()
    asyncio.run(build(Path(args.conf)))
