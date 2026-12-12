"""Exercise the real app-server's tool loop against the course provider fixture."""

import asyncio
import io
import json
import tempfile
import unittest
import zipfile
from dataclasses import replace
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from lab.actions import TOOL
from lab.gateway import demo_stream
from lab.policy import Policy, command
from lab.server import Server
from test_course import settings


class Policies(unittest.TestCase):
    def test_static_operation_grammar_and_overlaps(self):
        for op in [
            "address:port_NYC;id",
            "address:port_NYC\n",
            "address:-h",
            "routes *",
            "ospf_cost:eth0:0",
            "ospf_cost:eth0:65536",
            "ospf_cost:eth0:+20",
            "ospf_cost:eth0:20\n",
            "ospf_cost:eth0:20:other",
            "hostname ",
        ]:
            with self.subTest(op=op), self.assertRaises(ValueError):
                command(op)
        config = {"terminals": ["MSP"], "modes": ["Tutor", "Assistant", "Autopilot"]}
        rule = {
            "devices": ["MSP"],
            "modes": ["Assistant", "Autopilot"],
            "operations": ["address:port_NYC", "ospf_cost:port_NYC:20"],
            "automatic": True,
        }
        policy = Policy.parse(dict(config, rules=[rule]), {"MSP", "NYC"})
        self.assertFalse(policy.permitted("Tutor"))
        self.assertFalse(policy.permitted("admin"))
        self.assertFalse(policy.permitted("Autopilot")["MSP/ospf_cost:port_NYC:20"].approval)
        self.assertTrue(policy.permitted("Assistant")["MSP/ospf_cost:port_NYC:20"].approval)
        self.assertNotIn("MSP/ospf_cost:port_NYC:21", policy.permitted("Autopilot"))
        self.assertNotIn("MSP/address:port_CHI", policy.permitted("Autopilot"))
        self.assertNotIn("NYC/address:port_NYC", policy.permitted("Autopilot"))
        for variant in [
            [],
            [rule, rule],
            [dict(rule, devices=["NYC"])],
            [dict(rule, devices=["msp"])],
            [dict(rule, modes=["Tutor"])],
            [dict(rule, modes=["Assistant"])],
            [dict(rule, automatic=1)],
            [dict(rule, atomatic=True)],
            [dict(rule, operations=["*"])],
        ]:
            with self.subTest(rules=variant), self.assertRaises(ValueError):
                Policy.parse(dict(config, rules=variant), {"MSP", "NYC"})


