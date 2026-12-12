"""SQLite owns both the ordered activity journal and token reservations."""

import base64
import json
import sqlite3
import time
import uuid
from datetime import UTC, datetime, timedelta

RECORDING_LIMIT = 256 * 1024**2


def week():
    today = datetime.now(UTC).date()
    return (today - timedelta(days=today.weekday())).isoformat()


class QuotaExceeded(Exception):
    pass


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS recordings(
                id TEXT PRIMARY KEY, student TEXT, name TEXT, lab TEXT, asn INTEGER,
                group_name TEXT, model TEXT, started REAL, ended REAL, status TEXT,
                events INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS events(
                recording TEXT REFERENCES recordings(id), seq INTEGER, time_ns INTEGER,
                type TEXT, device TEXT, fields TEXT, data BLOB, PRIMARY KEY(recording,seq)
            );
            CREATE TABLE IF NOT EXISTS charges(
                id INTEGER PRIMARY KEY, student TEXT, lab TEXT, week TEXT,
                recording TEXT REFERENCES recordings(id), tokens INTEGER, status TEXT,
                response TEXT
            );
            CREATE INDEX IF NOT EXISTS charges_student ON charges(student,week,lab);
            CREATE INDEX IF NOT EXISTS charges_recording ON charges(recording);
            CREATE INDEX IF NOT EXISTS terminal_segments
                ON events(recording,json_extract(fields,'$.segment'),seq)
                WHERE json_extract(fields,'$.segment') IS NOT NULL;
            CREATE INDEX IF NOT EXISTS recordings_started ON recordings(student,started);
        """)
        with self.db:
            self.db.execute("UPDATE recordings SET status='incomplete' WHERE status='recording'")
            self.db.execute("UPDATE charges SET status='unknown' WHERE status='reserved'")

    def balance(self, account, lab, period=None):
        period = period or week()
        row = self.db.execute(
            """
            SELECT coalesce(sum(tokens) FILTER(WHERE lab=?),0) AS session,
                   coalesce(sum(tokens) FILTER(WHERE week=?),0) AS weekly
            FROM charges WHERE student=? AND (lab=? OR week=?)
        """,
            (lab, period, account.user, lab, period),
        ).fetchone()
        return {
            "session": row["session"],
            "weekly": row["weekly"],
            "sessionLimit": account.session_tokens,
            "weeklyLimit": account.weekly_tokens,
            "week": period,
        }

    def reserve(self, account, lab, recording, inputs, output_cap):
        if type(inputs) is not int or inputs < 0:
            raise ValueError("Provider returned an invalid input count.")
        if type(output_cap) is not int or output_cap <= 0:
            raise ValueError("Invalid output limit.")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            period = week()
            balance = self.balance(account, lab, period)
            available = min(
                account.session_tokens - balance["session"],
                account.weekly_tokens - balance["weekly"],
            )
            outputs = min(output_cap, available - inputs)
            if outputs < 16:
                raise QuotaExceeded("The remaining allowance cannot cover this request.")
            row = self.db.execute(
                """
                INSERT INTO charges(student,lab,week,recording,tokens,status)
                SELECT student,lab,?,id,?,'reserved' FROM recordings
                WHERE id=? AND student=? AND lab=? AND status='recording'
            """,
                (period, inputs + outputs, recording, account.user, lab),
            )
            if row.rowcount != 1:
                raise ValueError("No active recording for this student and lab.")
            return row.lastrowid, outputs

    def settle(self, reservation, tokens, response=None):
        # Unknown outcomes retain their reservation across restarts.
        if tokens is not None and (type(tokens) is not int or not 0 <= tokens < 2**63):
            raise ValueError("Provider returned invalid usage.")
        with self.db:
            self.db.execute(
                """
                UPDATE charges SET tokens=coalesce(?,tokens),status=?,response=?
                WHERE id=? AND status='reserved'
            """,
                (tokens, "unknown" if tokens is None else "settled", response, reservation),
            )

    def sessions(self, account):
        return [
            dict(row)
            for row in self.db.execute(
                """
            SELECT r.*,coalesce((SELECT sum(tokens) FROM charges c
                WHERE c.recording=r.id AND c.student=r.student AND c.lab=r.lab),0) tokens
            FROM recordings r WHERE ? OR student=? ORDER BY started DESC
        """,
                (account.staff, account.user),
            )
        ]

    def find(self, account, sid):
        return self.db.execute(
            "SELECT * FROM recordings WHERE id=? AND (? OR student=?)",
            (sid, account.staff, account.user),
        ).fetchone()

    def events(self, sid, after=0, count=-1):
        return self.read_events(self.db, sid, after, count)

    @staticmethod
    def read_events(db, sid, after=0, count=-1, segment=None):
        query = "SELECT seq,time_ns,type,device,fields,data FROM events WHERE recording=? AND seq>?"
        values = [sid, after]
        if segment is not None:
            query += " AND json_extract(fields,'$.segment')=?"
            values.append(segment)
        rows = db.execute(query + " ORDER BY seq LIMIT ?", [*values, count])
        for row in rows:
            event = dict(row)
            event.update(schema=1, session=sid, fields=json.loads(event["fields"]))
            if event["data"] is not None:
                event["data"] = base64.b64encode(event["data"]).decode()
            yield event


class Journal:
    def __init__(self, store, settings, account):
        self.db = store.db
        self.id = uuid.uuid4().hex
        self.started = time.monotonic_ns()
        self.seq = 0
        self.size = 0
        self.full = False
        self.closed = False
        with self.db:
            self.db.execute(
                """
                INSERT INTO recordings(id,student,name,lab,asn,group_name,model,started,status)
                VALUES(?,?,?,?,?,?,?,?,'recording')
            """,
                (
                    self.id,
                    account.user,
                    account.name,
                    settings.lab,
                    account.asn,
                    account.group,
                    settings.model,
                    time.time(),
                ),
            )
            counters = self._append(
                "session_start",
                None,
                None,
                {
                    "student": account.user,
                    "lab": settings.lab,
                    "group": account.group,
                    "asn": account.asn,
                    "model": settings.model,
                    "demo": settings.demo,
                    "capture_input": settings.capture_input,
                    "capture_edits": settings.capture_edits,
                },
            )
        self.seq, self.size = counters

    def _append(self, kind, device, data, fields):
        encoded = json.dumps(fields, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if data is not None:
            data = sqlite3.Binary(data)
        size = self.size + len(encoded.encode()) + (data.nbytes if data is not None else 0) + 100
        if (self.full or size > RECORDING_LIMIT) and kind != "session_end":
            self.full = True
            raise OSError("Recording size limit reached.")
        seq = self.seq + 1
        self.db.execute(
            "INSERT INTO events VALUES(?,?,?,?,?,?,?)",
            (self.id, seq, time.monotonic_ns() - self.started, kind, device, encoded, data),
        )
        self.db.execute("UPDATE recordings SET events=? WHERE id=?", (seq, self.id))
        return seq, size

    def add(self, kind, device=None, data=None, **fields):
        if self.closed:
            raise ValueError("Recording has ended.")
        with self.db:
            counters = self._append(kind, device, data, fields)
        self.seq, self.size = counters

    def close(self, status):
        if self.closed:
            return
        if self.full:
            status = "incomplete"
        with self.db:
            counters = self._append("session_end", None, None, {"status": status})
            self.db.execute(
                "UPDATE recordings SET status=?,ended=? WHERE id=?", (status, time.time(), self.id)
            )
        self.seq, self.size = counters
        self.closed = True
