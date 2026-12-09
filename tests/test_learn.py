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


    def event(self, title, text, jev, venue="Molotow", enriched=False):
        self.n += 1
        mid = self.conn.execute(
            "INSERT INTO materials (source_id, url, title, starts_at, venue, status, text)"
            " VALUES (%s, %s, %s, %s, %s, 'done', %s) RETURNING id",
            (self.source, f"https://e/{self.n}", title, datetime.now(timezone.utc) + timedelta(days=2), venue, text),
        ).fetchone()[0]
        return self.conn.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version, jev, enriched_at)"
            " VALUES (%s, 'Live', 'm', 'v', %s, CASE WHEN %s THEN now() END) RETURNING id",
            (mid, __import__("json").dumps(jev), enriched),
        ).fetchone()[0]

    def test_t48_a_liked_word_makes_a_suspect_and_is_named_on_cards(self):
        from bot.push import push_new
        from bot.radar import card, pick
        from worker.enrich import suspects
        from worker.learn import event_matches, matches
        from worker.taste import load

        self.dna("Soundpresse", 1, ["Oud", "Darbuka"])
        long_text = "x " * 200
        calm = {"never_electronic": 0.1, "never_pop": 0.1, "harsh_noise": 0.05, "pure_regional": 0.05}
        far = self.event("Oud Night", long_text, calm)  # far from thresholds, long text: only the DNA word
        other = self.event("Indie Abend", long_text, calm)
        self.event("Techno Oud", long_text, dict(calm, never_electronic=0.8))  # stop list wins
        th = {"never_electronic": 0.65, "never_pop": 0.65, "harsh_noise": 0.5, "pure_regional": 0.4}
        taste = dict(load(), thresholds=th, deep_venues=[])
        self.assertEqual([row[0] for row in suspects(self.conn, taste)], [far])
        self.assertNotIn(other, [row[0] for row in suspects(self.conn, taste)])
        self.assertEqual(matches("Mit OUD und Darbuka", {"oud": {"word": "Oud"}, "darbuka": {"word": "Darbuka"}}),
                         ["Oud", "Darbuka"])
        self.assertEqual(matches("Cloud music", {"oud": {"word": "Oud"}}), [])  # whole words only
        self.assertEqual(event_matches(self.conn, [far, other]), {far: ["Oud"]})
        # the push names it
        self.conn.execute("INSERT INTO subscribers (chat_id, name) VALUES (1, 'k')")
        self.conn.execute("UPDATE findings SET jev = %s, enriched_at = now() WHERE id = %s",
                          (__import__("json").dumps(dict(calm, pure_regional=0.6)), far))
        sent = []
        with mock.patch("bot.push.db.log"):
            push_new(self.conn, lambda c, t, k: sent.append(t), th)
        self.assertTrue(sent[0].endswith("<i>passt zu deiner DNA: Oud</i>"), sent[0])
        # and a radar card
        rows = [(far, datetime(2026, 12, 5, 20, tzinfo=timezone.utc), "Molotow", "Oud Night", "", "https://e", calm)]
        self.assertIn("passt zu deiner DNA: Oud", card(rows, 0, th, dna={far: ["Oud"]})[0])


    def test_t49_two_likes_lift_an_event_in_the_radar(self):
        from bot.radar import pick

        th = {"never_electronic": 0.65, "harsh_noise": 0.5, "pure_regional": 0.4}
        calm = {"never_electronic": 0.1}
        info = " Live im Saal, die Band spielt ihr neues Album." * 4  # T57: the radar needs evidence (>= 150)
        a = self.event("Krautrock", "Orgel und lange Jams" + info, dict(calm, harsh_noise=0.40))  # 0.80
        b = self.event("Oud Abend", "Oud und Gesang" + info, dict(calm, pure_regional=0.31))  # 0.775
        now = datetime.now(timezone.utc)
        self.dna("Soundpresse", 1, ["Oud"])
        self.assertEqual([r[0] for r in pick(self.conn, th, now)], [a, b])  # one 👍: no lift yet
        self.dna("Rebetiko", 1, ["Oud"])
        self.assertEqual([r[0] for r in pick(self.conn, th, now)], [b, a])  # 0.825 > 0.80


if __name__ == "__main__":
    unittest.main()
