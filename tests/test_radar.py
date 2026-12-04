"""SPEC 2 v6 T27: radar — the 10 closest non-pushed events of the next 7 days, one message — no network."""

import json
import os
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from bot.events import BERLIN
from bot.push import parse_vote
from bot.radar import closeness, radar_message

TH = {"never": 0.65, "harsh_noise": 0.5, "synth_industrial": 0.7}


class ClosenessTest(unittest.TestCase):
    def test_max_of_probability_over_threshold(self):
        self.assertAlmostEqual(closeness({"harsh_noise": 0.25, "synth_industrial": 0.63}, TH), 0.9)
        self.assertEqual(closeness({"never": 0.9}, TH), 0.0)

    def test_message_has_one_vote_row_per_line_on_channel_radar(self):
        starts = datetime(2026, 12, 7, 20, 0, tzinfo=BERLIN)
        text, keyboard = radar_message([(7, starts, "Stubnitz", "Noise", "", "https://s/7")])
        self.assertIn("1. <a", text)
        self.assertEqual([b["text"] for b in keyboard[0]], ["1 👍", "1 👎"])
        self.assertEqual(parse_vote(keyboard[0][0]["callback_data"]), ("radar", 1, 7))
        self.assertEqual(radar_message([])[1], [])


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class RadarDbTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        self.conn.execute("INSERT INTO subscribers (chat_id, name) VALUES (1, 'k')")
        self.source = self.conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]
        self.now = datetime.now(BERLIN)
        self.soon = self.now + timedelta(days=2)
        self.log = mock.patch("bot.radar.db.log")
        self.log.start()

    def tearDown(self):
        self.log.stop()
        self.conn.close()

    def add(self, title, jev, starts=None, artist=False, pushed=False):
        mid = self.conn.execute(
            "INSERT INTO materials (source_id, url, title, starts_at, venue, status)"
            " VALUES (%s, %s, %s, %s, 'Knust', 'done') RETURNING id",
            (self.source, f"https://k/{title}", title, starts or self.soon),
        ).fetchone()[0]
        self.conn.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version, jev, taste_artist, taste_pushed_at)"
            " VALUES (%s, '', 'm', 'v', %s::jsonb, %s, CASE WHEN %s THEN now() END)",
            (mid, None if jev is None else json.dumps(jev), artist, pushed),
        )

    def titles(self):
        from bot.radar import pick

        return [row[3] for row in pick(self.conn, TH, self.now)]

    def test_order_by_closeness_and_who_stays_out(self):
        self.add("far", {"never": 0.1, "harsh_noise": 0.1})
        self.add("closest", {"never": 0.1, "synth_industrial": 0.66})  # 0.94
        self.add("middle", {"never": 0.1, "harsh_noise": 0.4})  # 0.8
        self.add("never", {"never": 0.7, "harsh_noise": 0.45})  # stop list
        self.add("pushed", {"never": 0.1, "harsh_noise": 0.45}, pushed=True)
        self.add("would push", {"never": 0.1, "harsh_noise": 0.6})  # a match, not a near miss
        self.add("dada artist", {"never": 0.1, "harsh_noise": 0.45}, artist=True)
        self.add("not asked", None)
        self.add("next week+", {"never": 0.1, "harsh_noise": 0.45}, starts=self.now + timedelta(days=8))
        self.add("past", {"never": 0.1, "harsh_noise": 0.45}, starts=self.now - timedelta(hours=1))
        self.assertEqual(self.titles(), ["closest", "middle", "far"])

    def test_at_most_ten(self):
        for n in range(15):
            self.add(f"e{n:02}", {"never": 0.1, "harsh_noise": 0.01 * (n + 1)})
        titles = self.titles()
        self.assertEqual(len(titles), 10)
        self.assertEqual(titles[0], "e14")

    def test_weekly_once_on_monday_from_ten(self):
        from bot.radar import send_weekly

        self.add("closest", {"never": 0.1, "synth_industrial": 0.66})
        monday = datetime(2026, 12, 7, 10, 5, tzinfo=BERLIN)
        sent = []
        send = lambda c, t, k: sent.append((c, t, k))  # noqa: E731
        self.assertFalse(send_weekly(self.conn, send, TH, monday.replace(hour=9)))
        self.assertFalse(send_weekly(self.conn, send, TH, monday + timedelta(days=1)))
        self.assertTrue(send_weekly(self.conn, send, TH, monday))
        self.assertFalse(send_weekly(self.conn, send, TH, monday + timedelta(hours=2)))
        self.assertEqual(len(sent), 1)

    def test_radar_command_answers_only_that_chat(self):
        from bot import main as bot

        self.add("closest", {"never": 0.1, "synth_industrial": 0.66})
        with mock.patch("bot.push.taste_thresholds", return_value=TH), mock.patch.object(bot, "api") as api:
            bot.handle(self.conn, {"chat": {"id": 5, "type": "private"}, "text": "/radar"})
        payload = api.call_args.args[1]
        self.assertEqual(payload["chat_id"], 5)
        self.assertIn("closest", payload["text"])
        self.assertEqual(payload["reply_markup"]["inline_keyboard"][0][0]["text"], "1 👍")


if __name__ == "__main__":
    unittest.main()
