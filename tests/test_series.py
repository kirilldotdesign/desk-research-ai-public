"""SPEC 2 part 13 T70: 👎 = the whole series (same venue + title) — no network."""

import json
import os
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from bot.events import BERLIN
from bot.series import key

TH = {"never": 0.65, "harsh_noise": 0.5}
INFO = "Live im Saal, die Band spielt ihr neues Album. " * 4  # >= 150 characters: evidence (T55)


class KeyTest(unittest.TestCase):
    def test_same_series_without_case_spaces_and_notes(self):
        self.assertEqual(key("Hafenklang", "Punkerstammtisch"), ("hafenklang", "punkerstammtisch"))
        self.assertEqual(key(" HAFENKLANG ", "Punkerstammtisch  ***Goldener Salon***"), key("Hafenklang", "punkerstammtisch"))
        self.assertEqual(key("Hafenklang", "Voilà ***VORVERLEGT AUF 08.12.2026"), ("hafenklang", "voilà"))
        self.assertNotEqual(key("Hafenklang", "Punkerstammtisch"), key("Knust", "Punkerstammtisch"))
        self.assertIsNone(key("Hafenklang", "***nur Hinweis***"))


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class SeriesDbTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        self.conn.execute("INSERT INTO subscribers (chat_id, name) VALUES (1, 'k')")
        self.source = self.conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]
        self.now = datetime.now(BERLIN)
        self.ids = {}
        self.logs = [mock.patch("bot.push.db.log"), mock.patch("bot.radar.db.log")]
        for log in self.logs:
            log.start()

    def tearDown(self):
        for log in self.logs:
            log.stop()
        self.conn.close()

    def add(self, name, title, days, jev, venue="Hafenklang"):
        mid = self.conn.execute(
            "INSERT INTO materials (source_id, url, title, text, starts_at, venue, status)"
            " VALUES (%s, %s, %s, %s, %s, %s, 'done') RETURNING id",
            (self.source, f"https://h/{name}", title, INFO, self.now + timedelta(days=days), venue),
        ).fetchone()[0]
        self.ids[name] = self.conn.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version, jev, enriched_at)"
            " VALUES (%s, '', 'm', 'v', %s::jsonb, now()) RETURNING id",
            (mid, json.dumps(jev)),
        ).fetchone()[0]

    def radar(self):
        from bot.radar import pick

        return {row[0] for row in pick(self.conn, TH, self.now)}

    def test_thumbs_down_keeps_every_evening_of_the_series_out_until_lifted(self):
        from bot import taste_view
        from bot.push import record_vote

        near = {"never": 0.1, "harsh_noise": 0.4}  # radar, not a push
        self.add("14", "Punkerstammtisch", 1, near)
        self.add("21", "Punkerstammtisch ***Goldener Salon***", 3, near)
        self.add("28", "PUNKERSTAMMTISCH", 5, near)
        self.add("other", "Teratoma", 2, near)  # another evening at Hafenklang
        self.add("knust", "Punkerstammtisch", 4, near, venue="Knust")  # same name, another venue
        record_vote(self.conn, 1, f"vp-{self.ids['14']}")
        # the other evenings of the series are out; the voted one keeps its place in /radar (the daily radar skips it)
        self.assertEqual(self.radar(), {self.ids[n] for n in ("14", "other", "knust")})

        text, keyboard = taste_view.view(self.conn, 1)
        self.assertIn("Ausgeschlossen", text)
        self.assertIn("Punkerstammtisch · Hafenklang", text)
        lift = [b for row in keyboard for b in row if b["callback_data"].startswith("so")]
        self.assertEqual(len(lift), 1)
        toast, text, _keyboard = taste_view.press(self.conn, lift[0]["callback_data"], 1)
        self.assertIn("wieder dabei", toast)
        self.assertNotIn("Ausgeschlossen", text)
        self.assertEqual(self.radar(), set(self.ids.values()))

    def test_no_push_for_the_series_and_a_thumbs_up_on_the_same_evening_lifts_it(self):
        from bot.push import push_new, record_vote

        self.add("14", "Punkerstammtisch", 1, {"never": 0.1, "harsh_noise": 0.4})
        self.add("21", "Punkerstammtisch", 3, {"never": 0.1, "harsh_noise": 0.9})  # would be a push
        record_vote(self.conn, 1, f"vp-{self.ids['14']}")
        self.assertEqual(push_new(self.conn, lambda *a: self.fail("pushed"), TH), 0)
        record_vote(self.conn, 1, f"vp+{self.ids['14']}")  # changed his mind
        sent = []
        self.assertEqual(push_new(self.conn, lambda c, t, k: sent.append(t), TH), 1)

    def test_radar_thumbs_down_counts_and_a_one_off_concert_changes_nothing(self):
        from bot.push import record_vote, store_vote

        near = {"never": 0.1, "harsh_noise": 0.4}
        self.add("14", "Punkerstammtisch", 1, near)
        self.add("21", "Punkerstammtisch", 3, near)
        self.add("once", "Teratoma", 2, near)
        store_vote(self.conn, self.ids["14"], 1, "radar", -1, thresholds=TH)
        record_vote(self.conn, 1, f"vp-{self.ids['once']}")
        self.assertEqual(self.radar(), {self.ids["14"], self.ids["once"]})  # 21 out; a one-off has no other evening

    def test_thumbs_down_from_before_t70_count_too(self):
        self.add("14", "Punkerstammtisch", 1, {"never": 0.1, "harsh_noise": 0.4})
        self.add("21", "Punkerstammtisch", 3, {"never": 0.1, "harsh_noise": 0.4})
        self.conn.execute("DELETE FROM schema_fixes WHERE name = 'T70 series out'")
        self.conn.execute("INSERT INTO votes (finding_id, chat_id, channel, vote) VALUES (%s, 1, 'radar', -1)", (self.ids["14"],))
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())  # the next start
        self.assertEqual(self.radar(), {self.ids["14"]})


if __name__ == "__main__":
    unittest.main()
