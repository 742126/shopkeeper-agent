"""Dimension value retrieval via ES text search or local Qdrant."""

import json
import uuid
from dataclasses import asdict

import httpx
from qdrant_client import AsyncQdrantClient, models
from qdrant_client.models import Distance, PointStruct

from app.clients.embedding_client_manager import embedding_client_manager
from app.clients.request_embeddings import QueryEncoder
from app.conf.app_config import app_config
from app.entities.value_info import ValueInfo


class ValueESRepository:
    """负责字段取值索引的创建、写入和检索"""

    collection_name = "value_index"

    def __init__(self, client: AsyncQdrantClient | httpx.AsyncClient):
        self.client = client
        self.es = isinstance(client, httpx.AsyncClient)
        self.path = "/" + app_config.es.index_name

    async def ensure_collection(self):
        """确保取值索引 collection 已存在"""
        if self.es:
            response = await self.client.head(self.path)
            if response.status_code == 404:
                fields = {
                    "id": {"type": "keyword"},
                    "column_id": {"type": "keyword"},
                    "value": {"type": "text", "fields": {"raw": {"type": "keyword"}}},
                }
                response = await self.client.put(
                    self.path, json={"mappings": {"properties": fields}}
                )
            response.raise_for_status()
            return
        if not await self.client.collection_exists(self.collection_name):
            await self.client.create_collection(
                collection_name=self.collection_name,
                vectors_config=models.VectorParams(
                    size=app_config.qdrant.embedding_size,
                    distance=Distance.COSINE,
                ),
            )

    async def index(self, values: list[ValueInfo], batch_size=100):
        for i in range(0, len(values), batch_size):
            batch = values[i : i + batch_size]
            ids = [str(uuid.uuid5(uuid.NAMESPACE_URL, v.id)) for v in batch]
            if self.es:
                lines = []
                for key, value in zip(ids, batch):
                    lines.append(json.dumps({"index": {"_id": key}}))
                    lines.append(json.dumps(asdict(value), ensure_ascii=False))
                response = await self.client.post(
                    self.path + "/_bulk?refresh=wait_for",
                    content=("\n".join(lines) + "\n").encode(),
                    headers={"Content-Type": "application/x-ndjson"},
                )
                response.raise_for_status()
                if response.json()["errors"]:
                    raise RuntimeError(
                        "Elasticsearch bulk indexing failed for one or more values"
                    )
            else:
                vectors = await embedding_client_manager.client.aembed_documents(
                    [v.value for v in batch]
                )
                points = [
                    PointStruct(id=k, vector=x, payload=asdict(v))
                    for k, x, v in zip(ids, vectors, batch, strict=True)
                ]
                await self.client.upsert(
                    collection_name=self.collection_name, points=points
                )

    async def search(
        self,
        keyword: str,
        score_threshold: float = 0.6,
        limit: int = 20,
        *,
        embedding_client: QueryEncoder | None = None,
    ) -> list[ValueInfo]:
        """ES 精确匹配加全文检索，或本地向量召回"""
        if self.es:
            clauses = [
                {"term": {"value.raw": {"value": keyword, "boost": 5}}},
                {"match": {"value": {"query": keyword, "operator": "and"}}},
            ]
            response = await self.client.post(
                self.path + "/_search",
                json={
                    "size": limit,
                    "query": {"bool": {"should": clauses, "minimum_should_match": 1}},
                },
            )
            response.raise_for_status()
            return [
                ValueInfo(**hit["_source"]) for hit in response.json()["hits"]["hits"]
            ]

        encoder = (
            embedding_client
            if embedding_client is not None
            else embedding_client_manager.client
        )
        embedding = await encoder.aembed_query(keyword)
        result = await self.client.query_points(
            collection_name=self.collection_name,
            query=embedding,
            limit=limit,
            score_threshold=score_threshold,
        )
        return [ValueInfo(**point.payload) for point in result.points]
