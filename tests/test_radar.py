"""SPEC 2 v6 T27 / T27b: radar — the 10 closest non-pushed events of the next 7 days, card by card — no network."""

import json
import os
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from bot.events import BERLIN
from bot.radar import DONE_TEXT, EMPTY_TEXT, card, closeness, parse_press, reason

TH = {"never": 0.65, "harsh_noise": 0.5, "synth_industrial": 0.7}


class CardTest(unittest.TestCase):
    def setUp(self):
        starts = datetime(2026, 12, 5, 19, 0, tzinfo=BERLIN)
        jev = {"never": 0.1, "harsh_noise": 0.41, "synth_industrial": 0.3}
        self.rows = [
            (7, starts, "SENDER", "HOKETUS 2", "Experimenteller Sound", "https://s/7", jev),
            (8, starts, "Molotow", "KOMFORTRAUSCHEN", "", "https://m/8", jev),
        ]

    def test_closeness_and_reason_take_the_closest_question(self):
        jev = {"harsh_noise": 0.25, "synth_industrial": 0.63}
        self.assertAlmostEqual(closeness(jev, TH), 0.9)
        self.assertEqual(reason(jev, TH), ("synth_industrial", 0.63, 0.7))
        self.assertEqual(closeness({"never": 0.9}, TH), 0.0)

    def test_card_shows_one_event_with_its_reason_and_three_buttons(self):
        text, keyboard = card(self.rows, 0, TH)
        self.assertIn("Radar 1/2", text)
        self.assertIn("Sa 05.12 19:00 · SENDER", text)
        self.assertIn("HOKETUS 2", text)
        self.assertNotIn("KOMFORTRAUSCHEN", text)
        self.assertIn("nah an: Harsh Noise (0.41 von 0.50)", text)
        self.assertEqual([b["text"] for row in keyboard for b in row], ["👍 würde hingehen", "👎 nicht meins", "weiter ›"])
        self.assertEqual(len(keyboard), 2)  # T44: the labelled votes, then weiter

    def test_after_the_last_card_and_empty(self):
        self.assertEqual(card(self.rows, 2, TH), (DONE_TEXT, []))
        self.assertEqual(card([], 0, TH), (EMPTY_TEXT, []))

    def test_buttons_parse_back(self):
        _text, keyboard = card(self.rows, 1, TH)
        up, down, skip = (b["callback_data"] for row in keyboard for b in row)
        self.assertEqual(parse_press(up), (1, 1, 8, None, None))  # sent before T40: no radar number
        self.assertEqual(parse_press(down), (-1, 1, 8, None, None))
        self.assertEqual(parse_press(skip), (0, 1, None, None, None))
        _text, keyboard = card(self.rows, 1, TH, radar_id=42)
        self.assertEqual(
            [parse_press(b["callback_data"]) for row in keyboard for b in row],
            [(1, 1, 8, 42, None), (-1, 1, 8, 42, None), (0, 1, None, 42, None)],
        )
        self.assertEqual(parse_press("rF42.1:8"), (0, 1, 8, 42, "format"))  # T44: why 👎
        for data in (None, "", "r", "r+", "r+1", "r+a:1", "r>x", "vp+1", "rx1", "r+x.1:8", "r>4.", "r+.1:8"):
            self.assertIsNone(parse_press(data), data)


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
        self.ids = {}
        self.log = mock.patch("bot.radar.db.log")
        self.log.start()

    def tearDown(self):
        self.log.stop()
        self.conn.close()

    INFO = "Live im Saal, die Band spielt ihr neues Album. " * 4  # T57: >= 150 characters, evidence for Jev

    def add(self, title, jev, starts=None, artist=False, pushed=False, text=INFO):
        mid = self.conn.execute(
            "INSERT INTO materials (source_id, url, title, text, starts_at, venue, status)"
            " VALUES (%s, %s, %s, %s, %s, 'Knust', 'done') RETURNING id",
            (self.source, f"https://k/{title}", title, text, starts or self.soon),
        ).fetchone()[0]
        self.ids[title] = self.conn.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version, jev, taste_artist, taste_pushed_at)"
            " VALUES (%s, '', 'm', 'v', %s::jsonb, %s, CASE WHEN %s THEN now() END) RETURNING id",
            (mid, None if jev is None else json.dumps(jev), artist, pushed),
        ).fetchone()[0]

    def titles(self):
        from bot.radar import pick

        return [row[3] for row in pick(self.conn, TH, self.now)]

    def test_order_by_closeness_and_who_stays_out(self):
        self.add("far", {"never": 0.1, "harsh_noise": 0.1})
        self.add("closest", {"never": 0.1, "synth_industrial": 0.66})  # 0.94
        self.add("middle", {"never": 0.1, "harsh_noise": 0.4})  # 0.8
        self.add("never", {"never": 0.7, "harsh_noise": 0.45})  # stop list
        self.add("probably never", {"never": 0.45, "harsh_noise": 0.45})  # T30: below 0.65 but >= 0.40
        self.add("unsure", {"never": 0.35, "harsh_noise": 0.2})  # T30: below 0.40 stays (0.4)
        self.add("pushed", {"never": 0.1, "harsh_noise": 0.45}, pushed=True)
        self.add("would push", {"never": 0.1, "harsh_noise": 0.6})  # a match with evidence: a push, not a card
        self.add("dada artist", {"never": 0.1, "harsh_noise": 0.45}, artist=True)
        self.add("not asked", None)
        self.add("next week+", {"never": 0.1, "harsh_noise": 0.45}, starts=self.now + timedelta(days=8))
        self.add("past", {"never": 0.1, "harsh_noise": 0.45}, starts=self.now - timedelta(hours=1))
        self.assertEqual(self.titles(), ["closest", "middle", "unsure", "far"])

    def test_any_stop_group_at_040_keeps_the_event_out(self):
        """SPEC 2 part 3 T32: five stop questions; KOMFORTRAUSCHEN-like (electronic 0.6) is out."""
        from bot.radar import pick

        th = {"never_electronic": 0.65, "never_metal": 0.65, "harsh_noise": 0.5}
        self.add("techno band", {"never_electronic": 0.6, "never_metal": 0.1, "harsh_noise": 0.48})
        self.add("clean", {"never_electronic": 0.1, "never_metal": 0.1, "harsh_noise": 0.45})
        self.add("asked before T32", {"never": 0.1, "harsh_noise": 0.45})
        self.assertEqual([row[3] for row in pick(self.conn, th, self.now)], ["clean"])

    def test_at_most_ten(self):
        for n in range(15):
            self.add(f"e{n:02}", {"never": 0.1, "harsh_noise": 0.01 * (n + 1)})
        titles = self.titles()
        self.assertEqual(len(titles), 10)
        self.assertEqual(titles[0], "e14")

    def test_t56_daily_once_a_day_from_ten_five_cards(self):
        from bot.radar import send_daily

        for n in range(7):
            self.add(f"e{n}", {"never": 0.1, "harsh_noise": 0.3 + 0.01 * n})
        day = self.now.replace(hour=10, minute=5, second=0, microsecond=0)  # T69: the events are counted from now
        sent = []
        send = lambda c, t, k: sent.append((c, t, k))  # noqa: E731
        self.assertFalse(send_daily(self.conn, send, TH, day.replace(hour=9)))
        self.assertTrue(send_daily(self.conn, send, TH, day))
        self.assertFalse(send_daily(self.conn, send, TH, day + timedelta(hours=2)))  # once a day
        self.assertEqual(len(sent), 1)
        self.assertIn("Radar 1/5", sent[0][1])
        self.assertIn("e6", sent[0][1])

    def test_t56_shown_yesterday_or_voted_does_not_come_again(self):
        from bot.radar import send_daily

        for n in range(7):
            self.add(f"e{n}", {"never": 0.1, "harsh_noise": 0.3 + 0.01 * n})
        self.add("voted", {"never": 0.1, "harsh_noise": 0.49})
        self.conn.execute(
            "INSERT INTO votes (finding_id, chat_id, channel, vote) VALUES (%s, 1, 'push', -1)", (self.ids["voted"],)
        )
        day = self.now.replace(hour=10, minute=5, second=0, microsecond=0)  # T69: the events are counted from now
        send = lambda c, t, k: None  # noqa: E731
        self.assertTrue(send_daily(self.conn, send, TH, day))
        first = {r[0] for r in self.conn.execute("SELECT finding_id FROM radar_cards").fetchall()}
        self.assertNotIn(self.ids["voted"], first)
        self.assertTrue(send_daily(self.conn, send, TH, day + timedelta(days=1)))
        second = self.conn.execute(
            "SELECT finding_id FROM radar_cards WHERE radar_id = (SELECT max(radar_id) FROM radar_cards)"
        ).fetchall()
        self.assertEqual({r[0] for r in second}, {self.ids["e0"], self.ids["e1"]})  # the two left, no repeats

    def test_t56_nothing_left_one_line_and_floor(self):
        from bot.radar import send_daily

        self.add("too far", {"never": 0.1, "harsh_noise": 0.2})  # 0.30 below 0.50: under the floor
        sent = []
        send = lambda c, t, k: sent.append(t)  # noqa: E731
        self.assertTrue(send_daily(self.conn, send, TH, self.now.replace(hour=11, minute=0)))
        self.assertEqual(sent, ["<b>Radar</b>\n\nHeute nichts. Geprüft: 1 Abend, 7 Tage."])  # T71
        self.assertIn("too far", self.titles())  # /radar still shows the full picture

    def press_through_bot(self, data, message_id=5):
        from bot import main as bot

        query = {
            "id": "q",
            "from": {"id": 1},
            "data": data,
            "message": {"message_id": message_id, "chat": {"id": 1}, "date": int(self.now.timestamp())},
        }
        with mock.patch("bot.push.taste_thresholds", return_value=TH), mock.patch.object(bot, "api") as api:
            bot.handle_callback(self.conn, query)
        return {c.args[0]: c.args[1] for c in api.call_args_list}

    def test_radar_command_sends_card_one_to_that_chat_only(self):
        from bot import main as bot

        self.add("closest", {"never": 0.1, "synth_industrial": 0.66})
        self.add("middle", {"never": 0.1, "harsh_noise": 0.4})
        with mock.patch("bot.push.taste_thresholds", return_value=TH), mock.patch.object(bot, "api") as api:
            bot.handle(self.conn, {"chat": {"id": 5, "type": "private"}, "text": "/radar"})
        payload = api.call_args.args[1]
        self.assertEqual(payload["chat_id"], 5)
        self.assertIn("Radar 1/2", payload["text"])
        self.assertIn("closest", payload["text"])
        self.assertNotIn("middle", payload["text"])

    def test_vote_is_stored_and_the_same_message_turns_to_the_next_card(self):
        self.add("closest", {"never": 0.1, "synth_industrial": 0.66})
        self.add("middle", {"never": 0.1, "harsh_noise": 0.4})
        fid = self.ids["closest"]
        calls = self.press_through_bot(f"r+0:{fid}")
        self.assertEqual(calls["answerCallbackQuery"]["text"], "👍 gemerkt")
        edit = calls["editMessageText"]
        self.assertEqual(edit["message_id"], 5)
        self.assertIn("Radar 2/2", edit["text"])
        self.assertIn("middle", edit["text"])
        votes = self.conn.execute("SELECT finding_id, channel, vote, seen->>'question' FROM votes").fetchall()
        self.assertEqual(votes, [(fid, "radar", 1, "synth_industrial")])  # T39: what the card showed

    def test_skip_stores_nothing_and_the_end_has_no_buttons(self):
        self.add("closest", {"never": 0.1, "synth_industrial": 0.66})
        calls = self.press_through_bot("r>0")
        self.assertEqual(calls["answerCallbackQuery"]["text"], "")
        self.assertEqual(calls["editMessageText"]["text"], DONE_TEXT)
        self.assertNotIn("reply_markup", calls["editMessageText"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM votes").fetchone()[0], 0)

    def test_push_buttons_still_work(self):
        self.add("closest", {"never": 0.1, "synth_industrial": 0.66})
        fid = self.ids["closest"]
        calls = self.press_through_bot(f"vp+{fid}")
        self.assertIn("editMessageReplyMarkup", calls)
        self.assertEqual(self.conn.execute("SELECT channel FROM votes").fetchone()[0], "push")


    def test_t40_a_sent_radar_is_frozen_no_card_is_skipped(self):
        """SPEC 2 part 5 T40: after sending, the second step resets Jev of card 1; card 2 must still come next."""
        from bot import main as bot

        self.add("closest", {"never": 0.1, "synth_industrial": 0.66})
        self.add("middle", {"never": 0.1, "harsh_noise": 0.4})
        self.add("far", {"never": 0.1, "harsh_noise": 0.1})
        with mock.patch("bot.push.taste_thresholds", return_value=TH), mock.patch.object(bot, "api") as api:
            bot.handle(self.conn, {"chat": {"id": 1, "type": "private"}, "text": "/radar"})
        first = api.call_args.args[1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        self.conn.execute("UPDATE findings SET jev = NULL WHERE id = %s", (self.ids["closest"],))  # asked again
        calls = self.press_through_bot(first)
        self.assertIn("Radar 2/3", calls["editMessageText"]["text"])
        self.assertIn("middle", calls["editMessageText"]["text"])
        seen = self.conn.execute("SELECT seen->>'question', seen->'p' FROM votes").fetchone()
        self.assertEqual(seen, ("synth_industrial", 0.66))  # the answers on the card, not the reset ones
        nxt = calls["editMessageText"]["reply_markup"]["inline_keyboard"][1][0]["callback_data"]
        self.assertIn("far", self.press_through_bot(nxt)["editMessageText"]["text"])


    def test_t44_thumbs_down_asks_why_on_the_same_card_then_goes_on(self):
        self.add("closest", {"never": 0.1, "synth_industrial": 0.66})
        self.add("middle", {"never": 0.1, "harsh_noise": 0.4})
        fid = self.ids["closest"]
        calls = self.press_through_bot(f"r-0:{fid}")
        edit = calls["editMessageText"]
        self.assertIn("Radar 1/2", edit["text"])
        self.assertIn("Was hat nicht gepasst?", edit["text"])
        reasons = edit["reply_markup"]["inline_keyboard"][0]
        self.assertEqual([b["text"] for b in reasons], ["Musik", "Format/Jam", "Termin/Preis"])
        calls = self.press_through_bot(reasons[0]["callback_data"])
        self.assertIn("Radar 2/2", calls["editMessageText"]["text"])
        self.assertEqual(self.conn.execute("SELECT vote, reason FROM votes").fetchone(), (-1, "musik"))


    def test_t57_no_info_no_card_neither_push_nor_radar(self):
        """SPEC 2 part 9 T57: VinylTaxi (title only, above the threshold) and Nihil (title only, near) stay out."""
        from bot.radar import pick
        from worker.taste import evidence, wants_push

        self.add("VinylTaxi", {"never": 0.1, "harsh_noise": 0.52}, text="VinylTaxi")
        self.add("Nihil", {"never": 0.1, "harsh_noise": 0.45}, text="Nihil")
        self.add("Opus", {"never": 0.1, "harsh_noise": 0.4})
        self.assertEqual([r[3] for r in pick(self.conn, TH, self.now)], ["Opus"])
        jev = {"never": 0.1, "harsh_noise": 0.52}
        self.assertTrue(wants_push(jev, False, TH) and not evidence(jev, False, TH, "VinylTaxi", "VinylTaxi", None))
        self.conn.execute(
            "UPDATE findings SET extra = 'SoundCloud nihil: Noise, Power Electronics' WHERE id = %s", (self.ids["Nihil"],)
        )
        self.assertEqual([r[3] for r in pick(self.conn, TH, self.now)], ["Nihil", "Opus"])  # a profile is evidence


if __name__ == "__main__":
    unittest.main()
