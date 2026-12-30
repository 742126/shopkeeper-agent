"""
Qdrant 客户端管理器（本地模式）
"""

from typing import Optional

from qdrant_client import AsyncQdrantClient

from app.clients.mysql_client_manager import DATA
from app.conf.app_config import QdrantConfig, app_config


class QdrantClientManager:
    def __init__(self, config: QdrantConfig):
        self.client: Optional[AsyncQdrantClient] = None
        self.config = config

    def init(self):
        self.client = AsyncQdrantClient(path=str(DATA / "qdrant"))

    async def close(self):
        if self.client:
            await self.client.close()


qdrant_client_manager = QdrantClientManager(app_config.qdrant)
