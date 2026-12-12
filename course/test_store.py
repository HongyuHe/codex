"""Regression coverage for quota and recording transaction boundaries."""

import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch

from lab.config import Account
from lab.store import Journal, QuotaExceeded, Store


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.settings = SimpleNamespace(
            lab="routing", model="fixture", demo=True, capture_input=False, capture_edits=False
        )
        self.student = Account("maya", "Maya", 100, 130)
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)

    def test_multiple_calls_share_the_lab_and_week_across_recordings(self):
        first, second = (Journal(self.store, self.settings, self.student) for _ in range(2))
        reserve = self.store.reserve
        a, _ = reserve(self.student, "routing", first.id, 10, 20)
        b, _ = reserve(self.student, "routing", first.id, 12, 28)
        c, cap = reserve(self.student, "routing", second.id, 10, 100)
        self.assertEqual(cap, 20)
        self.store.settle(c, None)
        self.store.settle(c, 0)
        self.store.settle(b, 24)
        self.store.settle(a, 18)
        self.assertEqual(self.store.balance(self.student, "routing")["session"], 72)
        self.settings.lab = "switching"
        third = Journal(self.store, self.settings, self.student)
        d, cap = reserve(self.student, "switching", third.id, 20, 100)
        self.assertEqual(cap, 38)
        with self.assertRaises(QuotaExceeded):
            reserve(self.student, "routing", first.id, 0, 16)
        with patch("lab.store.week", return_value="2030-04-08"):
            self.store.settle(d, 28)
            balance = self.store.balance(self.student, "switching")
            self.assertEqual((balance["session"], balance["weekly"]), (28, 0))
        totals = {row["id"]: row["tokens"] for row in self.store.sessions(self.student)}
        self.assertEqual(totals, {first.id: 42, second.id: 30, third.id: 28})
        self.assertEqual(self.store.balance(self.student, "routing")["weekly"], 100)

    def test_simultaneous_reservations_cannot_spend_the_same_tokens(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "course.sqlite"
            Store(path).db.close()
            ready = Barrier(2, timeout=5)

            def reserve():
                store = Store(path)
                try:
                    ready.wait()
                    recording = Journal(store, self.settings, self.student)
                    ready.wait()
                    _, cap = store.reserve(self.student, "routing", recording.id, 10, 90)
                    return cap
                except QuotaExceeded:
                    return 0
                finally:
                    store.db.close()

            with ThreadPoolExecutor(max_workers=2) as workers:
                pending = [workers.submit(reserve) for _ in range(2)]
                self.assertEqual(sorted(job.result() for job in pending), [0, 90])

    def test_charges_require_the_students_open_lab_recording(self):
        journal = Journal(self.store, self.settings, self.student)
        other = replace(self.student, user="other")
        for user, lab in [(other, "routing"), (self.student, "switching")]:
            with self.assertRaises(ValueError):
                self.store.reserve(user, lab, journal.id, 5, 25)
        self.assertIsNone(self.store.find(other, journal.id))
        self.assertEqual(self.store.sessions(other), [])
        journal.close("complete")
        with self.assertRaises(ValueError):
            self.store.reserve(self.student, "routing", journal.id, 5, 25)
        self.assertEqual(self.store.sessions(self.student)[0]["tokens"], 0)

    def test_failed_event_transaction_preserves_sequence_and_byte_count(self):
        journal = Journal(self.store, self.settings, self.student)
        before = (journal.seq, journal.size)
        self.store.db.execute("""
            CREATE TRIGGER fail_update BEFORE UPDATE ON recordings
            BEGIN SELECT RAISE(ABORT, 'write failed'); END
        """)
        with self.assertRaises(sqlite3.IntegrityError):
            journal.add("prompt", text="unrecorded")
        self.store.db.execute("DROP TRIGGER fail_update")
        self.assertEqual((journal.seq, journal.size), before)
        journal.add("output", data=b"abc")
        (event,) = self.store.events(journal.id, after=1)
        self.assertEqual((event["seq"], event["data"]), (2, "YWJj"))

    def test_journal_rejects_payloads_that_cannot_be_exported(self):
        journal = Journal(self.store, self.settings, self.student)
        with self.assertRaises(TypeError):
            journal.add("output", data="not bytes")
        for invalid in ("\ud800", float("nan")):
            with self.assertRaises(ValueError):
                journal.add("prompt", text=invalid)
        journal.add("prompt", text="café")
        (event,) = self.store.events(journal.id, after=1)
        self.assertEqual((event["seq"], event["fields"]["text"]), (2, "café"))

    def test_full_journal_can_only_be_closed_and_remains_incomplete(self):
        journal = Journal(self.store, self.settings, self.student)
        with patch("lab.store.RECORDING_LIMIT", journal.size + 128):
            with self.assertRaises(OSError):
                journal.add("output", data=b"x" * 50)
            with self.assertRaises(OSError):
                journal.add("output", data=b"x")
            journal.close("complete")
        journal.close("complete")
        with self.assertRaises(ValueError):
            journal.add("output", data=b"late")
        info = self.store.find(self.student, journal.id)
        self.assertEqual((info["status"], info["events"]), ("incomplete", 2))
        (last,) = self.store.events(journal.id, after=1)
        self.assertEqual(last["type"], "session_end")
        self.assertEqual(last["fields"]["status"], "incomplete")
