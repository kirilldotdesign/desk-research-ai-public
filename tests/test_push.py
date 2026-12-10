"""SPEC 2 v6 T26: push "Neu nach deinem Geschmack" with 👍 / 👎, votes in the base — no network."""

import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from bot.push import parse_reason, marked, parse_vote, push_new, record_vote, vote_buttons

TH = {"never": 0.65, "harsh_noise": 0.5}


class ButtonsTest(unittest.TestCase):
    def test_buttons_and_parse(self):
        up, down = vote_buttons(123)
        self.assertEqual(parse_vote(up["callback_data"]), ("push", 1, 123))
        self.assertEqual(parse_vote(down["callback_data"]), ("push", -1, 123))
        self.assertEqual(parse_vote(vote_buttons(7, "r")[0]["callback_data"]), ("radar", 1, 7))

    def test_foreign_data_is_ignored(self):
        for data in (None, "", "x", "vp+", "vx+1", "vp*1", "vp+1a"):
            self.assertIsNone(parse_vote(data))

    def test_pressed_button_says_gemerkt_and_can_change(self):
        keyboard = [vote_buttons(1), vote_buttons(2)]
        once = marked(keyboard, "vp+1")
        self.assertEqual([b["text"] for b in once[0]], ["👍 würde hingehen ✓", "👎 nicht meins"])
        self.assertEqual([b["text"] for b in once[1]], ["👍 würde hingehen", "👎 nicht meins"])  # other rows untouched
        twice = marked(once, "vp-1")
        self.assertEqual([b["text"] for b in twice[0]], ["👍 würde hingehen", "👎 nicht meins ✓"])
        # T44: after 👎 the reasons, a reason press is marked, 👍 again removes them
        self.assertEqual([b["text"] for b in twice[-1]], ["Musik", "Format/Jam", "Termin/Preis"])
        self.assertEqual(parse_reason(twice[-1][1]["callback_data"]), ("format", 1))
        why = marked(twice, "wF1")
        self.assertEqual([b["text"] for b in why[-1]], ["Musik", "Format/Jam ✓", "Termin/Preis"])
        back = marked(why, "vp+1")
        self.assertEqual(len(back), 2)
        for data in (None, "w", "wX1", "wM", "wMa"):
            self.assertIsNone(parse_reason(data))


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class PushDbTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        self.conn.execute("INSERT INTO subscribers (chat_id, name) VALUES (1, 'k'), (2, 'b')")
        source = self.conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]
        soon = datetime.now(timezone.utc) + timedelta(days=2)
        rows = [
            ("Permanently Shadowed", {"never": 0.1, "harsh_noise": 0.93}, False, soon),
            ("Gabi Lunca", {"never": 0.9}, True, soon),  # DADA DANCE artist: always
            ("Weihnachtsjazz", {"never": 0.9, "harsh_noise": 0.9}, False, soon),  # stop list
            ("Indie Abend", {"never": 0.1, "harsh_noise": 0.2}, False, soon),  # nothing above threshold
            ("Nicht gefragt", None, None, soon),  # Jev has not answered yet
            ("Vorbei", {"never": 0.1, "harsh_noise": 0.99}, False, soon - timedelta(days=5)),
        ]
        self.ids = {}
        for n, (title, jev, artist, when) in enumerate(rows):
            mid = self.conn.execute(
                "INSERT INTO materials (source_id, url, title, starts_at, venue, status)"
                " VALUES (%s, %s, %s, %s, 'MS Stubnitz', 'done') RETURNING id",
                (source, f"https://x/{n}", title, when),
            ).fetchone()[0]
            self.ids[title] = self.conn.execute(
                "INSERT INTO findings (material_id, summary, model, prompt_version, jev, taste_artist, enriched_at)"
                " VALUES (%s, 'Harsh Noise', 'm', 'v', %s::jsonb, %s, now()) RETURNING id",  # read whole (T41)
                (mid, None if jev is None else json.dumps(jev), artist),
            ).fetchone()[0]
        self.log = mock.patch("bot.push.db.log")
        self.log.start()

    def tearDown(self):
        self.log.stop()
        self.conn.close()

    def test_one_message_per_event_and_chat_never_again(self):
        sent = []
        self.assertEqual(push_new(self.conn, lambda c, t, k: sent.append((c, t, k)), TH), 2)
        titles = sorted({t.split("· ")[-1].split(" —")[0] for _, t, _ in sent})
        self.assertEqual(titles, ["Gabi Lunca", "Permanently Shadowed"])
        self.assertEqual(len(sent), 4)  # 2 events x 2 subscribers
        self.assertTrue(all(t.startswith("<b>Neu nach deinem Geschmack</b>") for _, t, _ in sent))
        self.assertEqual(push_new(self.conn, lambda *a: self.fail("sent again"), TH), 0)

    def test_answer_arriving_later_is_pushed_then(self):
        push_new(self.conn, lambda *a: None, TH)
        self.conn.execute(
            "UPDATE findings SET jev = '{\"never\": 0.1, \"harsh_noise\": 0.8}', taste_artist = false WHERE id = %s",
            (self.ids["Nicht gefragt"],),
        )
        sent = []
        self.assertEqual(push_new(self.conn, lambda c, t, k: sent.append(k), TH), 1)
        self.assertEqual(sent[0][0][0]["callback_data"], f"vp+{self.ids['Nicht gefragt']}")

    def test_button_writes_the_vote_and_a_second_press_changes_it(self):
        fid = self.ids["Permanently Shadowed"]
        self.assertEqual(record_vote(self.conn, 1, f"vp+{fid}"), ("push", 1, fid))
        record_vote(self.conn, 1, f"vp-{fid}")
        record_vote(self.conn, 2, f"vp+{fid}")
        votes = self.conn.execute("SELECT chat_id, channel, vote FROM votes ORDER BY chat_id").fetchall()
        self.assertEqual(votes, [(1, "push", -1), (2, "push", 1)])
        self.assertIsNone(record_vote(self.conn, 1, "something else"))

    def test_bot_callback_stores_vote_and_marks_the_button(self):
        from bot import main as bot

        fid = self.ids["Permanently Shadowed"]
        query = {
            "id": "q1",
            "from": {"id": 1},
            "data": f"vp+{fid}",
            "message": {"message_id": 5, "chat": {"id": 1}, "reply_markup": {"inline_keyboard": [vote_buttons(fid)]}},
        }
        with mock.patch.object(bot, "api") as api:
            bot.handle_callback(self.conn, query)
        calls = {c.args[0]: c.args[1] for c in api.call_args_list}
        self.assertEqual(calls["answerCallbackQuery"]["text"], "👍 gemerkt")
        row = calls["editMessageReplyMarkup"]["reply_markup"]["inline_keyboard"][0]
        self.assertEqual([b["text"] for b in row], ["👍 würde hingehen ✓", "👎 nicht meins"])
        self.assertEqual(self.conn.execute("SELECT vote FROM votes").fetchone()[0], 1)

    def test_t44_why_not_is_stored(self):
        from bot import main as bot

        fid = self.ids["Permanently Shadowed"]
        keyboard = [vote_buttons(fid)]
        for data in (f"vp-{fid}", f"wT{fid}"):
            query = {"id": "q", "from": {"id": 1}, "data": data,
                     "message": {"message_id": 5, "chat": {"id": 1}, "reply_markup": {"inline_keyboard": keyboard}}}
            with mock.patch.object(bot, "api") as api:
                bot.handle_callback(self.conn, query)
            keyboard = api.call_args.args[1]["reply_markup"]["inline_keyboard"]
        self.assertEqual(self.conn.execute("SELECT vote, reason FROM votes").fetchone(), (-1, "termin"))
        self.assertEqual(keyboard[-1][2]["text"], "Termin/Preis ✓")


    def test_t39_the_vote_keeps_what_was_seen_at_push_time(self):
        """SPEC 2 part 5 T39: the answers change after the push (second step); the vote refers to the pushed ones."""
        push_new(self.conn, lambda *a: None, TH)
        fid = self.ids["Permanently Shadowed"]
        self.conn.execute("UPDATE findings SET jev = '{\"never\": 0.8, \"harsh_noise\": 0.1}' WHERE id = %s", (fid,))
        record_vote(self.conn, 1, f"vp+{fid}")
        record_vote(self.conn, 1, f"vp-{fid}")  # changed mind: the vote changes, the snapshot stays
        vote, seen = self.conn.execute("SELECT vote, seen FROM votes").fetchone()
        self.assertEqual(vote, -1)
        self.assertEqual(seen["question"], "harsh_noise")
        self.assertEqual((seen["p"], seen["t"]), (0.93, TH["harsh_noise"]))
        self.assertEqual(seen["jev"]["never"], 0.1)


    def test_t41_a_suspect_waits_for_the_second_step(self):
        """SPEC 2 part 5 T41: Jev said yes on the list line; the page is not read yet -> no push until it is."""
        fid = self.ids["Permanently Shadowed"]
        self.conn.execute("UPDATE findings SET enriched_at = NULL WHERE id = %s", (fid,))
        sent = []
        push_new(self.conn, lambda c, t, k: sent.append(t), TH)
        self.assertFalse(any("Permanently Shadowed" in t for t in sent))
        self.conn.execute("UPDATE findings SET enriched_at = now() WHERE id = %s", (fid,))  # read: page said nothing new
        self.assertEqual(push_new(self.conn, lambda c, t, k: sent.append(t), TH), 1)
        self.assertTrue(any("Permanently Shadowed" in t for t in sent))


    def test_t55_no_evidence_no_push(self):
        fid = self.ids["Permanently Shadowed"]  # harsh_noise 0.93 vs 0.5: Jev knows the act -> still a push
        self.conn.execute("UPDATE findings SET jev = %s WHERE id = %s", (json.dumps({"never": 0.1, "harsh_noise": 0.55}), fid))
        sent = []
        push_new(self.conn, lambda c, t, k: sent.append(t), TH)
        self.assertFalse(any("Permanently Shadowed" in t for t in sent))  # 0.55, title only: a guess
        self.conn.execute("UPDATE materials SET text = %s WHERE title = 'Permanently Shadowed'", ("Harsh noise wall live. " * 8,))
        push_new(self.conn, lambda c, t, k: sent.append(t), TH)
        self.assertTrue(any("Permanently Shadowed" in t for t in sent))

    def test_t61_an_act_from_sameheads_is_pushed_with_the_reason(self):
        """SPEC 2 part 10 T61: exact act, not a substring; the stop list still counts (no house / techno)."""
        from worker.taste import load

        source = self.conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]
        soon = datetime.now(timezone.utc) + timedelta(days=3)
        for n, (title, artists, jev) in enumerate([
            ("Bathing Suits + Support", ["Bathing Suits"], {"never": 0.1, "harsh_noise": 0.05}),
            ("Pato Night", [], {"never": 0.1, "harsh_noise": 0.05}),  # "Pato" is in the list: no substring
            ("Kinzua all night", ["Kinzua"], {"never": 0.9, "harsh_noise": 0.05}),  # stop list
        ]):
            mid = self.conn.execute(
                "INSERT INTO materials (source_id, url, title, starts_at, venue, status, artists)"
                " VALUES (%s, %s, %s, %s, 'Hafenklang', 'done', %s) RETURNING id",
                (source, f"https://s/{n}", title, soon, artists),
            ).fetchone()[0]
            self.conn.execute(
                "INSERT INTO findings (material_id, summary, model, prompt_version, jev, taste_artist, enriched_at)"
                " VALUES (%s, 'Live', 'm', 'v', %s::jsonb, false, now())",
                (mid, json.dumps(jev)),
            )
        taste = dict(load(), sameheads=[
            {"name": "Bathing Suits", "date": "2026-12-05", "genre": "punk", "live": True, "seen": True},
            {"name": "Pato", "date": "2026-05-02", "genre": "unknown"},
            {"name": "Kinzua", "date": "2026-11-20", "genre": "disco"},
        ])
        sent = []
        with mock.patch("bot.push.taste", return_value=taste):
            push_new(self.conn, lambda c, t, k: sent.append(t), TH)
        sameheads = [t for t in sent if "Sameheads" in t]
        self.assertEqual(len(sameheads), 2)  # two subscribers, one event
        self.assertIn("Bathing Suits + Support", sameheads[0])
        self.assertIn("Warum: Bathing Suits — gesehen im Sameheads, 05.12.2026 (live)", sameheads[0])
        self.assertFalse(any("Pato Night" in t or "Kinzua" in t for t in sent))


if __name__ == "__main__":
    unittest.main()
