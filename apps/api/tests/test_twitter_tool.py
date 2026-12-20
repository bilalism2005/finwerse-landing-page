"""Run without a database, an API account or a network connection."""
import os
import runpy
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import httpx


class TwitterToolTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # The other tools import database models at module level.
        with patch.dict(sys.modules, {"models": Mock(), "sqlalchemy": Mock(), "sqlalchemy.orm": Mock()}):
            tools = runpy.run_path(str(Path(__file__).parents[1] / "services/tools.py"))
        self.search = tools["tool_twitter"]
        self.enterContext(patch.dict(os.environ, TWITTER_API_KEY="legacy",
                                     X_SEARCH_ORIGIN="https://search.example/", X_SEARCH_KEY="new"))
        self.requests = []
        self.response = httpx.Response(200, json={"tweets": []})

        def respond(request):
            self.requests.append(request)
            return self.response

        client = httpx.AsyncClient
        self.enterContext(patch.object(
            httpx, "AsyncClient",
            side_effect=lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs),
        ))

    async def test_stock_query_and_local_limit(self):
        tweet = {"text": "outlook", "author": {"userName": "desk"}, "createdAt": "today"}
        self.response = httpx.Response(200, json={"tweets": [tweet] * 7, "has_next_page": True})
        result = await self.search("abc")
        request, = self.requests
        self.assertEqual(request.url.host, "search.example")
        self.assertEqual(request.url.path, "/twitter/tweet/advanced_search")
        self.assertEqual(request.headers["x-api-key"], "new")
        self.assertEqual(request.url.params["query"], "$ABC OR ABC stock")
        self.assertEqual(request.url.params["queryType"], "Latest")
        self.assertEqual(result["tweets"], [{"text": "outlook", "author": "desk", "created_at": "today"}] * 5)

    async def test_invalid_settings_never_fall_back_to_server_key(self):
        for origin, key in [("https://search.example", ""), ("", "new"), ("http://x.example", "new"),
                            ("https://user@x.example", "new"), ("https://x.example/path", "new")]:
            with patch.dict(os.environ, X_SEARCH_ORIGIN=origin, X_SEARCH_KEY=key):
                self.assertIn("error", await self.search("ABC"))
        self.assertFalse(self.requests)

    async def test_retired_host_does_not_forward_response_to_chat(self):
        self.response = httpx.Response(410, text="private provider response")
        with patch.dict(os.environ, X_SEARCH_ORIGIN="", X_SEARCH_KEY=""):
            result = await self.search("ABC")
        request, = self.requests
        self.assertEqual(request.url.host, "api.twitterapi.io")
        self.assertEqual(request.headers["x-api-key"], "legacy")
        self.assertIn("410", result["error"])
        self.assertNotIn("private", result["error"])

    async def test_provider_error_is_not_empty_sentiment(self):
        self.response = httpx.Response(200, json={"status": "error", "tweets": []})
        self.assertIn("error", await self.search("ABC"))


if __name__ == "__main__":
    unittest.main()
