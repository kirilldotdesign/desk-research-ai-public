"""SPEC 2 part 10 T62: reminder on the day of a Sameheads act's show — no network."""

import os
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from bot.events import BERLIN

TASTE = {
    "sameheads_reminder": True,
    "sameheads": [{"name": "Bathing Suits", "date": "2026-12-05", "genre": "punk", "live": True, "seen": True}],
}


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class ReminderDbTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        self.conn.execute("INSERT INTO subscribers (chat_id, name) VALUES (1, 'k')")
        source = self.conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]
        self.ids = {}
        for n, (title, artists, day, pushed) in enumerate([
            ("Bathing Suits + Support", ["Bathing Suits"], 17, True),
            ("Bathing Suits Matinee", ["Bathing Suits"], 18, True),  # another day
            ("Andere Band", ["Andere Band"], 17, True),  # pushed, but not from Sameheads
        ]):
            mid = self.conn.execute(
                "INSERT INTO materials (source_id, url, title, starts_at, venue, status, artists)"
                " VALUES (%s, %s, %s, %s, 'Hafenklang', 'done', %s) RETURNING id",
                (source, f"https://h/{n}", title, datetime(2026, 12, day, 20, 0, tzinfo=BERLIN), artists),
            ).fetchone()[0]
            self.ids[title] = self.conn.execute(
                "INSERT INTO findings (material_id, summary, model, prompt_version, taste_pushed_at)"
                " VALUES (%s, '', 'm', 'v', CASE WHEN %s THEN now() END) RETURNING id",
                (mid, pushed),
            ).fetchone()[0]
        self.log = mock.patch("bot.reminder.db.log")
        self.log.start()
        self.day = datetime(2026, 12, 17, 10, 5, tzinfo=BERLIN)

    def tearDown(self):
        self.log.stop()
        self.conn.close()

    def send(self, taste=TASTE, now=None):
        from bot.reminder import send_today

        sent = []
        done = send_today(self.conn, lambda c, t, k: sent.append(t), taste, now or self.day)
        return done, sent

    def test_once_on_the_day_from_ten_with_the_reason(self):
        self.assertEqual(self.send(now=self.day.replace(hour=9)), (False, []))
        done, sent = self.send()
        self.assertTrue(done)
        self.assertEqual(len(sent), 1)
        self.assertIn("<b>Heute</b>", sent[0])
        self.assertIn("Bathing Suits + Support", sent[0])
        self.assertIn("Warum: Bathing Suits — gesehen im Sameheads, 05.12.2026 (live)", sent[0])
        self.assertEqual(self.send(now=self.day.replace(hour=15)), (False, []))  # once a day

    def test_no_reminder_after_thumbs_down_or_when_switched_off(self):
        self.conn.execute(
            "INSERT INTO votes (finding_id, chat_id, channel, vote) VALUES (%s, 1, 'push', -1)",
            (self.ids["Bathing Suits + Support"],),
        )
        self.assertEqual(self.send(), (True, []))
        self.conn.execute("DELETE FROM runs")
        self.conn.execute("DELETE FROM votes")
        self.assertEqual(self.send(dict(TASTE, sameheads_reminder=False)), (False, []))


if __name__ == "__main__":
    unittest.main()
