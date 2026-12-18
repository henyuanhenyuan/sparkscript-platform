"""Embedding vectors must map one-to-one to their original input texts."""
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app.core import llm
from app.core.errors import ApiError


class EmbeddingResponseTests(unittest.IsolatedAsyncioTestCase):
    async def embed_response(self, rows):
        config = {"provider": "openai-compatible", "baseUrl": "http://model.test/v1",
                  "embedModel": "embedding", "apiKey": ""}

        def respond(request):
            self.assertEqual(request.url.path, "/v1/embeddings")
            return httpx.Response(200, json={"data": rows})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            with patch.object(llm, "_http", return_value=client), \
                 patch.object(llm, "effective_llm_config", AsyncMock(return_value=config)):
                return await llm.embed(["first text", "second text"])

    async def test_response_order_is_restored_from_input_indices(self):
        self.assertEqual(await self.embed_response([
            {"index": 1, "embedding": [0.0, 1.0]},
            {"index": 0, "embedding": [1.0, 0.0]},
        ]), [[1.0, 0.0], [0.0, 1.0]])

    async def test_duplicate_missing_or_out_of_range_indices_are_rejected(self):
        for indices in ([0, 0], [0, 2], [-1, 0], [None, 1]):
            with self.subTest(indices=indices):
                rows = [{"index": i, "embedding": [float(n), 1.0]} for n, i in enumerate(indices)]
                with self.assertRaises(ApiError) as raised:
                    await self.embed_response(rows)
                self.assertEqual(raised.exception.status, 503)
