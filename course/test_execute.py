"""Exercise one-shot Codex operations with an isolated SSH server and demo routers."""

import asyncio
import base64
import csv
import io
import json
import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import asyncssh

from lab.demo import DemoDevice
from lab.execute import OUTPUT_LIMIT, execute
from lab.export import archive
from lab.policy import Grant, command
from lab.store import Journal, Store


def grant(operation):
    cmd, changes = command(operation)
    return Grant("MSP", operation, "Assistant", cmd, True, changes)


class LocalSSH(asyncssh.SSHServer):
    def begin_auth(self, username):
        return False


class Operations(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.settings = SimpleNamespace(
            data=Path(temp.name),
            capture_input=True,
            capture_edits=False,
            demo=False,
            model="fixture",
            lab="test",
            devices={"MSP", "NYC"},
            topology={"links": [["MSP", "NYC"]]},
        )
        self.account = SimpleNamespace(user="test", name="Student", group="group3", asn=3)
        self.store = Store(self.settings.data / "course.sqlite")
        self.addCleanup(self.store.db.close)
        self.journal = Journal(self.store, self.settings, self.account)
        self.workspace = SimpleNamespace(
            settings=self.settings, account=self.account, journal=self.journal
        )
        self.publish = AsyncMock()
        self.check_active = Mock()

    def events(self):
        return list(self.store.events(self.journal.id, after=1))

    async def run_action(self, operation):
        return await execute(
            self.workspace, grant(operation), "action", self.publish, self.check_active
        )

    async def test_noninteractive_ssh_and_export(self):
        requests = []

        async def backend(proc):
            if proc.command is None:
                proc.stdout.write(
                    b"Twinet: AS 3 (group3)\r\n1) MSP router\r\n2) NYC router\r\nDevice number or name: "
                )
                await proc.stdin.read()
                proc.exit(0)
                return
            requests.append((proc.command, proc.term_type, await proc.stdin.read()))
            proc.stdout.write(b"\x1b[31mvisible\x1b[0m\r\n")
            proc.stderr.write(b"\x1b]0;private title\x07error\n")
            proc.exit(3)

        host = asyncssh.generate_private_key("ssh-ed25519")
        self.account.key = asyncssh.generate_private_key("ssh-ed25519")
        async with asyncssh.listen(
            "127.0.0.1",
            0,
            server_factory=LocalSSH,
            server_host_keys=[host],
            process_factory=backend,
            encoding=None,
            line_editor=False,
        ) as server:
            self.settings.ssh = {
                "host": "127.0.0.1",
                "port": server.get_port(),
                "known_hosts": ([host.convert_to_public()], [], []),
            }
            result = await asyncio.wait_for(self.run_action("frr_routes"), timeout=5)
        self.assertEqual(requests, [("MSP vtysh -c 'show ip route'", None, b"")])
        self.assertEqual(result, ("visible\nerror\n", 3))
        self.assertEqual(self.publish.await_args.args[0], result[0])
        events = self.events()
        self.assertTrue(all(e["fields"]["actor"] == "codex" for e in events))
        self.assertFalse(any(e["type"] == "input" for e in events))
        self.assertEqual(len({e["fields"]["segment"] for e in events}), 1)
        self.assertEqual(events[-1]["type"], "device_end")
        self.journal.close("complete")
        buffer = io.BytesIO()
        archive(self.settings, {"id": self.journal.id}, False, buffer)
        with zipfile.ZipFile(buffer) as bundle:
            (row,) = csv.DictReader(io.StringIO(bundle.read("commands.csv").decode()))
            self.assertEqual(
                (row["actor"], row["mode"], row["action_id"], row["exit_code"]),
                ("codex", "Assistant", "action", "3"),
            )
            _, *frames = map(json.loads, bundle.read(f"MSP-{row['segment']}.cast").splitlines())
            replay = "".join(f[2] for f in frames)
            self.assertIn("Codex@MSP $ vtysh -c 'show ip route'", replay)
            self.assertIn("visible\r\nerror\r\n[Exit code 3]", replay)
            self.assertNotIn("private title", replay)

    async def test_revocation_during_connection_prevents_dispatch(self):
        ssh = Mock(create_process=AsyncMock(), wait_closed=AsyncMock())

        async def connect(settings, account):
            self.check_active.side_effect = PermissionError("Revoked")
            return ssh

        with patch("lab.execute.terminal.connect", connect), self.assertRaises(PermissionError):
            await self.run_action("hostname")
        ssh.create_process.assert_not_awaited()
        ssh.close.assert_called_once()
        ssh.wait_closed.assert_awaited_once()
        self.assertNotIn("command_start", [e["type"] for e in self.events()])
        self.assertEqual(self.events()[-1]["type"], "device_end")

    async def test_cancel_preserves_partial_output_without_a_result(self):
        waiting = asyncio.Event()
        chunks = iter([b"caf\xc3", b"\xa9\n"])

        async def read(size):
            block = next(chunks, None)
            if block is not None:
                return block
            waiting.set()
            await asyncio.Future()

        proc = Mock(stdout=SimpleNamespace(read=read))
        ssh = Mock(create_process=AsyncMock(return_value=proc), wait_closed=AsyncMock())
        with patch("lab.execute.terminal.connect", return_value=ssh):
            task = asyncio.create_task(self.run_action("hostname"))
            await asyncio.wait_for(waiting.wait(), timeout=1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        proc.close.assert_called_once()
        ssh.close.assert_called_once()
        ssh.wait_closed.assert_awaited_once()
        events = self.events()
        output = b"".join(base64.b64decode(e["data"]) for e in events if e["type"] == "output")
        self.assertIn("café\r\n".encode(), output)
        self.assertEqual(
            [e["type"] for e in events if e["type"].startswith("command_")],
            ["command_start", "command_incomplete"],
        )
        self.assertIsNone(events[-1]["fields"]["exit_code"])

    async def test_output_is_bounded_and_snapshots_are_cumulative(self):
        reader = AsyncMock(side_effect=[b"a\x1b]0;hid", b"den\x07", *([b"x" * 1024] * 20), b""])
        proc = Mock(stdout=SimpleNamespace(read=reader), wait_closed=AsyncMock(), exit_status=0)
        ssh = Mock(create_process=AsyncMock(return_value=proc), wait_closed=AsyncMock())
        with patch("lab.execute.terminal.connect", return_value=ssh):
            result, status = await self.run_action("routes")
        self.assertEqual(status, 0)
        self.assertIn("truncated", result)
        self.assertLess(len(result), OUTPUT_LIMIT + 80)
        self.assertNotIn("hidden", result)
        updates = [call.args[0] for call in self.publish.await_args_list]
        self.assertLessEqual(len(updates), 3)
        self.assertTrue(all(result.startswith(text) for text in updates))
        self.assertEqual(updates[-1], result)
        end = next(e for e in self.events() if e["type"] == "command_end")
        self.assertTrue(end["fields"]["truncated"])

    async def test_demo_costs_are_local_and_shared_with_student_terminal(self):
        self.settings.demo = True
        student = DemoDevice(self.workspace, "MSP")
        other = DemoDevice(SimpleNamespace(settings=self.settings), "MSP")
        show = "ospf_interface:port_NYC"
        with patch("lab.execute.terminal.connect") as connect:
            address, _ = await self.run_action("address:port_NYC")
            self.assertIn("3.0.1.1/24", address)
            self.assertNotIn("\x1b", address)
            self.assertEqual(await self.run_action("ospf_cost:port_NYC:20"), ("", 0))
            self.assertIn("Cost: 20", (await self.run_action(show))[0])
        connect.assert_not_awaited()
        self.assertIn("Cost: 20", student.execute(grant(show).command)[0])
        self.assertIn("Cost: 10", other.execute(grant(show).command)[0])

    async def test_no_rewriting_or_unknown_device_fallback(self):
        route = grant("routes")
        for invalid in [replace(route, command="ip  route"), replace(route, device="UNKNOWN")]:
            with self.assertRaises(ValueError):
                await execute(self.workspace, invalid, "invalid", self.publish, self.check_active)
        self.assertEqual(self.events(), [])
