"""Regressions at the boundaries between authentication, usage, and recording."""

import asyncio
import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from aiohttp import ClientSession, WSServerHandshakeError, web
from aiohttp.test_utils import TestClient, TestServer

from lab.agent import Agent
from lab.config import Settings, digest
from lab.server import Server
from lab.store import Journal, QuotaExceeded, Store
from lab.terminal import Reports


def settings(path):
    return Settings(None, 8088, os.environ.get("COURSE_CODEX", "codex"), path, True)


class Quotas(unittest.TestCase):
    def test_reservations_survive_restart_and_cannot_be_spent_twice(self):
        with tempfile.TemporaryDirectory() as td:
            config = settings(td)
            config.lab = "one"
            user = replace(config.accounts["demo"], session_tokens=100, weekly_tokens=110)
            db = Path(td) / "course.sqlite"
            store = Store(db)
            session = Journal(store, config, user)
            charge, outputs = store.reserve(user, "one", session.id, 25, 200)
            self.assertEqual(outputs, 75)
            with self.assertRaises(QuotaExceeded):
                store.reserve(user, "one", session.id, 1, 32)
            store.settle(charge, 60, "resp_1")
            store.settle(charge, 0)
            self.assertEqual(store.balance(user, "one")["session"], 60)
            second = Journal(store, config, user)
            _, outputs = store.reserve(user, "one", second.id, 5, 100)
            self.assertEqual(outputs, 35)
            store.db.close()

            store = Store(db)
            self.addCleanup(store.db.close)
            self.assertEqual(store.balance(user, "one")["session"], 100)
            self.assertEqual(store.find(user, session.id)["status"], "incomplete")
            with self.assertRaises(QuotaExceeded):
                store.reserve(user, "two", second.id, 0, 100)
            self.assertEqual(store.balance(replace(user, user="other"), "one")["weekly"], 0)
            with patch("lab.store.week", return_value="2030-04-08"):
                self.assertEqual(store.balance(user, "one")["weekly"], 0)
                self.assertEqual(store.balance(user, "one")["session"], 100)


class WebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.config = settings(td.name)
        self.account = self.config.accounts["demo"]
        self.config.demo = False
        self.config.accounts = {
            digest("first"): self.account,
            digest("second"): replace(self.account, user="second"),
            digest("staff"): replace(self.account, user="staff", staff=True),
        }
        self.server = Server(self.config)
        self.client = TestClient(TestServer(self.server.app()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.origin = {"Origin": self.config.origin}

    async def login(self, code, consent=True):
        return await self.client.post(
            "/api/login", headers=self.origin, json={"code": code, "consent": consent}
        )

    async def test_permissions_and_origin(self):
        self.assertEqual((await self.client.get("/api/sessions")).status, 401)
        self.assertEqual((await self.login("first", False)).status, 401)
        self.assertEqual((await self.login("unassigned")).status, 401)
        self.assertEqual((await self.login("first")).status, 200)
        with self.assertRaises(WSServerHandshakeError):
            await self.client.ws_connect("/api/live", origin="https://wrong.example")
        journal = Journal(self.server.store, self.config, self.account)
        journal.add("prompt", text="student work")
        journal.close("complete")
        url = "/api/sessions/" + journal.id
        self.assertEqual((await self.client.get(url + "/events")).status, 200)
        await self.login("second")
        self.assertEqual(await (await self.client.get("/api/sessions")).json(), [])
        self.assertEqual((await self.client.get(url + "/export")).status, 404)
        await self.login("staff")
        self.assertEqual((await self.client.get(url + "/export")).status, 200)
        with self.assertRaises(WSServerHandshakeError):
            await self.client.ws_connect("/api/live", headers=self.origin)
        await self.client.post("/api/logout", headers=self.origin)
        self.assertEqual((await self.client.get("/api/sessions")).status, 401)

    async def test_enforced_model_and_actual_usage(self):
        calls = []

        async def count(request):
            calls.append(await request.json())
            return web.json_response({"input_tokens": 20})

        async def generate(request):
            calls.append(await request.json())
            event = {
                "type": "response.completed",
                "response": {
                    "id": "upstream_1",
                    "usage": {"input_tokens": 20, "output_tokens": 18, "total_tokens": 38},
                },
            }
            return web.Response(
                text="data: " + json.dumps(event) + "\n\n", content_type="text/event-stream"
            )

        upstream = web.Application()
        upstream.router.add_post("/v1/responses/input_tokens", count)
        upstream.router.add_post("/v1/responses", generate)
        async with TestServer(upstream) as provider, ClientSession() as client:
            gateway = self.server.gateway
            gateway.api = str(provider.make_url("/v1"))
            account = replace(self.account, weekly_tokens=50)
            journal = Journal(self.server.store, self.config, account)
            agent = Agent(gateway, account, journal, None)
            url = gateway.url + "/responses"
            headers = {"Authorization": "Bearer " + gateway.register(agent)}
            body = {"model": "gpt-6.2-sol", "input": []}
            self.assertEqual((await client.post(url, json=body)).status, 401)
            self.assertEqual((await client.post(url, json=body, headers=headers)).status, 403)
            self.assertFalse(calls)
            body.update(model="gpt-6.1-sol", max_output_tokens=2000000, tools=[{"type": "shell"}])
            body["input"] = [
                {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Hi"}],
                }
            ]
            res = await client.post(url, json=body, headers=headers)
            self.assertIn("upstream_1", await res.text())
            self.assertEqual(calls[1]["max_output_tokens"], 30)
            self.assertEqual(calls[1]["input"], calls[0]["input"])
            self.assertNotIn("tools", calls[1])
            self.assertEqual(self.server.store.balance(account, self.config.lab)["weekly"], 38)
            self.assertEqual((await client.post(url, json=body, headers=headers)).status, 403)
            self.assertEqual(len(calls), 3)

    async def test_real_codex_with_local_model_and_terminal(self):
        self.config.demo = True
        self.config.accounts = {"demo": self.account}
        other_tab = await self.client.ws_connect("/api/live", headers=self.origin)
        self.assertEqual((await other_tab.receive_json())["usage"]["weekly"], 0)
        ws = await self.client.ws_connect("/api/live", headers=self.origin)
        sid = (await ws.receive_json())["session"]
        await ws.send_json({"type": "open", "device": "MSP", "cols": 100, "rows": 30})
        await ws.send_json({"type": "input", "device": "MSP", "bytes": "aG9zdG5hbWUN"})
        await ws.send_json({"type": "resize", "device": "MSP", "cols": 80, "rows": 24})
        await ws.send_json({"type": "edit", "action": "insertText", "value": "route", "cursor": 5})
        await ws.send_json(
            {"type": "ask", "device": "MSP", "text": "show routing table", "model": "other"}
        )
        responses = []
        while True:
            reply = await ws.receive_json(timeout=30)
            responses.append(reply)
            if reply["type"] == "done":
                break
        self.assertIsNone(reply["error"])
        self.assertGreater(reply["usage"]["session"], 0)
        refreshed = await other_tab.receive_json(timeout=3)
        if refreshed["usage"] != reply["usage"]:
            self.assertGreater(refreshed["usage"]["session"], reply["usage"]["session"])
            refreshed = await other_tab.receive_json(timeout=3)
        self.assertEqual(refreshed, {"type": "usage", "usage": reply["usage"]})
        await other_tab.close()
        self.assertTrue(any("show ip route" in r.get("text", "") for r in responses))
        await ws.close()
        async with asyncio.timeout(20):
            while self.server.store.find(self.account, sid)["status"] == "recording":
                await asyncio.sleep(0.05)
        events = list(self.server.store.events(sid))
        self.assertTrue(
            {
                "device_start",
                "input",
                "output",
                "resize",
                "device_end",
                "edit",
                "reply",
                "prompt",
                "model_usage",
                "trace",
            }
            <= {e["type"] for e in events}
        )
        self.assertEqual([e["seq"] for e in events], list(range(1, len(events) + 1)))
        self.assertEqual(events[-1]["type"], "session_end")
        self.assertTrue(next(e for e in events if e["type"] == "trace")["fields"]["reduced"])
        url = "/api/sessions/" + sid + "/export"
        student = zipfile.ZipFile(io.BytesIO(await (await self.client.get(url)).read()))
        self.assertFalse(any(p.startswith("traces/") for p in student.namelist()))
        self.assertTrue(any(p.endswith(".cast") for p in student.namelist()))
        self.assertIn("hostname", student.read("commands.csv").decode())
        self.assertEqual(
            json.loads(student.read("session.json"))["sha256"],
            hashlib.sha256(student.read("events.jsonl")).hexdigest(),
        )
        self.config.accounts["demo"] = replace(self.account, staff=True)
        staff = zipfile.ZipFile(io.BytesIO(await (await self.client.get(url)).read()))
        self.assertTrue(any(p.endswith("/state.json") for p in staff.namelist()))

    async def test_disabled_input_recording_and_unassigned_device(self):
        self.config.demo = True
        self.config.accounts = {"demo": self.account}
        self.config.capture_edits = False
        self.config.capture_input = False
        ws = await self.client.ws_connect("/api/live", headers=self.origin)
        sid = (await ws.receive_json())["session"]
        for device in ("unassigned", "MSP"):
            await ws.send_json({"type": "open", "device": device, "cols": 80, "rows": 24})
        self.assertEqual((await ws.receive_json())["device"], "MSP")
        await ws.send_json({"type": "edit", "action": "insertText", "value": "draft"})
        await ws.send_json({"type": "input", "device": "MSP", "bytes": "YQ=="})
        await ws.send_json({"type": "close", "device": "MSP"})
        while (await ws.receive_json(timeout=3))["type"] != "closed":
            pass
        await ws.close()
        kinds = {e["type"] for e in self.server.store.events(sid)}
        self.assertFalse({"input", "edit"} & kinds)
        self.assertIn("output", kinds)


class ShellReports(unittest.TestCase):
    def test_fragmented_control_frames_and_interruption(self):
        terminal = unittest.mock.Mock(nonce="123")
        reports = Reports(terminal)
        report = b"\x1b]777;twinet=123;start;bHM=;Lw==\x07"
        raw = b"shell\r\n" + report + b"output"
        seen = b"".join(data for char in raw for data in reports.feed(bytes([char])))
        self.assertEqual(seen, b"shell\r\noutput")
        reports.finish()
        start, end = terminal.record.call_args_list
        self.assertEqual(start.kwargs["command"], "ls")
        self.assertEqual(end.args[0], "command_incomplete")
        self.assertEqual(end.kwargs["command_id"], start.kwargs["command_id"])
