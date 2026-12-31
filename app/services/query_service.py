"""
问数查询服务（本地模式适配）

负责把 API 层传入的自然语言问题转换成一次 LangGraph 工作流执行。
"""

from langchain_huggingface import HuggingFaceEmbeddings

from app.agent.context import DataAgentContext
from app.agent.graph import graph
from app.agent.state import DataAgentState
from app.clients.request_embeddings import RequestEmbeddings
from app.repositories.es.value_es_repository import ValueESRepository
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta.meta_mysql_repository import MetaMySQLRepository
from app.repositories.qdrant.column_qdrant_repository import ColumnQdrantRepository
from app.repositories.qdrant.metric_qdrant_repository import MetricQdrantRepository
from app.services.session_store import Turn


class QueryService:
    def __init__(
        self,
        meta_mysql_repository: MetaMySQLRepository,
        embedding_client: HuggingFaceEmbeddings,
        dw_mysql_repository: DWMySQLRepository,
        column_qdrant_repository: ColumnQdrantRepository,
        metric_qdrant_repository: MetricQdrantRepository,
        value_es_repository: ValueESRepository,
    ):
        self.meta_mysql_repository = meta_mysql_repository
        self.dw_mysql_repository = dw_mysql_repository
        self.embedding_client = embedding_client
        self.column_qdrant_repository = column_qdrant_repository
        self.metric_qdrant_repository = metric_qdrant_repository
        self.value_es_repository = value_es_repository

    async def query(self, query: str, turn: Turn | None = None):
        state = DataAgentState(query=query)
        if turn and turn.history:
            state["query"] = turn.prompt(query)
            state["retrieval_query"] = " ".join((*turn.history, query))
        async with RequestEmbeddings(self.embedding_client) as encoder:
            context = DataAgentContext(
                column_qdrant_repository=self.column_qdrant_repository,
                embedding_client=encoder,
                metric_qdrant_repository=self.metric_qdrant_repository,
                value_es_repository=self.value_es_repository,
                meta_mysql_repository=self.meta_mysql_repository,
                dw_mysql_repository=self.dw_mysql_repository,
            )
            async for chunk in graph.astream(
                input=state, context=context, stream_mode="custom"
            ):
                yield chunk
