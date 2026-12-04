"""T9: morning digest by weekday; SPEC 2 v6 T29: only the taste matches, silence without them."""

import os
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from bot.events import BERLIN, digest_days, digest_title


class DigestDaysTest(unittest.TestCase):
    def test_every_weekday(self):
        monday = date(2026, 11, 2)
        expected = {
            0: [0], 1: [0], 2: [0], 3: [0],  # Mon–Thu: today
            4: [0, 1, 2],                    # Fri: Fri + Sat + Sun
            5: [0], 6: [0],                  # Sat, Sun: that day
        }
        for offset, days in expected.items():
            today = monday + timedelta(days=offset)
            self.assertEqual(digest_days(today), [today + timedelta(days=d) for d in days], today)

    def test_titles(self):
        self.assertEqual(digest_title([date(2026, 11, 4)]), "Сегодня, Mi 04.11")
        self.assertEqual(digest_title(digest_days(date(2026, 11, 6))), "Выходные: Fr 06.11 – So 08.11")


class DigestTextTest(unittest.TestCase):
    def test_long_list_is_cut_for_telegram(self):
        from bot.main import MAX_MESSAGE, digest_text

        starts = datetime(2026, 11, 6, 20, 0, tzinfo=BERLIN)
        rows = [(starts, "Molotow", f"Band {i}", "Indie-Rock", f"https://m/{i}") for i in range(200)]
        text = digest_text([starts.date()], rows)
        self.assertLessEqual(len(text), MAX_MESSAGE)
        self.assertIn("в ленте", text)

    def test_rest_of_the_day_is_one_line(self):
        from bot.main import digest_text

        starts = datetime(2026, 11, 6, 20, 0, tzinfo=BERLIN)
        text = digest_text([starts.date()], [(starts, "Stubnitz", "Noise", "Harsh Noise", "https://s/1")], 41)
        self.assertIn("Noise", text)
        self.assertTrue(text.endswith("… и ещё 41 в ленте."))
        self.assertNotIn("в ленте", digest_text([starts.date()], [(starts, "S", "N", "", "https://s/1")], 0))


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class SendDigestTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        self.conn.execute("INSERT INTO subscribers (chat_id, name) VALUES (1, 'k')")
        self.conn.execute("INSERT INTO runs (service, status, finished_at) VALUES ('collector', 'finished', now())")
        source = self.conn.execute("SELECT id FROM sources WHERE name = 'Knust'").fetchone()[0]
        self.now = datetime.now(BERLIN)
        today_late = self.now.replace(hour=23, minute=30, second=0, microsecond=0)
        self.thresholds = mock.patch("bot.push.taste_thresholds", return_value={"never": 0.65, "harsh_noise": 0.5})
        self.thresholds.start()
        match, other = '{"never": 0.1, "harsh_noise": 0.9}', '{"never": 0.1, "harsh_noise": 0.1}'
        for title, starts, jev in (
            ("tonight", today_late, match),
            ("indie tonight", today_late, other),
            ("not asked tonight", today_late, None),
            ("in a week", today_late + timedelta(days=7), match),
        ):
            self.add(source, title, starts, jev)

    def add(self, source, title, starts, jev):
        m = self.conn.execute(
            "INSERT INTO materials (source_id, url, title, starts_at, venue, status) VALUES (%s, %s, %s, %s, 'Knust', 'done') RETURNING id",
            (source, f"https://k/{title}", title, starts),
        ).fetchone()[0]
        self.conn.execute(
            "INSERT INTO findings (material_id, entity, summary, event_type, model, prompt_version, jev, taste_artist)"
            " VALUES (%s, 'Knust', 'Indie', 'Konzert', 'm', 'v2', %s::jsonb, false)",
            (m, jev),
        )

    def tearDown(self):
        self.thresholds.stop()
        self.conn.close()

    def test_once_a_day_with_todays_matches_only(self):
        from bot import main as bot

        before = self.now - timedelta(hours=1)
        with mock.patch.object(bot, "say") as say:
            bot.send_new(self.conn, now=self.now, started_at=before)
            bot.send_new(self.conn, now=self.now, started_at=before)  # second call the same day: nothing
        self.assertEqual(say.call_count, 1)
        text = say.call_args[0][1]
        self.assertIn("tonight", text)
        self.assertNotIn("indie tonight", text)
        self.assertNotIn("not asked tonight", text)
        if digest_days(self.now.date()) == [self.now.date()]:
            self.assertNotIn("in a week", text)
            self.assertIn("… и ещё 2 в ленте.", text)

    def test_day_without_matches_is_silent_and_counts_as_done(self):
        from bot import main as bot

        self.conn.execute("UPDATE findings SET jev = '{\"never\": 0.1}'")
        before = self.now - timedelta(hours=1)
        with mock.patch.object(bot, "say") as say, mock.patch.object(bot.db, "start_run", wraps=bot.db.start_run) as runs:
            bot.send_new(self.conn, now=self.now, started_at=before)
            bot.send_new(self.conn, now=self.now, started_at=before)
        say.assert_not_called()
        self.assertEqual(runs.call_count, 1)  # the second call sees today's digest as done
        note = self.conn.execute("SELECT note FROM runs WHERE service = 'bot'").fetchone()[0]
        self.assertIn("совпадений нет, молчу", note)

    def test_no_digest_from_a_collection_before_the_bot_started(self):
        """Bug 04.11: right after a deploy the old morning run triggered an empty digest."""
        from bot import main as bot

        with mock.patch.object(bot, "say") as say:
            bot.send_new(self.conn, now=self.now, started_at=datetime.now(BERLIN) + timedelta(seconds=1))
        say.assert_not_called()


if __name__ == "__main__":
    unittest.main()
