"""Run one approved course operation on its own Twinet SSH connection."""

import asyncio
import codecs
import re
import time
import uuid

import asyncssh

from . import terminal
from .demo import DemoDevice

OUTPUT_LIMIT = 16 * 1024
PUBLISH_INTERVAL = 0.2

# Strip terminal strings, CSI and short ESC sequences, including a partial final sequence.
ESCAPES = re.compile(
    r"(?:\x1b[\]PX^_]|[\x90\x98\x9d-\x9f]).*?(?:\x07|\x1b\\|\x9c|\Z)"
    r"|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]?"
    r"|\x1b[ -/]*[0-~]?",
    re.DOTALL,
)


class Output:
    """Keep chat and replay in sync even when escape codes or UTF-8 span reads."""

    def __init__(self, record):
        self.record = record
        self.data = bytearray()
        self.text = ""
        self.truncated = False
        self.next_update = 0

    def append(self, block):
        remaining = OUTPUT_LIMIT - len(self.data)
        self.data.extend(block[:remaining])
        self.truncated |= len(block) > remaining

    def flush(self, final=False):
        now = time.monotonic()
        if not final and now < self.next_update:
            return False
        self.next_update = now + PUBLISH_INTERVAL
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        text = ESCAPES.sub("", decoder.decode(self.data, final=final or self.truncated))
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = "".join(c for c in text if c.isprintable() or c in "\t\n")
        if self.truncated:
            text += f"\n[Output truncated at {OUTPUT_LIMIT} bytes.]\n"
        if text == self.text:
            return False
        delta = text[len(self.text) :]
        self.text = text
        self.record("output", delta.replace("\n", "\r\n").encode())
        return True


async def execute(workspace, grant, action_id, publish, check_active) -> tuple[str, int | None]:
    """Execute the instructor's exact command. The caller owns permissions and the deadline."""
    settings = workspace.settings
    device, command = grant.device, grant.command
    # Twinet's gateway splits and rejoins words when it strips the device prefix.
    if (
        device not in settings.devices
        or not command
        or not command.isprintable()
        or command != " ".join(command.split())
    ):
        raise ValueError("Invalid device or noncanonical Twinet operation.")
    fields = {
        "actor": "codex",
        "source": "codex",
        "segment": uuid.uuid4().hex,
        "action_id": action_id,
        "mode": grant.mode,
        "operation": grant.operation,
        "changes": grant.changes,
    }

    def record(kind, data=None, **details):
        workspace.journal.add(kind, device, data, **fields, **details)

    command_id = f"codex:{action_id}"
    output = Output(record)
    ssh = process = None
    code = None
    launched = False
    record("device_start", cols=100, rows=30)
    try:
        if not settings.demo:
            ssh = await terminal.connect(settings, workspace.account)
        check_active()
        record("command_start", command_id=command_id, command=command)
        record("output", f"Codex@{device} $ {command}\r\n".encode())
        launched = True
        if settings.demo:
            result, code = DemoDevice(workspace, device).execute(command)
            output.append(result.encode())
        else:
            process = await ssh.create_process(
                f"{device} {command}",
                request_pty=False,
                stdin=asyncssh.DEVNULL,
                stderr=asyncssh.STDOUT,
                encoding=None,
            )
            while block := await process.stdout.read(8192):
                if not output.truncated:
                    output.append(block)
                    if output.flush(final=output.truncated):
                        await publish(output.text)
            await process.wait_closed()
            if process.exit_status is not None and process.exit_status >= 0:
                code = process.exit_status
        if output.flush(final=True):
            await publish(output.text)
        return output.text, code
    finally:
        if process is not None:
            process.close()
        if ssh is not None:
            ssh.close()
        output.flush(final=True)
        if launched:
            if code is None:
                record(
                    "command_incomplete",
                    command_id=command_id,
                    truncated=output.truncated,
                    reason="No exit status received",
                )
                status = "Exit status unknown"
            else:
                record(
                    "command_end", command_id=command_id, exit_code=code, truncated=output.truncated
                )
                status = f"Exit code {code}"
        else:
            status = "Operation did not start"
        newline = "\r\n" if output.text and not output.text.endswith("\n") else ""
        record("output", f"{newline}[{status}]\r\n".encode())
        record("device_end", exit_code=code)
        if ssh is not None:
            try:
                await asyncio.wait_for(ssh.wait_closed(), timeout=1)
            except TimeoutError:
                ssh.abort()
