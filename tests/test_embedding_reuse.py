import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from app.clients.request_embeddings import RequestEmbeddings
from app.repositories.es.value_es_repository import ValueESRepository
from app.services.query_service import QueryService


class EmbeddingReuseTests(unittest.IsolatedAsyncioTestCase):
    async def test_equal_terms_share_work_and_return_independent_lists(self):
        client = AsyncMock()
        client.aembed_query.return_value = [0.1, 0.2]
        async with RequestEmbeddings(client) as scope:
            vectors = await asyncio.gather(
                *(scope.aembed_query("GMV") for _ in range(3))
            )
            vectors[0][0] = 9.0
            self.assertEqual(vectors[1][0], 0.1)
            self.assertEqual((await scope.aembed_query("GMV"))[0], 0.1)
            client.aembed_query.assert_awaited_once_with("GMV")
            await scope.aembed_query("gmv")
            self.assertEqual(client.aembed_query.await_count, 2)
        with self.assertRaises(RuntimeError):
            await scope.aembed_query("GMV")

    async def test_shared_error_allows_retry(self):
        client = AsyncMock()
        client.aembed_query.side_effect = [TimeoutError(), [1.0]]
        async with RequestEmbeddings(client) as scope:
            results = await asyncio.gather(
                scope.aembed_query("华东"),
                scope.aembed_query("华东"),
                return_exceptions=True,
            )
            self.assertTrue(all(isinstance(exc, TimeoutError) for exc in results))
            self.assertEqual(await scope.aembed_query("华东"), [1.0])
        self.assertEqual(client.aembed_query.await_count, 2)

    async def test_cancelled_waiter_does_not_cancel_sibling(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def encode(_):
            started.set()
            await release.wait()
            return [2.0]

        client = SimpleNamespace(aembed_query=AsyncMock(side_effect=encode))
        async with RequestEmbeddings(client) as scope:
            first = asyncio.create_task(scope.aembed_query("华南"))
            await started.wait()
            sibling = asyncio.create_task(scope.aembed_query("华南"))
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            release.set()
            self.assertEqual(await sibling, [2.0])
        client.aembed_query.assert_awaited_once()

    async def test_scope_exit_cancels_unfinished_encoder(self):
        started, stopped = asyncio.Event(), asyncio.Event()

        async def encode(_):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        async with RequestEmbeddings(SimpleNamespace(aembed_query=encode)) as scope:
            pending = asyncio.create_task(scope.aembed_query("华南"))
            await started.wait()
        self.assertTrue(stopped.is_set())
        with self.assertRaises(asyncio.CancelledError):
            await pending

    async def test_graph_scopes_isolate_identical_requests_including_value_search(self):
        encoder = AsyncMock()
        encoder.aembed_query.return_value = [1.0]
        local_index = AsyncMock()
        local_index.query_points.return_value = SimpleNamespace(points=[])
        repo = ValueESRepository(local_index)
        service = QueryService(None, encoder, None, None, None, repo)

        async def fake_stream(*, input, context, stream_mode):
            scoped = context["embedding_client"]
            await asyncio.gather(
                scoped.aembed_query("华东"),
                context["value_es_repository"].search("华东", embedding_client=scoped),
            )
            yield {"type": "result"}

        async def query():
            return [event async for event in service.query("华东")]

        with patch("app.services.query_service.graph.astream", new=fake_stream):
            await asyncio.gather(query(), query())
        self.assertEqual(encoder.aembed_query.await_count, 2)
        self.assertEqual(local_index.query_points.await_count, 2)

    async def test_es_text_route_does_not_encode(self):
        encoder = AsyncMock()
        transport = httpx.MockTransport(
            lambda req: httpx.Response(200, json={"hits": {"hits": []}})
        )
        async with httpx.AsyncClient(base_url="http://test", transport=transport) as es:
            rows = await ValueESRepository(es).search("华南", embedding_client=encoder)
        self.assertEqual(rows, [])
        encoder.aembed_query.assert_not_called()
