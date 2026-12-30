"""
Embedding 客户端管理器（本地模式）

使用 SentenceTransformers 加载本地 BGE-small-zh-v1.5 模型，
无需部署 TEI 服务，零外部依赖。
"""

from typing import Optional

from langchain_huggingface import HuggingFaceEmbeddings

from app.conf.app_config import EmbeddingConfig, app_config


class EmbeddingClientManager:
    """管理本地 Embedding 模型的初始化与复用"""

    def __init__(self, config: EmbeddingConfig):
        self.client: Optional[HuggingFaceEmbeddings] = None
        self.config = config

    def init(self):
        """加载本地 SentenceTransformer 模型"""
        self.client = HuggingFaceEmbeddings(
            model_name=self.config.model,
            model_kwargs={"device": "cpu"},
            encode_kwargs={"normalize_embeddings": True},
        )


embedding_client_manager = EmbeddingClientManager(app_config.embedding)

if __name__ == "__main__":
    import asyncio

    embedding_client_manager.init()
    client = embedding_client_manager.client

    async def test():
        text = "深度学习是什么？"
        result = await client.aembed_query(text)
        print(f"Embedding dim: {len(result)}, first 3: {result[:3]}")

    asyncio.run(test())
