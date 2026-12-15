"""SPEC 2 part 13 T71: "Deine Woche" on a day without radar cards — no network."""

import json
import os
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from bot.events import BERLIN

TH = {"never": 0.65, "harsh_noise": 0.5, "vintage_dj": 0.5}
TASTE = {"sameheads": [], "thresholds": TH}


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class WeekDbTest(unittest.TestCase):
    def setUp(self):
        import psycopg
        from datetime import datetime

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        self.conn.execute("INSERT INTO subscribers (chat_id, name) VALUES (1, 'k')")
        self.source = self.conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]
        self.day = datetime.now(BERLIN).replace(hour=10, minute=5, second=0, microsecond=0)
        self.ids = {}
        self.patches = [mock.patch("bot.radar.db.log"), mock.patch("bot.push.taste", return_value=TASTE)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.conn.close()

    def add(self, title, days, jev, pushed=True, venue="KOMET Musik Bar"):
        mid = self.conn.execute(
            "INSERT INTO materials (source_id, url, title, starts_at, venue, status)"
            " VALUES (%s, %s, %s, %s, %s, 'done') RETURNING id",
            (self.source, f"https://k/{title}", title, self.day + timedelta(days=days, hours=10), venue),
        ).fetchone()[0]
        self.ids[title] = self.conn.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version, jev, push_jev, taste_pushed_at)"
            " VALUES (%s, '', 'm', 'v', %s::jsonb, %s::jsonb, CASE WHEN %s THEN now() END) RETURNING id",
            (mid, json.dumps(jev), json.dumps(jev), pushed),
        ).fetchone()[0]

    def daily(self, day):
        from bot.radar import send_daily

        sent = []
        self.assertTrue(send_daily(self.conn, lambda c, t, k: sent.append(t), TH, day))
        return sent[0]

    def test_empty_radar_lists_the_pushed_evenings_of_the_week_with_the_reason(self):
        self.add("The ITALIAN Night", 3, {"never": 0.1, "vintage_dj": 0.62})
        self.add("Nicht gepusht", 2, {"never": 0.1, "harsh_noise": 0.1}, pushed=False)
        self.add("Nächste Woche", 9, {"never": 0.1, "vintage_dj": 0.7})
        text = self.daily(self.day)
        self.assertTrue(text.startswith("<b>Deine Woche</b>"))
        self.assertIn("KOMET Musik Bar · The ITALIAN Night", text)
        self.assertIn("Warum: Vintage-DJ (0.62)", text)
        self.assertNotIn("Nicht gepusht", text)
        self.assertNotIn("Nächste Woche", text)

    def test_thumbs_down_or_series_out_is_not_listed_nothing_left_says_how_much_was_checked(self):
        from bot.push import record_vote

        self.add("COMBICHRIST", 1, {"never": 0.1, "harsh_noise": 0.9}, venue="Knust")
        self.add("Punkerstammtisch", 2, {"never": 0.1, "harsh_noise": 0.6}, venue="Hafenklang")
        self.add("Punkerstammtisch ", -5, {"never": 0.1, "harsh_noise": 0.6}, venue="Hafenklang")  # last week
        record_vote(self.conn, 1, f"vp-{self.ids['COMBICHRIST']}")
        record_vote(self.conn, 1, f"vp-{self.ids['Punkerstammtisch ']}")  # T70: the series is out
        self.assertEqual(self.daily(self.day), "<b>Radar</b>\n\nHeute nichts. Geprüft: 2 Abende, 7 Tage.")

    def test_an_evening_comes_at_most_twice_the_first_time_and_the_day_before(self):
        self.add("The ITALIAN Night", 3, {"never": 0.1, "vintage_dj": 0.62})
        self.assertIn("ITALIAN", self.daily(self.day))
        self.assertNotIn("ITALIAN", self.daily(self.day + timedelta(days=1)))
        self.assertIn("ITALIAN", self.daily(self.day + timedelta(days=2)))  # the day before
        self.assertNotIn("ITALIAN", self.daily(self.day + timedelta(days=3)))


if __name__ == "__main__":
    unittest.main()
