"""
元数据知识构建服务
"""

import uuid
from dataclasses import asdict
from pathlib import Path

from langchain_huggingface import HuggingFaceEmbeddings
from omegaconf import OmegaConf

from app.conf.meta_config import MetaConfig
from app.core.log import logger
from app.entities.column_info import ColumnInfo
from app.entities.column_metric import ColumnMetric
from app.entities.metric_info import MetricInfo
from app.entities.table_info import TableInfo
from app.entities.value_info import ValueInfo
from app.repositories.es.value_es_repository import ValueESRepository
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta.meta_mysql_repository import MetaMySQLRepository
from app.repositories.qdrant.column_qdrant_repository import ColumnQdrantRepository
from app.repositories.qdrant.metric_qdrant_repository import MetricQdrantRepository


class MetaKnowledgeService:
    """负责串联元数据知识库构建流程的应用服务"""

    def __init__(
        self,
        meta_mysql_repository: MetaMySQLRepository,
        dw_mysql_repository: DWMySQLRepository,
        column_qdrant_repository: ColumnQdrantRepository,
        embedding_client: HuggingFaceEmbeddings,
        value_es_repository: ValueESRepository,
        metric_qdrant_repository: MetricQdrantRepository,
    ):
        self.meta_mysql_repository = meta_mysql_repository
        self.dw_mysql_repository = dw_mysql_repository
        self.column_qdrant_repository = column_qdrant_repository
        self.embedding_client = embedding_client
        self.value_es_repository = value_es_repository
        self.metric_qdrant_repository = metric_qdrant_repository

    async def _save_tables_to_meta_db(
        self, meta_config: MetaConfig
    ) -> list[ColumnInfo]:
        table_infos: list[TableInfo] = []
        column_infos: list[ColumnInfo] = []

        for table in meta_config.tables:
            table_info = TableInfo(
                id=table.name,
                name=table.name,
                role=table.role,
                description=table.description,
            )
            table_infos.append(table_info)
            column_types = await self.dw_mysql_repository.get_column_types(table.name)

            for column in table.columns:
                column_values = await self.dw_mysql_repository.get_column_values(
                    table.name, column.name
                )
                column_info = ColumnInfo(
                    id=f"{table.name}.{column.name}",
                    name=column.name,
                    type=column_types[column.name],
                    role=column.role,
                    examples=column_values,
                    description=column.description,
                    alias=column.alias,
                    table_id=table.name,
                )
                column_infos.append(column_info)

        async with self.meta_mysql_repository.session.begin():
            await self.meta_mysql_repository.save_table_infos(table_infos)
            await self.meta_mysql_repository.save_column_infos(column_infos)

        return column_infos

    async def _save_column_info_to_qdrant(self, column_infos: list[ColumnInfo]):
        await self.column_qdrant_repository.ensure_collection()
        points: list[dict] = []
        for ci in column_infos:
            points.append(
                {
                    "embedding_text": f"{ci.name} {ci.description}",
                    "payload": asdict(ci),
                }
            )
            for alias in ci.alias:
                points.append(
                    {
                        "embedding_text": alias,
                        "payload": asdict(ci),
                    }
                )

        embeddings: list[list[float]] = []
        texts = [str(p["embedding_text"]) for p in points]
        for i in range(0, len(texts), 20):
            batch = texts[i : i + 20]
            batch_embeddings = await self.embedding_client.aembed_documents(batch)
            embeddings.extend(batch_embeddings)

        ids = [
            str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL, p["payload"]["id"] + "\n" + p["embedding_text"]
                )
            )
            for p in points
        ]
        payloads = [p["payload"] for p in points]
        await self.column_qdrant_repository.upsert(ids, embeddings, payloads)

    async def _save_dimension_values(self, meta_config: MetaConfig):
        await self.value_es_repository.ensure_collection()
        entries = []
        for table in meta_config.tables:
            for col in table.columns:
                if col.sync and col.role == "dimension":
                    # Field examples are capped at ten. The searchable dictionary must not be.
                    values = await self.dw_mysql_repository.get_column_values(
                        table.name, col.name, limit=None
                    )
                    key = f"{table.name}.{col.name}"
                    entries.extend(
                        ValueInfo(id=f"{key}.{v}", value=str(v), column_id=key)
                        for v in values
                    )
        await self.value_es_repository.index(entries)
        logger.info("同步 {} 条维度取值", len(entries))

    async def _save_metrics_to_meta_db(
        self, meta_config: MetaConfig
    ) -> list[MetricInfo]:
        metric_infos: list[MetricInfo] = []
        column_metrics: list[ColumnMetric] = []

        for metric in meta_config.metrics:
            metric_info = MetricInfo(
                id=metric.name,
                name=metric.name,
                description=metric.description,
                relevant_columns=metric.relevant_columns,
                alias=metric.alias,
            )
            metric_infos.append(metric_info)
            for col in metric.relevant_columns:
                column_metrics.append(
                    ColumnMetric(column_id=col, metric_id=metric.name)
                )

        async with self.meta_mysql_repository.session.begin():
            await self.meta_mysql_repository.save_metric_infos(metric_infos)
            await self.meta_mysql_repository.save_column_metrics(column_metrics)

        return metric_infos

    async def _save_metrics_to_qdrant(self, metric_infos: list[MetricInfo]):
        await self.metric_qdrant_repository.ensure_collection()

        points: list[dict] = []
        for mi in metric_infos:
            points.append(
                {
                    "embedding_text": mi.name,
                    "payload": asdict(mi),
                }
            )
            points.append(
                {
                    "embedding_text": mi.description,
                    "payload": asdict(mi),
                }
            )
            for alias in mi.alias:
                points.append(
                    {
                        "embedding_text": alias,
                        "payload": asdict(mi),
                    }
                )

        embeddings: list[list[float]] = []
        texts = [str(p["embedding_text"]) for p in points]
        for i in range(0, len(texts), 20):
            batch = texts[i : i + 20]
            batch_embeddings = await self.embedding_client.aembed_documents(batch)
            embeddings.extend(batch_embeddings)

        ids = [
            str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL, p["payload"]["id"] + "\n" + p["embedding_text"]
                )
            )
            for p in points
        ]
        payloads = [p["payload"] for p in points]
        await self.metric_qdrant_repository.upsert(ids, embeddings, payloads)

    async def build(self, config_path: Path):
        context = OmegaConf.load(config_path)
        schema = OmegaConf.structured(MetaConfig)
        meta_config: MetaConfig = OmegaConf.to_object(OmegaConf.merge(schema, context))

        if meta_config.tables:
            column_infos = await self._save_tables_to_meta_db(meta_config)
            logger.info("表信息和字段信息已保存到 元数据库")
            await self._save_column_info_to_qdrant(column_infos)
            logger.info("字段向量索引已建立")
            await self._save_dimension_values(meta_config)
            logger.info("字段取值索引已建立")

        if meta_config.metrics:
            metric_infos = await self._save_metrics_to_meta_db(meta_config)
            logger.info("指标信息已保存到数据库")
            await self._save_metrics_to_qdrant(metric_infos)
            logger.info("指标向量索引已建立")