class Modes(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = settings(tmp.name)
        self.account = self.settings.accounts["demo"]
        self.server = Server(self.settings)
        self.client = TestClient(TestServer(self.server.app()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def connect(self, **changes):
        policy = replace(self.account.policy, **changes)
        self.account = replace(self.account, policy=policy)
        self.settings.accounts["demo"] = self.account
        self.socket = await self.client.ws_connect("/api/live", origin=self.settings.origin)
        ready = await self.socket.receive_json()
        self.assertEqual(ready["mode"], policy.default)
        self.sid = ready["session"]
        self.addAsyncCleanup(self.close_session, self.socket, self.sid)

    async def close_session(self, socket, sid):
        await socket.close()
        async with asyncio.timeout(15):
            while self.server.store.find(self.account, sid)["status"] == "recording":
                await asyncio.sleep(0.02)

    async def send(self, kind, **data):
        await self.socket.send_json({"type": kind, **data})

    async def until(self, kind, status=None):
        found = []
        async with asyncio.timeout(20):
            while True:
                event = await self.socket.receive_json()
                if event["type"] == "delta":
                    continue
                found.append(event)
                if event["type"] == kind and (status is None or event.get("status") == status):
                    return found

    async def ask(self, prompt="Check OSPF neighbors", device="MSP"):
        await self.send("ask", text=prompt, device=device)

    def events(self, kind):
        return [e for e in self.server.store.events(self.sid) if e["type"] == kind]

    async def test_tutor_only_profile_and_terminal_boundary(self):
        await self.connect(terminals=frozenset(["MSP"]), modes=("Tutor",), grants=())
        profile = await (await self.client.get("/api/me")).json()
        self.assertEqual([d[0] for d in profile["topology"]["devices"]], ["MSP"])
        self.assertEqual(profile["topology"]["links"], [])
        self.assertEqual(profile["policy"]["grants"], [])
        await self.send("mode", mode="Autopilot")
        refusal = (await self.until("mode"))[-1]
        self.assertEqual(refusal["mode"], "Tutor")
        self.assertTrue(refusal["error"])
        await self.send("open", device="NYC", cols=80, rows=24)
        await self.ask(device="NYC")
        self.assertTrue((await self.until("done"))[-1]["error"])
        await self.send("ask", text="Check OSPF neighbors", device="MSP", mode="Autopilot")
        replies = await self.until("done")
        self.assertIsNone(replies[-1]["error"])
        self.assertEqual(len(self.events("device_denied")), 2)
        self.assertFalse(self.events("device_start"))
        self.assertFalse(self.events("action"))

    async def test_assistant_exact_approval_and_export(self):
        await self.connect(default="Assistant")
        await self.ask()
        request = (await self.until("action", "pending"))[-1]
        self.assertEqual(request["command"], "vtysh -c 'show ip ospf neighbor'")
        await self.send("mode", mode="Autopilot")
        self.assertTrue((await self.until("mode"))[-1]["error"])
        other = await self.client.ws_connect("/api/live", origin=self.settings.origin)
        await other.receive_json()
        await other.send_json({"type": "decision", "id": request["id"], "approve": True})
        await other.close()
        await self.send("decision", id=request["id"], approve="true")
        await self.send("decision", id="wrong", approve=True)
        self.assertFalse(self.events("command_start"))
        await self.send(
            "decision", id=request["id"], approve=True, device="NYC", command="different"
        )
        result = await self.until("done")
        completed = next(e for e in result if e.get("status") == "completed")
        self.assertIn("Full", completed["output"])
        self.assertIn("Full", next(e["text"] for e in result if e["type"] == "reply"))
        self.assertIsNone(result[-1]["error"])
        self.assertEqual(len(self.events("model_usage")), 2)
        self.assertEqual(
            result[-1]["usage"]["weekly"],
            sum(e["fields"]["tokens"] for e in self.events("model_usage")),
        )
        await self.ask("Inspect the routing table")
        second = (await self.until("action", "pending"))[-1]
        await self.send("decision", id=request["id"], approve=True)
        await self.send("decision", id=second["id"], approve=False)
        self.assertIn("rejected", [e.get("status") for e in await self.until("done")])
        self.assertEqual(len(self.events("invalid_decision")), 3)
        (event,) = self.events("command_start")
        self.assertEqual(event["device"], "MSP")
        self.assertEqual(event["fields"]["actor"], "codex")
        self.assertEqual(event["fields"]["command"], request["command"])
        await self.close_session(self.socket, self.sid)
        response = await self.client.get(f"/api/sessions/{self.sid}/export")
        with zipfile.ZipFile(io.BytesIO(await response.read())) as archive:
            self.assertIn("Assistant", archive.read("commands.csv").decode())
            self.assertIn(
                "Full", archive.read("MSP-" + event["fields"]["segment"] + ".cast").decode()
            )

    async def test_autopilot_manual_write_and_verification(self):
        await self.connect(default="Autopilot")
        await self.ask("Set OSPF cost on MSP port_NYC to 20")
        request = (await self.until("action", "pending"))[-1]
        self.assertTrue(request["changes"])
        await self.send("decision", id=request["id"], approve=True)
        result = await self.until("done")
        commands = [e for e in result if e.get("status") == "completed"]
        self.assertEqual([e["approval"] for e in commands], [True, False])
        self.assertIn("Cost: 20", commands[-1]["output"])
        self.assertEqual(len(self.events("model_usage")), 3)
        await self.send("mode", mode="Tutor")
        await self.ask()
        self.assertFalse(any(e["type"] == "action" for e in await self.until("done")))
        self.assertEqual(len(self.events("command_start")), 2)

    async def test_autopilot_cap_and_distinct_devices(self):
        await self.connect(default="Autopilot", max_actions=2)
        await self.ask("Compare MSP NYC and CHI routes")
        replies = await self.until("done")
        self.assertIsNone(replies[-1]["error"])
        self.assertEqual([e["device"] for e in self.events("command_start")], ["MSP", "NYC"])
        self.assertEqual(len(self.events("model_usage")), 3)

    async def test_stop_expiry_and_disconnect_revoke_approval(self):
        await self.connect(default="Assistant", approval_seconds=1)
        await self.ask()
        request = (await self.until("action", "pending"))[-1]
        self.assertIn("expired", [e.get("status") for e in await self.until("done")])
        await self.send("decision", id=request["id"], approve=True)
        await self.ask()
        await self.until("action", "pending")
        await self.send("stop")
        self.assertTrue((await self.until("done"))[-1]["interrupted"])
        await self.ask()
        await self.until("action", "pending")
        await self.close_session(self.socket, self.sid)
        self.assertFalse(self.events("command_start"))
        self.assertEqual(
            [e["fields"]["status"] for e in self.events("action")].count("cancelled"), 2
        )

    async def test_ungranted_provider_call_cannot_execute(self):
        await self.connect(default="Autopilot")

        async def stream(payload, client):
            async for event in demo_stream(payload, client, self.settings.topology):
                item = event.get("item", {})
                if item.get("name") == TOOL and event["type"] == "response.output_item.done":
                    item["arguments"] = json.dumps({"action": "SFO/hostname"})
                yield event

        with patch.object(self.server.gateway, "stream", stream):
            await self.ask()
            replies = await self.until("done")
        self.assertIn("denied", [e.get("status") for e in replies])
        (denied,) = self.events("action")
        self.assertEqual(denied["device"], "SFO")
        self.assertEqual(denied["fields"]["operation"], "hostname")
        self.assertFalse(self.events("command_start"))

    async def test_slow_terminal_open_does_not_delay_stop(self):
        await self.connect(default="Autopilot")
        entered, cancelled = asyncio.Event(), asyncio.Event()

        async def slow_open(term):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        with patch("lab.server.terminal.Terminal.start", slow_open):
            await self.send("open", device="NYC", cols=100, rows=30)
            await asyncio.wait_for(entered.wait(), 2)
            await self.ask("Compare MSP and NYC routes")
            await self.send("stop")
            result = await asyncio.wait_for(self.until("done"), 5)
            self.assertTrue(result[-1]["interrupted"])
            self.assertFalse(cancelled.is_set())
            self.assertTrue(self.events("stop"))
            await self.close_session(self.socket, self.sid)
            self.assertTrue(cancelled.is_set())
            self.assertFalse(self.events("command_start"))

    async def test_disconnect_during_slow_terminal_input_revokes_pending_action(self):
        await self.connect(default="Assistant")
        await self.send("open", device="NYC", cols=100, rows=30)
        await self.until("opened")
        await self.ask()
        await self.until("action", "pending")
        entered, cancelled = asyncio.Event(), asyncio.Event()

        async def slow_drain(term, data):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        with patch("lab.server.terminal.Terminal.input", slow_drain):
            await self.send("input", device="NYC", bytes="YQ==")
            await asyncio.wait_for(entered.wait(), 2)
            await asyncio.wait_for(self.close_session(self.socket, self.sid), 5)
            self.assertTrue(cancelled.is_set())
        self.assertEqual(self.events("action")[-1]["fields"]["status"], "cancelled")
        self.assertFalse(
            any(e["fields"].get("actor") == "codex" for e in self.events("command_start"))
        )

    async def test_other_tab_gets_final_usage_when_charging_tab_disconnects(self):
        self.account = replace(self.account, session_tokens=4000)
        await self.connect()
        ready, release = asyncio.Event(), asyncio.Event()

        async def delayed(payload, client):
            async for event in demo_stream(payload, client, self.settings.topology):
                if event["type"] == "response.completed":
                    ready.set()
                    await release.wait()
                yield event

        with patch.object(self.server.gateway, "stream", delayed):
            await self.ask()
            await asyncio.wait_for(ready.wait(), 8)
            other = await self.client.ws_connect("/api/live", origin=self.settings.origin)
            state = await other.receive_json()
            self.assertEqual(state["usage"]["session"], 4000)
            await self.socket.close()
            release.set()
            async with asyncio.timeout(5):
                while True:
                    refreshed = await other.receive_json()
                    if refreshed["usage"]["session"] < 4000:
                        break
            self.assertGreater(refreshed["usage"]["session"], 0)
            self.assertEqual(
                refreshed["usage"], self.server.store.balance(self.account, self.settings.lab)
            )
            await self.close_session(other, state["session"])

    async def test_course_requests_omit_cli_context_and_keep_tool_results(self):
        await self.connect(default="Autopilot")
        payloads = []

        async def capture(payload, client):
            payloads.append(payload)
            async for event in demo_stream(payload, client, self.settings.topology):
                yield event

        with patch.object(self.server.gateway, "stream", capture):
            await self.send("edit", action="insertText", value="my draft")
            await self.send("ask", device="MSP", text="Check OSPF neighbors", suggestion=True)
            self.assertIsNone((await self.until("done"))[-1]["error"])
            await self.send("mode", mode="Tutor")
            await self.ask("Explain this topology")
            self.assertIsNone((await self.until("done"))[-1]["error"])
        self.assertEqual(
            [e["fields"]["resets_draft"] for e in self.events("prompt")], [False, True]
        )
        first, followup, tutor = payloads
        self.assertEqual(
            first["input"],
            [{"role": "user", "content": "Selected Twinet device: MSP.\nCheck OSPF neighbors"}],
        )
        self.assertEqual([tool["name"] for tool in first["tools"]], [TOOL])
        self.assertIn(
            "MSP/ospf_neighbors", first["tools"][0]["parameters"]["properties"]["action"]["enum"]
        )
        self.assertNotIn("tools", tutor)
        self.assertIn("Tutor", tutor["instructions"])
        self.assertEqual(followup["input"][1]["type"], "function_call")
        self.assertEqual(followup["input"][1]["call_id"], followup["input"][2]["call_id"])
        self.assertIn("Full", followup["input"][2]["output"])
        self.assertEqual(tutor["input"][-2]["role"], "assistant")
        for field in (
            "skills_instructions",
            "environment_context",
            "multi_agent_role",
            str(self.settings.data),
            "COURSE_TOKEN",
        ):
            self.assertNotIn(field, json.dumps(payloads))
