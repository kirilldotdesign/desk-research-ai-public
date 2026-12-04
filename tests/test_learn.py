"""SPEC 2 part 6 T47: what was learned (worker/learn.py) and /taste (bot/taste_view.py) — no network."""

import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class LearnDbTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        self.source = self.conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]
        self.n = 0

    def tearDown(self):
        self.conn.close()

    def dna(self, title, vote, terms, status="confirmed", channel="push", question="pure_regional"):
        self.n += 1
        mid = self.conn.execute(
            "INSERT INTO materials (source_id, url, title, starts_at, status) VALUES (%s, %s, %s, %s, 'done') RETURNING id",
            (self.source, f"https://x/{self.n}", title, datetime.now(timezone.utc) + timedelta(days=1)),
        ).fetchone()[0]
        fid = self.conn.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version) VALUES (%s, '', 'm', 'v') RETURNING id", (mid,)
        ).fetchone()[0]
        self.conn.execute(
            "INSERT INTO taste_dna (finding_id, chat_id, channel, vote, question, tag, terms, status, confirmed_at)"
            " VALUES (%s, 1, %s, %s, %s, 'Live · arabisch', %s, %s, now())",
            (fid, channel, vote, question, terms, status),
        )
        return fid

    def test_words_count_confirmed_dna_once_per_event(self):
        from worker.learn import liked, words

        self.dna("Soundpresse", 1, ["Oud", "Darbuka", "oud"])
        self.dna("Rebetiko Abend", 1, ["OUD", "Bouzouki"])
        self.dna("Jam only", -1, ["Jamsession"], question="pure_regional")
        self.dna("Not confirmed", 1, ["Kora"], status="proposed")
        self.dna("Rejected", 1, ["Saz"], status="rejected")
        got = words(self.conn)
        self.assertEqual(list(got)[0], "oud")  # most liked first
        self.assertEqual((got["oud"]["likes"], got["oud"]["dislikes"]), (2, 0))
        self.assertEqual(got["oud"]["events"], ["Soundpresse", "Rebetiko Abend"])
        self.assertEqual(got["jamsession"]["dislikes"], 1)
        self.assertNotIn("kora", got)
        self.assertNotIn("saz", got)
        self.assertEqual(set(liked(self.conn)), {"oud", "darbuka", "bouzouki"})
        self.assertEqual(set(liked(self.conn, at_least=2)), {"oud"})

    def test_a_disliked_word_does_not_act(self):
        from worker.learn import liked

        self.dna("A", 1, ["Jamsession", "Oud"])
        self.dna("B", -1, ["Jamsession"])
        self.assertEqual(set(liked(self.conn)), {"oud"})

    def test_taste_view_and_switching_a_word_off_and_on(self):
        from bot import main as bot
        from bot.taste_view import view
        from worker.learn import key, liked

        self.dna("Soundpresse", 1, ["Oud", "Darbuka"])
        self.dna("Rebetiko", 1, ["Oud"])
        text, keyboard = view(self.conn)
        self.assertIn("<b>Oud</b> 👍2 · aktiv · Regional, traditionell", text)
        self.assertIn("<b>Darbuka</b> 👍1 · neu", text)
        self.assertEqual(keyboard[0][0], {"text": "✕ Oud", "callback_data": f"tm{key('oud')}"})
        query = {"id": "q", "from": {"id": 1}, "data": f"tm{key('oud')}", "message": {"message_id": 3, "chat": {"id": 1}}}
        with mock.patch.object(bot, "api") as api:
            bot.handle_callback(self.conn, query)
        calls = {c.args[0]: c.args[1] for c in api.call_args_list}
        self.assertEqual(calls["answerCallbackQuery"]["text"], "Oud: umgeschaltet")
        self.assertIn("<b>Oud</b> 👍2 · aus", calls["editMessageText"]["text"])
        self.assertEqual(set(liked(self.conn)), {"darbuka"})
        with mock.patch.object(bot, "api"):
            bot.handle_callback(self.conn, query)  # on again
        self.assertEqual(set(liked(self.conn)), {"oud", "darbuka"})

    def test_empty_taste_and_command(self):
        from bot import main as bot

        with mock.patch.object(bot, "api") as api:
            bot.handle(self.conn, {"chat": {"id": 5, "type": "private"}, "text": "/taste"})
        self.assertIn("Noch leer", api.call_args.args[1]["text"])


if __name__ == "__main__":
    unittest.main()
