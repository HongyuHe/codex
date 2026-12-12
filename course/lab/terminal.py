"""Connect to Twinet's ordinary SSH gateway and journal each device stream."""

import asyncio
import base64
import contextlib
import json
import re
import secrets
import uuid
from dataclasses import dataclass
from pathlib import Path

import asyncssh


def shell_command(nonce):
    rc = Path(__file__).with_name("session.bash").read_text().replace("@NONCE@", nonce)
    body = base64.b64encode(rc.encode()).decode()
    return (
        "if command -v bash >/dev/null; then "
        "f=$(mktemp /tmp/course.XXXXXXXX) || exit 1; "
        f'printf %s {body} | base64 -d > "$f" || {{ rm -f -- "$f"; exit 1; }}; '
        'exec bash --rcfile "$f" -i; else exec /bin/sh -i; fi'
    )


FRR_RESULTS = {
    0: "success",
    1: "warning",
    2: "unknown_command",
    3: "ambiguous_command",
    4: "incomplete_command",
    5: "too_many_arguments",
    6: "nothing_to_do",
    10: "success_daemon",
    11: "no_file",
    13: "configuration_failed",
    16: "daemon_unavailable",
}


@dataclass
class Invocation:
    pid: int
    parent: str | None
    number: int = 0
    command: str | None = None
    last_command: int = 0


class Reports:
    """Parse bounded, nonce-scoped reports on the pseudo-terminal byte stream."""

    def __init__(self, terminal):
        self.terminal = terminal
        self.prefix = b"\x1b]777;twinet=" + terminal.nonce.encode() + b";"
        self.pending = b""
        self.bash = None
        self.applications = {}
        self.fragments = {}

    def feed(self, block):
        content = self.pending + block
        self.pending = b""
        while content:
            i = content.find(self.prefix)
            if i < 0:
                # A frame can be split anywhere, including within its opening bytes.
                last = content.rfind(b"\x1b")
                if last >= 0 and self.prefix.startswith(content[last:]):
                    self.pending = content[last:]
                    content = content[:last]
                if content:
                    yield content
                return
            if i:
                yield content[:i]
            content = content[i:]
            end = content.find(b"\x07")
            if end < 0:
                if len(content) <= 65536:
                    self.pending = content
                else:
                    yield content
                return
            try:
                if end > 65536:
                    raise ValueError()
                self.report(content[len(self.prefix) : end].decode("ascii").split(";"))
            except (ValueError, KeyError, IndexError, TypeError, RecursionError):
                self.terminal.record("invalid_report")
            content = content[end + 1 :]

    def report(self, parts):
        kind = parts[0]
        if kind == "app":
            self.application(parts)
        elif kind == "capability":
            _, app, protocol = parts
            if app != "vtysh" or protocol not in {"1", "absent", "unsupported"}:
                raise ValueError()
            self.terminal.record(
                "application_capability",
                application=app,
                protocol=protocol,
                supported=protocol == "1",
            )
        elif parts == ["ready"]:
            self.terminal.record("shell_ready")
        elif kind == "start":
            _, command, directory = parts
            text = base64.b64decode(command, validate=True).decode(errors="replace")
            cwd = base64.b64decode(directory, validate=True).decode(errors="replace")
            self.end_bash(reason="New command before a prompt")
            self.bash = uuid.uuid4().hex
            self.terminal.record(
                "command_start", source="bash_reported", cwd=cwd, command_id=self.bash, command=text
            )
        elif kind == "end":
            _, status = parts
            code = int(status)
            if not 0 <= code <= 255:
                raise ValueError()
            self.end_bash(exit_code=code)
        else:
            raise ValueError()

    def end_bash(self, **fields):
        if self.bash:
            kind = "command_end" if "exit_code" in fields else "command_incomplete"
            self.terminal.record(kind, source="bash_reported", command_id=self.bash, **fields)
            self.bash = None

    def application(self, parts):
        # The instrumented FRR image in Twinet PR 2 writes up to 32 fragments per report.
        _, version, invocation, number, index, count, chunk = parts
        number, index, count = int(number), int(index), int(count)
        if (
            version != "1"
            or not re.fullmatch("[0-9a-f]{32}", invocation)
            or not 0 < number < 2**64
            or not 0 <= index < count <= 32
            or len(chunk) > 2048
        ):
            raise ValueError()
        key = (invocation, number)
        data = bytes.fromhex(chunk)
        if key not in self.fragments:
            if index or len(self.fragments) >= 128:
                raise ValueError()
            self.fragments[key] = (count, [])
        expected, fragments = self.fragments[key]
        if count != expected or index != len(fragments):
            del self.fragments[key]
            raise ValueError()
        fragments.append(data)
        if index + 1 < count:
            return
        del self.fragments[key]
        self.application_event(invocation, number, json.loads(b"".join(fragments)))

    def application_event(self, invocation, number, event):
        if event["application"] != "vtysh" or event["invocation"] != invocation:
            raise ValueError()
        kind, pid = event["type"], event["process_id"]
        if type(pid) is not int or pid <= 0:
            raise ValueError()
        if kind == "application_start":
            if invocation in self.applications or len(self.applications) >= 128:
                raise ValueError()
            state = Invocation(pid, self.bash)
        else:
            state = self.applications[invocation]
        if pid != state.pid or number <= state.number:
            raise ValueError()
        fields = {"invocation": invocation, "application": "vtysh", "process_id": pid}
        if state.parent:
            fields["parent_command_id"] = state.parent
        keys = {
            "application_start": ("coverage",),
            "application_end": (),
            "command_start": ("command", "mode_before", "input_kind"),
            "command_end": ("mode_after",),
            "command_incomplete": ("reason",),
        }
        for name in ("application_version", *keys[kind]):
            if name in event:
                if not isinstance(event[name], str):
                    raise ValueError()
                # Reject unpaired surrogates before the journal reaches the UTF-8 export.
                event[name].encode("utf-8")
                fields[name] = event[name]
        if kind == "application_start":
            self.applications[invocation] = state
        elif kind == "application_end":
            if state.command:
                raise ValueError()
            del self.applications[invocation]
        else:
            cid = event["command_id"]
            if not re.fullmatch(invocation + ":[1-9][0-9]{0,19}", cid):
                raise ValueError()
            fields["command_id"] = "vtysh:" + cid
            if kind == "command_start":
                sequence = int(cid.split(":")[1])
                if state.command or "command" not in fields or sequence <= state.last_command:
                    raise ValueError()
                state.command = fields["command_id"]
                state.last_command = sequence
            else:
                if state.command != fields["command_id"]:
                    raise ValueError()
                if kind == "command_end":
                    code = event["result_code"]
                    if type(code) is not int:
                        raise ValueError()
                    fields.update(
                        result_code=code, result_name=FRR_RESULTS.get(code, f"frr_result_{code}")
                    )
                state.command = None
        state.number = number
        self.terminal.record(kind, source="vtysh_reported", **fields)

    def finish(self):
        for invocation, state in self.applications.items():
            if state.command:
                self.terminal.record(
                    "command_incomplete",
                    source="vtysh_reported",
                    application="vtysh",
                    invocation=invocation,
                    command_id=state.command,
                    reason="Device closed before vtysh reported a result",
                )
        self.applications.clear()
        if self.fragments:
            self.terminal.record(
                "application_warning",
                reason="Incomplete application report",
                fragments=len(self.fragments),
            )
            self.fragments.clear()
        self.end_bash(reason="Shell closed before a prompt")


