"""
元数据库 数据库 仓库

负责把元数据业务实体持久化到 Meta 数据库。
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.entities.column_info import ColumnInfo
from app.entities.column_metric import ColumnMetric
from app.entities.metric_info import MetricInfo
from app.entities.table_info import TableInfo
from app.models.base import Base
from app.models.column_info import ColumnInfoMySQL
from app.models.table_info import TableInfoMySQL
from app.repositories.mysql.meta.mappers.column_info_mapper import ColumnInfoMapper
from app.repositories.mysql.meta.mappers.column_metric_mapper import ColumnMetricMapper
from app.repositories.mysql.meta.mappers.metric_info_mapper import MetricInfoMapper
from app.repositories.mysql.meta.mappers.table_info_mapper import TableInfoMapper


class MetaMySQLRepository:
    """负责把元数据业务实体持久化到 Meta 数据库"""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def init_schema(self):
        """创建所有元数据表（SQLAlchemy ORM）"""
        async with self.session.bind.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def save_table_infos(self, table_infos: list[TableInfo]):
        for ti in table_infos:
            await self.session.merge(TableInfoMapper.to_model(ti))

    async def save_column_infos(self, column_infos: list[ColumnInfo]):
        for ci in column_infos:
            await self.session.merge(ColumnInfoMapper.to_model(ci))

    async def save_metric_infos(self, metric_infos: list[MetricInfo]):
        for mi in metric_infos:
            await self.session.merge(MetricInfoMapper.to_model(mi))

    async def save_column_metrics(self, column_metrics: list[ColumnMetric]):
        for cm in column_metrics:
            await self.session.merge(ColumnMetricMapper.to_model(cm))

    async def get_column_info_by_id(self, id: str) -> ColumnInfo | None:
        ci = await self.session.get(ColumnInfoMySQL, id)
        return ColumnInfoMapper.to_entity(ci) if ci else None

    async def get_table_info_by_id(self, id: str) -> TableInfo | None:
        ti = await self.session.get(TableInfoMySQL, id)
        return TableInfoMapper.to_entity(ti) if ti else None

    async def get_key_columns_by_table_id(self, table_id: str) -> list[ColumnInfo]:
        stmt = select(ColumnInfoMySQL).where(
            ColumnInfoMySQL.table_id == table_id,
            ColumnInfoMySQL.role.in_(["primary_key", "foreign_key"]),
        )
        return [
            ColumnInfoMapper.to_entity(col) for col in await self.session.scalars(stmt)
        ]
