"""Use ES in the services profile, an embedded vector store otherwise."""

import httpx
from qdrant_client import AsyncQdrantClient

from app.clients.mysql_client_manager import DATA, MODE
from app.conf.app_config import app_config


class ValueSearchClientManager:
    client = None

    def init(self):
        if MODE == "services":
            cfg = app_config.es
            self.client = httpx.AsyncClient(
                base_url=f"http://{cfg.host}:{cfg.port}", timeout=20, trust_env=False
            )
        else:
            self.client = AsyncQdrantClient(path=str(DATA / "values"))

    async def close(self):
        if isinstance(self.client, httpx.AsyncClient):
            await self.client.aclose()
        elif self.client:
            await self.client.close()


es_client_manager = ValueSearchClientManager()
