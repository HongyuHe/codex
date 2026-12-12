"""Regression coverage for device reporting and per-tab playback."""

import asyncio
import csv
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from lab.export import archive
from lab.store import Journal, Store
from lab.terminal import Reports, Terminal


def application_frames(invocation, number, kind, sequence=1, **fields):
    body = json.dumps(
        {
            "application": "vtysh",
            "application_version": "10.0",
            "process_id": 7,
            "invocation": invocation,
            "command_id": f"{invocation}:{sequence}",
            "type": kind,
            **fields,
        }
    ).encode()
    chunks = [body[i : i + 1024] for i in range(0, len(body), 1024)]
    return [
        f"app;1;{invocation};{number};{i};{len(chunks)};{part.hex()}"
        for i, part in enumerate(chunks)
    ]


class ApplicationReports(unittest.TestCase):
    def test_interleaved_vtysh_reports_and_bad_end_markers(self):
        term = Mock(nonce="a" * 32)
        reports = Reports(term)
        first, second = "b" * 32, "c" * 32
        line = "description " + "x" * 2000
        fragmented = application_frames(first, 2, "command_start", command=line)
        messages = [
            "capability;vtysh;1",
            "start;dnR5c2g=;Lw==",
            *application_frames(first, 1, "application_start"),
            *application_frames(second, 1, "application_start"),
            fragmented[0],
            *application_frames(second, 2, "command_start", command="bad command"),
            *fragmented[1:],
            *application_frames(second, 3, "command_end", sequence=2, result_code=0),
            *application_frames(second, 3, "command_end", result_code=2, mode_after="enable"),
            *application_frames(second, 4, "application_end"),
            "end;bad",
        ]
        data = b"".join(reports.prefix + m.encode() + b"\x07" for m in messages)
        visible = b"".join(
            block for i in range(0, len(data), 19) for block in reports.feed(data[i : i + 19])
        )
        self.assertEqual(visible, b"")
        reports.finish()
        records = term.record.call_args_list
        self.assertTrue(records[0].kwargs["supported"])
        self.assertEqual(sum(c.args[0] == "invalid_report" for c in records), 2)
        bash, short, long = [c.kwargs for c in records if c.args[0] == "command_start"]
        self.assertEqual(long["command"], line)
        self.assertEqual(long["parent_command_id"], bash["command_id"])
        (end,) = [c.kwargs for c in records if c.args[0] == "command_end"]
        self.assertEqual(end["command_id"], short["command_id"])
        self.assertEqual(end["result_name"], "unknown_command")
        self.assertEqual(end["mode_after"], "enable")
        self.assertNotIn("exit_code", end)
        missing = {c.kwargs["command_id"] for c in records if c.args[0] == "command_incomplete"}
        self.assertEqual(missing, {bash["command_id"], long["command_id"]})


class Recordings(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.settings = SimpleNamespace(
            data=Path(temp.name),
            capture_input=False,
            topology={"links": []},
            model="fixture",
            demo=True,
            capture_edits=False,
            lab="test",
        )
        student = SimpleNamespace(user="user", name="Student", group="group3", asn=3)
        self.store = Store(self.settings.data / "course.sqlite")
        self.addCleanup(self.store.db.close)
        self.journal = Journal(self.store, self.settings, student)
        self.workspace = SimpleNamespace(
            settings=self.settings, journal=self.journal, send=AsyncMock(), closed=AsyncMock()
        )

    async def test_demo_utf8_input_suppressed_and_exit_finalized(self):
        term = Terminal(self.workspace, "MSP", 80, 24)
        await term.start()
        await term.input(b"caf\xc3")
        await term.input(b"\xa9\r\nexit\r")
        self.workspace.closed.assert_awaited_once_with(term)
        events = list(self.store.events(self.journal.id))
        self.assertFalse(any(e["type"] == "input" for e in events))
        commands = [e["fields"]["command"] for e in events if e["type"] == "command_start"]
        self.assertEqual(commands, ["ip -br address", "café", "exit"])
        self.assertEqual(events[-1]["type"], "command_end")
        self.assertEqual(events[-1]["fields"]["exit_code"], 0)

    async def test_ssh_input_and_resize_drain_before_close(self):
        self.settings.demo = False
        self.settings.shell_events = True
        self.settings.capture_input = True
        term = Terminal(self.workspace, "MSP", 80, 24)
        process = Mock(
            stdout=asyncio.StreamReader(), stderr=asyncio.StreamReader(), wait_closed=AsyncMock()
        )
        process.stdin.drain = AsyncMock()
        process.is_closing.return_value = False
        ssh = Mock(create_process=AsyncMock(return_value=process))
        self.workspace.connect = AsyncMock(return_value=ssh)
        await term.start()
        self.assertEqual(ssh.create_process.await_args.kwargs["term_size"], (80, 24))
        await term.input(b"ls\r")
        process.stdin.write.assert_called_once_with(b"ls\r")
        process.stdin.drain.assert_awaited_once()
        term.resize(120, 32)
        process.change_terminal_size.assert_called_once_with(120, 32)
        process.stderr.feed_data(term.reports.prefix + b"start;bHM=;Lw==\x07")
        process.stdout.feed_data(b"files\r\n")
        process.stderr.feed_eof()
        process.stdout.feed_eof()
        await term.close()
        process.close.assert_called_once()
        process.wait_closed.assert_awaited_once()
        self.workspace.closed.assert_awaited_once_with(term)
        events = list(self.store.events(self.journal.id))
        self.assertEqual([e["data"] for e in events if e["type"] == "input"], ["bHMN"])
        self.assertEqual(
            [e["type"] for e in events if e["type"].startswith("command_")],
            ["command_start", "command_incomplete"],
        )
        self.assertTrue(term.reader.done())

    def test_overlapping_segments_have_independent_commands_and_clocks(self):
        a = Terminal(self.workspace, "MSP", 80, 24)
        b = Terminal(self.workspace, "SEA", 96, 30)
        a.record("device_start", cols=a.cols, rows=a.rows)
        a.record("command_start", command_id="same", command="one")
        a.record("output", b"first")
        self.journal.started -= 60_000_000_000
        b.record("device_start", cols=b.cols, rows=b.rows)
        b.record("command_start", command_id="same", command="two")
        b.record("output", b"\xc3")
        a.record("command_end", command_id="same", exit_code=9)
        b.record("stderr", b"\xa9")
        b.resize(110, 40)
        b.resize(110, 40)
        b.record("input", b"\xe2")
        b.record("command_incomplete", command_id="same", reason="interrupted")
        self.journal.close("complete")
        buffer = io.BytesIO()
        archive(self.settings, {"id": self.journal.id}, False, buffer)
        with zipfile.ZipFile(buffer) as bundle:
            first, second = csv.DictReader(io.StringIO(bundle.read("commands.csv").decode()))
            self.assertEqual((first["command"], first["exit_code"]), ("one", "9"))
            self.assertEqual((second["command"], second["status"]), ("two", "incomplete"))
            self.assertEqual(second["reason"], "interrupted")
            self.assertTrue(second["end_ns"])
            header, *frames = map(json.loads, bundle.read(f"SEA-{b.segment}.cast").splitlines())
            self.assertEqual((header["width"], header["height"]), (96, 30))
            self.assertLess(frames[0][0], 1)
            self.assertEqual([f[1:] for f in frames], [["o", "é"], ["r", "110x40"], ["i", "�"]])
