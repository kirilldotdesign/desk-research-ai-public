"""SPEC 2 part 7: Kirill's "why" — captured as a reply (T52) — no network."""

import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from bot.why import button, parse
from worker.why import aspects


class ParseTest(unittest.TestCase):
    def test_button(self):
        self.assertEqual(parse(button(12, "radar")["callback_data"]), ("radar", 12))
        self.assertEqual(parse("yp7"), ("push", 7))
        for data in (None, "y", "yx1", "yr", "yra", "vp+1"):
            self.assertIsNone(parse(data))


class AspectsTest(unittest.TestCase):
    def test_his_words_with_a_direction(self):
        text = "Oud und Gesang super, der offene Jam danach eher nicht, und zu weit weg"
        answer = {"aspects": [
            {"term": "Oud", "kind": "instrument", "polarity": "+"},
            {"term": "Gesang", "kind": "music", "polarity": "+"},
            {"term": "offene Jam", "kind": "format", "polarity": "-"},
            {"term": "zu weit weg", "kind": "practical", "polarity": "-"},
            {"term": "Kora", "kind": "instrument", "polarity": "+"},  # not in any text: invented
            {"term": "oud", "kind": "instrument", "polarity": "+"},  # twice
            {"term": "Darbuka", "kind": "instrument", "polarity": "+"},  # in the event text: fine, but 5th
        ]}
        got = aspects(answer, text, "Mit Oud, Riq, Nay und Darbuka")
        self.assertEqual(got, [("Oud", "instrument", 1), ("Gesang", "music", 1), ("offene Jam", "format", -1),
                               ("zu weit weg", "practical", -1)])
        self.assertEqual(aspects({"aspects": [{"term": "Oud", "kind": "mood", "polarity": "+"}]}, "Oud", ""), [])
        self.assertEqual(aspects(None, "x", ""), [])


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class WhyDbTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        self.conn.execute("INSERT INTO subscribers (chat_id, name) VALUES (1, 'k')")
        source = self.conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]
        mid = self.conn.execute(
            "INSERT INTO materials (source_id, url, title, starts_at, venue, status, text)"
            " VALUES (%s, 'https://x', 'Soundpresse Jamsession', %s, 'Gängeviertel', 'done', 'DIY') RETURNING id",
            (source, datetime.now(timezone.utc) + timedelta(days=1)),
        ).fetchone()[0]
        self.fid = self.conn.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version, jev, enriched_at)"
            " VALUES (%s, 'Live', 'm', 'v', %s, now()) RETURNING id",
            (mid, json.dumps({"never": 0.1, "harsh_noise": 0.9})),
        ).fetchone()[0]
        self.log = mock.patch("bot.push.db.log")
        self.log.start()

    def tearDown(self):
        self.log.stop()
        self.conn.close()

    def message(self, text, reply_to=None):
        from bot import main as bot

        msg = {"chat": {"id": 1, "type": "private"}, "text": text, "message_id": 100}
        if reply_to:
            msg["reply_to_message"] = {"message_id": reply_to}
        with mock.patch.object(bot, "api") as api:
            bot.handle(self.conn, msg)
        return api.call_args.args[1]["text"]

    def texts(self):
        return self.conn.execute("SELECT finding_id, channel, text FROM vote_texts").fetchall()

    def test_a_reply_to_the_push_is_the_why(self):
        from bot.push import push_new

        push_new(self.conn, lambda c, t, k: {"message_id": 55}, {"never": 0.65, "harsh_noise": 0.5})
        answer = self.message("Oud und Gesang super, der Jam danach eher nicht", reply_to=55)
        self.assertIn("Danke, ich lese dein Warum zu „Soundpresse Jamsession“", answer)
        self.assertEqual(self.texts(), [(self.fid, "push", "Oud und Gesang super, der Jam danach eher nicht")])

    def test_other_replies_and_plain_text_are_not_a_why(self):
        self.assertIn("antworte direkt auf die Karte", self.message("hallo", reply_to=999))
        self.assertIn("antworte direkt auf die Karte", self.message("hallo"))  # no vote at all
        self.assertIn("Я понимаю", self.message("/foo"))
        self.assertEqual(self.texts(), [])

    def test_t68_plain_text_right_after_a_vote_is_its_why(self):
        """10.12: 👎 Punkerstammtisch in the radar at 10:00, DNA card 10:05, a plain text at 10:06."""
        self.conn.execute("INSERT INTO votes (finding_id, chat_id, channel, vote, reason, voted_at)"
                          " VALUES (%s, 1, 'radar', -1, 'musik', now() - interval '6 minutes')", (self.fid,))
        answer = self.message("Was mir nicht passt ist Punk als Musikrichtung")
        self.assertIn("Danke, ich lese dein Warum zu „Soundpresse Jamsession“", answer)
        self.assertEqual(self.texts(), [(self.fid, "radar", "Was mir nicht passt ist Punk als Musikrichtung")])

    def test_t68_a_dna_card_counts_too_and_old_votes_do_not(self):
        self.conn.execute("INSERT INTO votes (finding_id, chat_id, channel, vote, voted_at)"
                          " VALUES (%s, 1, 'push', 1, now() - interval '2 hours')", (self.fid,))
        self.assertIn("antworte direkt auf die Karte", self.message("und noch was"))
        self.assertEqual(self.texts(), [])
        self.conn.execute("INSERT INTO bot_messages (chat_id, message_id, finding_id, channel, kind, sent_at)"
                          " VALUES (1, 60, %s, 'push', 'dna', now() - interval '20 minutes')", (self.fid,))
        self.message("Oud super")
        self.assertEqual(self.texts(), [(self.fid, "push", "Oud super")])

    def test_radar_offers_why_after_a_vote_then_a_reply_field(self):
        from bot import main as bot

        self.conn.execute("UPDATE materials SET text = %s", ("DIY Jamsession, offene Bühne. " * 6,))  # T57: evidence

        with mock.patch("bot.push.taste_thresholds", return_value={"never": 0.65, "harsh_noise": 0.95}), \
                mock.patch.object(bot, "api") as api:
            bot.handle(self.conn, {"chat": {"id": 1, "type": "private"}, "text": "/radar"})
            first = api.call_args.args[1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
            bot.handle_callback(self.conn, {"id": "q", "from": {"id": 1}, "data": first,
                                            "message": {"message_id": 7, "chat": {"id": 1}}})
            keyboard = [c.args[1] for c in api.call_args_list if c.args[0] == "editMessageText"][0]["reply_markup"]
            ask = keyboard["inline_keyboard"][-1][0]
            self.assertEqual(ask["text"], "💬 letzte Stimme begründen")
            api.return_value = {"message_id": 77}
            bot.handle_callback(self.conn, {"id": "q2", "from": {"id": 1}, "data": ask["callback_data"],
                                            "message": {"message_id": 7, "chat": {"id": 1}}})
            sent = [c.args[1] for c in api.call_args_list if c.args[0] == "sendMessage"][-1]
        self.assertTrue(sent["reply_markup"]["force_reply"])
        self.assertIn("Soundpresse Jamsession", sent["text"])
        self.message("Zu viel Jam, zu wenig Oud", reply_to=77)
        self.assertEqual(self.texts(), [(self.fid, "radar", "Zu viel Jam, zu wenig Oud")])


    def test_t53_the_text_teaches_and_replaces_the_guessed_dna(self):
        from worker.learn import liked, words
        from worker.why import process

        self.conn.execute("INSERT INTO votes (finding_id, chat_id, channel, vote) VALUES (%s, 1, 'push', 1)", (self.fid,))
        self.conn.execute(
            "INSERT INTO taste_dna (finding_id, chat_id, channel, vote, tag, terms, status) VALUES (%s, 1, 'push', 1, 't', %s, 'proposed')",
            (self.fid, ["DIY"]),
        )
        self.conn.execute("INSERT INTO vote_texts (finding_id, chat_id, channel, text) VALUES (%s, 1, 'push', %s)",
                          (self.fid, "Oud super, Jam eher nicht, und zu spät"))
        ask = lambda p: ({"aspects": [{"term": "Oud", "kind": "instrument", "polarity": "+"},  # noqa: E731
                                      {"term": "Jam", "kind": "format", "polarity": "-"},
                                      {"term": "zu spät", "kind": "practical", "polarity": "-"}]}, 0.0002)
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "k"}), mock.patch("worker.why.db.log"):
            self.assertEqual(process(self.conn, ask=ask), 1)
            self.assertEqual(process(self.conn, ask=ask), 0)  # once
        got = words(self.conn)
        self.assertEqual((got["oud"]["likes"], got["jam"]["dislikes"]), (1, 1))  # − inside a 👍 counts as −
        self.assertNotIn("zu spät", got)  # practical: no taste
        self.assertEqual(set(liked(self.conn)), {"oud"})
        self.assertEqual(self.conn.execute("SELECT status FROM taste_dna").fetchone()[0], "superseded")

    def test_t53_budget(self):
        from worker.why import BUDGET, process

        self.conn.execute(
            "INSERT INTO vote_texts (finding_id, chat_id, channel, text, processed_at, cost) VALUES (%s, 1, 'push', 'x', now(), %s)",
            (self.fid, BUDGET))
        self.conn.execute("INSERT INTO vote_texts (finding_id, chat_id, channel, text) VALUES (%s, 1, 'push', 'Oud')", (self.fid,))
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "k"}), mock.patch("worker.why.db.log") as log:
            self.assertEqual(process(self.conn, ask=lambda p: self.fail("over budget")), 0)
        self.assertIn("бюджет", log.call_args.args[1])


    def read_text(self, text, aspects_):
        from worker.why import process

        self.conn.execute("INSERT INTO vote_texts (finding_id, chat_id, channel, text) VALUES (%s, 1, 'push', %s)",
                          (self.fid, text))
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "k"}), mock.patch("worker.why.db.log"):
            process(self.conn, ask=lambda p: ({"aspects": aspects_}, 0.0001))
        return self.conn.execute("SELECT max(id) FROM vote_texts").fetchone()[0]

    def callback(self, data):
        from bot import main as bot

        with mock.patch.object(bot, "api") as api:
            bot.handle_callback(self.conn, {"id": "q", "from": {"id": 1}, "data": data,
                                            "message": {"message_id": 8, "chat": {"id": 1}}})
        return {c.args[0]: c.args[1] for c in api.call_args_list}

    def test_t54_gemerkt_then_korrigieren(self):
        from bot.why import notify
        from worker.learn import liked

        text_id = self.read_text("Oud super, Jam nicht, zu weit weg", [
            {"term": "Oud", "kind": "instrument", "polarity": "+"},
            {"term": "Jam", "kind": "format", "polarity": "-"},
            {"term": "zu weit weg", "kind": "practical", "polarity": "-"}])
        sent = []
        self.assertEqual(notify(self.conn, lambda c, t, k: sent.append((t, k))), 1)
        self.assertEqual(notify(self.conn, lambda *a: self.fail("again")), 0)
        text, keyboard = sent[0]
        self.assertIn("👍 Oud", text)
        self.assertIn("👎 Jam", text)
        self.assertIn("nur notiert: zu weit weg (praktisch)", text)
        calls = self.callback(keyboard[0][0]["callback_data"])  # korrigieren
        rows = calls["editMessageText"]["reply_markup"]["inline_keyboard"]
        oud = [r[0] for r in rows if r[0]["text"] == "✕ Oud +"][0]
        calls = self.callback(oud["callback_data"])  # Oud was a misreading: off
        self.assertNotIn("👍 Oud", calls["editMessageText"]["text"])
        self.assertEqual(set(liked(self.conn)), set())
        calls = self.callback(f"kf{text_id}")
        self.assertNotIn("reply_markup", calls["editMessageText"])

    def test_t54_nothing_musical_and_texts_in_taste_with_delete(self):
        from bot.taste_view import view
        from bot.why import notify

        text_id = self.read_text("war zu spät für mich", [{"term": "zu spät", "kind": "practical", "polarity": "-"}])
        sent = []
        notify(self.conn, lambda c, t, k: sent.append(t))
        self.assertIn("nur notiert: zu spät (praktisch)", sent[0])
        text, keyboard = view(self.conn, 1)
        self.assertIn("„war zu spät für mich“", text)
        delete = keyboard[-1][0]
        self.assertEqual(delete["callback_data"], f"kd{text_id}")
        calls = self.callback(delete["callback_data"])
        self.assertEqual(calls["answerCallbackQuery"]["text"], "gelöscht")
        self.assertNotIn("war zu spät", calls["editMessageText"]["text"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM taste_aspects").fetchone()[0], 0)
        self.assertEqual(self.callback(f"kd{text_id}")["answerCallbackQuery"]["text"], "schon gelöscht")


if __name__ == "__main__":
    unittest.main()
