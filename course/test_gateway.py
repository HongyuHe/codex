"""Exercise admission and settlement with a loopback Responses provider."""

import asyncio
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from lab.agent import Agent
from lab.config import Account
from lab.gateway import Gateway
from lab.store import Journal, Store


def frame(kind, usage=None):
    event = {"type": kind, "response": {"id": "resp_fixture", "usage": usage}}
    return f"event: {kind}\ndata: {json.dumps(event)}\n\n".encode()


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.count_started = asyncio.Event()
        self.allow_count = asyncio.Event()
        self.allow_count.set()
        self.finish = asyncio.Event()
        self.finish.set()
        self.calls = 0
        self.status = 200
        self.final = frame(
            "response.completed", {"input_tokens": 20, "output_tokens": 7, "total_tokens": 27}
        )
        self.user = Account("maya", "Maya", 100, 130)
        self.settings = SimpleNamespace(
            lab="lab",
            model="course-model",
            api_key="fixture",
            demo=False,
            output_cap=100,
            capture_input=False,
            capture_edits=False,
            data=Path("."),
        )
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)
        provider = web.Application()
        provider.router.add_post("/responses/input_tokens", self.count)
        provider.router.add_post("/responses", self.generate)
        upstream = TestServer(provider)
        await upstream.start_server()
        self.addAsyncCleanup(upstream.close)
        self.gateway = Gateway(self.settings, self.store, str(upstream.make_url("/")).rstrip("/"))
        await self.gateway.start()
        self.addAsyncCleanup(self.gateway.close)
        self.client = ClientSession()
        self.addAsyncCleanup(self.client.close)
        self.agent = self.new_agent()

    def new_agent(self):
        journal = Journal(self.store, self.settings, self.user)
        agent = Agent(self.gateway, self.user, journal, AsyncMock())
        self.gateway.register(agent)
        return agent

    def post(self, agent):
        return self.client.post(
            self.gateway.url + "/responses",
            headers={"Authorization": "Bearer " + agent.token},
            json={"model": self.settings.model, "input": []},
        )

    async def count(self, request):
        self.count_started.set()
        await self.allow_count.wait()
        return web.json_response({"input_tokens": 20})

    async def generate(self, request):
        self.calls += 1
        if self.status != 200:
            return web.Response(status=self.status)
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(frame("response.created"))
        await self.finish.wait()
        await response.write(self.final)
        return response

    def charge(self):
        row = self.store.db.execute(
            "SELECT tokens,status,response FROM charges ORDER BY id DESC"
        ).fetchone()
        return tuple(row) if row else None

    async def test_stop_during_startup_prevents_the_turn(self):
        self.agent.start = AsyncMock(side_effect=self.agent.interrupt)
        self.agent.call = AsyncMock()
        await self.agent.ask("MSP", "hello", "")
        self.agent.call.assert_not_called()
        self.assertTrue(self.agent.send.await_args.kwargs["interrupted"])
        self.assertFalse(self.agent.stop_requested)
        self.assertIsNone(self.charge())

    async def test_revocation_during_count_prevents_generation(self):
        self.allow_count.clear()
        pending = asyncio.create_task(self.post(self.agent))
        await asyncio.wait_for(self.count_started.wait(), 2)
        stopped = asyncio.create_task(self.agent.stop())
        await asyncio.sleep(0)
        self.allow_count.set()
        self.assertEqual((await pending).status, 401)
        await stopped
        self.assertIsNone(self.charge())
        self.assertEqual(self.calls, 0)

    async def test_reservation_blocks_other_tabs_and_usage_survives_disconnect(self):
        self.finish.clear()
        response = await self.post(self.agent)
        self.assertEqual(self.charge(), (100, "reserved", None))
        self.assertEqual((await self.post(self.agent)).status, 409)
        self.assertEqual((await self.post(self.new_agent())).status, 403)
        response.close()
        stopped = asyncio.create_task(self.agent.stop())
        await asyncio.sleep(0)
        self.finish.set()
        await stopped
        self.assertEqual(self.charge(), (27, "settled", "resp_fixture"))
        self.assertEqual(self.calls, 1)

    async def test_rejected_request_releases_budget_but_server_failure_holds_it(self):
        self.status = 429
        self.assertEqual((await self.post(self.agent)).status, 502)
        self.assertEqual(self.charge(), (0, "settled", None))
        self.status = 503
        self.assertEqual((await self.post(self.agent)).status, 502)
        self.assertEqual(self.charge(), (100, "unknown", None))

    async def test_first_terminal_usage_is_final(self):
        self.final = frame("response.incomplete", {"total_tokens": 39}) + self.final
        await (await self.post(self.agent)).read()
        self.assertEqual(self.charge(), (39, "settled", "resp_fixture"))
        self.assertIn("ended early", self.agent.problem)

    async def test_truncated_stream_holds_last_known_response(self):
        self.final = b"data: [DONE]\n\n"
        await (await self.post(self.agent)).read()
        self.assertEqual(self.charge(), (100, "unknown", "resp_fixture"))
        self.assertIn("held", self.agent.problem)

    async def test_bad_usage_cannot_release_the_reservation(self):
        self.final = frame(
            "response.completed", {"input_tokens": 20, "output_tokens": 7, "total_tokens": 0}
        )
        await (await self.post(self.agent)).read()
        self.assertEqual(self.charge(), (100, "unknown", "resp_fixture"))
        self.assertIn("held", self.agent.problem)
