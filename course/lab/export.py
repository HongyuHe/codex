"""Export recordings from a read-only SQLite snapshot."""

import base64
import codecs
import csv
import hashlib
import io
import json
import sqlite3
import zipfile

from .store import Store


def cast(events, stream, started=0):
    decoders = {k: codecs.getincrementaldecoder("utf-8")("replace") for k in ("i", "o")}

    def line(obj):
        stream.write((json.dumps(obj, ensure_ascii=False) + "\n").encode())

    events = iter(events)
    start = next(events)
    origin = start["time_ns"]
    line(
        {
            "version": 2,
            "width": start["fields"]["cols"],
            "height": start["fields"]["rows"],
            "title": start["device"],
            "timestamp": int(started + origin / 1e9),
        }
    )
    sec = 0
    for event in events:
        kind = event["type"]
        sec = (event["time_ns"] - origin) / 1e9
        if kind in ("input", "output", "stderr"):
            channel = "i" if kind == "input" else "o"
            text = decoders[channel].decode(base64.b64decode(event["data"]))
            if text:
                line([sec, channel, text])
        elif kind == "resize":
            line([sec, "r", "{cols}x{rows}".format(**event["fields"])])
    for channel, decoder in decoders.items():
        tail = decoder.decode(b"", final=True)
        if tail:
            line([sec, channel, tail])


def archive(settings, session, staff, destination):
    sid = session["id"]
    uri = (settings.data / "course.sqlite").resolve().as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("BEGIN")
    try:
        with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as z:
            meta = dict(db.execute("SELECT * FROM recordings WHERE id=?", (sid,)).fetchone())
            segments = {}
            commands = {}
            checksum = hashlib.sha256()
            with z.open("events.jsonl", "w") as out:
                for event in Store.read_events(db, sid):
                    line = (json.dumps(event, ensure_ascii=False) + "\n").encode()
                    checksum.update(line)
                    out.write(line)
                    f = event["fields"]
                    if event["type"] == "device_start":
                        segments[f["segment"]] = event["device"]
                    key = f.get("segment"), f.get("command_id")
                    if event["type"] == "command_start":
                        commands[key] = {
                            "student": meta["student"],
                            "device": event["device"],
                            "start_ns": event["time_ns"],
                            "status": "incomplete",
                            **f,
                        }
                    if event["type"] in ("command_end", "command_incomplete") and key in commands:
                        commands[key].update(
                            f,
                            end_ns=event["time_ns"],
                            status="complete" if event["type"] == "command_end" else "incomplete",
                        )
            meta["sha256"] = checksum.hexdigest()
            z.writestr("session.json", json.dumps(meta, indent=2))
            buffer = io.StringIO()
            writer = csv.DictWriter(
                buffer,
                fieldnames=[
                    "student",
                    "device",
                    "segment",
                    "source",
                    "actor",
                    "mode",
                    "action_id",
                    "operation",
                    "changes",
                    "truncated",
                    "command_id",
                    "command",
                    "cwd",
                    "start_ns",
                    "end_ns",
                    "status",
                    "exit_code",
                    "mode_before",
                    "mode_after",
                    "result_code",
                    "result_name",
                    "application",
                    "application_version",
                    "invocation",
                    "parent_command_id",
                    "input_kind",
                    "reason",
                    "initial",
                ],
                extrasaction="ignore",
            )
            writer.writeheader()
            for command in commands.values():
                writer.writerow(
                    {
                        k: "'" + v
                        if isinstance(v, str)
                        and v.lstrip(" ").startswith(("=", "+", "-", "@", "\t", "\r", "\n"))
                        else v
                        for k, v in command.items()
                    }
                )
            z.writestr("commands.csv", buffer.getvalue())
            for segment, device in segments.items():
                with z.open(f"{device}-{segment}.cast", "w") as out:
                    cast(Store.read_events(db, sid, segment=segment), out, meta["started"])
            if staff and meta["status"] != "recording":
                home = settings.data / sid
                for folder in ["traces", "sessions"]:
                    for file in (home / folder).rglob("*"):
                        if file.is_file() and not file.is_symlink():
                            z.write(file, file.relative_to(home))
    finally:
        db.close()