class Terminal:
    def __init__(self, workspace, device, cols, rows):
        self.workspace = workspace
        self.device = device
        self.cols = cols
        self.rows = rows
        self.segment = uuid.uuid4().hex
        self.nonce = secrets.token_hex(16)
        self.reports = Reports(self)
        self.process = None
        self.reader = None

    def record(self, kind, data=None, **fields):
        self.workspace.journal.add(kind, self.device, data, segment=self.segment, **fields)

    async def output(self, data, kind="output"):
        self.record(kind, data)
        await self.workspace.send(
            "output", device=self.device, bytes=base64.b64encode(data).decode()
        )

    async def start(self):
        if not self.workspace.settings.demo:
            ssh = await self.workspace.connect()
            command = (
                shell_command(self.nonce)
                if self.workspace.settings.shell_events
                else ("if command -v bash >/dev/null; then exec bash -i; else exec /bin/sh -i; fi")
            )
            self.process = await asyncio.wait_for(
                ssh.create_process(
                    f"{self.device} {command}",
                    term_type="xterm-256color",
                    term_size=(self.cols, self.rows),
                    encoding=None,
                ),
                timeout=15,
            )
        try:
            self.record("device_start", cols=self.cols, rows=self.rows)
            await self.workspace.send("opened", device=self.device)
        except BaseException:
            if self.process:
                self.process.close()
            raise
        if self.workspace.settings.demo:
            from .demo import DemoShell

            self.demo = DemoShell(self)
            await self.demo.start()
        else:
            self.reader = asyncio.create_task(self.read())

    async def read(self):
        async def pump(stream, kind):
            parser = self.reports if kind == "output" else Reports(self)
            try:
                while data := await stream.read(16384):
                    for block in parser.feed(data):
                        await self.output(block, kind)
                if parser.pending:
                    await self.output(parser.pending, kind)
            finally:
                parser.finish()

        try:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(pump(self.process.stdout, "output"))
                tasks.create_task(pump(self.process.stderr, "stderr"))
            await self.process.wait_closed()
        except (ExceptionGroup, asyncssh.Error, OSError):
            self.process.close()
            await self.workspace.ws.close(code=1011, message=b"Terminal stream failed")
        finally:
            await self.workspace.closed(self)

    async def input(self, data):
        if self.process and self.process.is_closing():
            return
        if self.workspace.settings.capture_input:
            self.record("input", data)
        if self.process:
            try:
                self.process.stdin.write(data)
                await self.process.stdin.drain()
            except (OSError, asyncssh.Error):
                await self.close()
        else:
            await self.demo.input(data)

    def resize(self, cols, rows):
        if (self.cols, self.rows) != (cols, rows):
            self.cols, self.rows = cols, rows
            self.record("resize", cols=cols, rows=rows)
            if self.process and not self.process.is_closing():
                self.process.change_terminal_size(cols, rows)

    async def close(self):
        if self.process:
            self.process.close()
            if self.reader:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.reader, timeout=3)
                return
        await self.workspace.closed(self)


async def connect(settings, account):
    conn = await asyncssh.connect(
        **settings.ssh,
        username=account.group,
        client_keys=[account.key],
        agent_path=None,
        config=None,
        login_timeout=12,
        connect_timeout=12,
        keepalive_interval=30,
    )
    try:
        # The exec form can fall back to the default router on an unknown prefix.
        # Verify the gateway's authenticated menu before sending a named exec.
        async with conn.create_process(term_type="xterm-256color", encoding="utf-8") as menu:
            text = await asyncio.wait_for(
                menu.stdout.readuntil("Device number or name: "), timeout=10
            )
            names = set(re.findall(r"^\s*\d+\)\s+(\S+)\s+", text, re.MULTILINE))
            if (
                f"Twinet: AS {account.asn} ({account.group})" not in text
                or not settings.devices.issubset(names)
            ):
                raise ValueError("The Twinet roster and course topology disagree.")
            menu.stdin.write("exit\r")
        return conn
    except BaseException:
        conn.close()
        raise
