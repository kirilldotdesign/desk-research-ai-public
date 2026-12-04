"""SPEC 2 part 6 T46: Kirill confirms the DNA of his vote in the bot — no network."""

import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from bot.dna import ask_buttons, parse, text, word_buttons


class ButtonsTest(unittest.TestCase):
    def test_text_and_buttons_parse_back(self):
        self.assertEqual(
            text(1, "Live · arabisch/türkisch", ["Oud", "Darbuka"], "Soundpresse & Jam"),
            "<b>Gemerkt als:</b> Live · arabisch/türkisch\nOud · Darbuka\n<i>Soundpresse &amp; Jam</i>",
        )
        self.assertTrue(text(-1, "Jam-Session", [], "x").startswith("<b>Nicht meins, gemerkt als:</b>"))
        self.assertEqual([parse(b["callback_data"]) for b in ask_buttons(12, "push")[0]],
                         [("+", None, 12, "push"), ("~", None, 12, "push"), ("-", None, 12, "push")])
        rows = word_buttons(12, "radar", ["Oud", "Nay"])
        self.assertEqual([r[0]["text"] for r in rows], ["✕ Oud", "✕ Nay", "fertig"])
        self.assertEqual(parse(rows[1][0]["callback_data"]), ("x", 1, 12, "radar"))
        for data in (None, "d", "d+12", "d+12:z", "dx.12:p", "dxa.12:p", "d?12:p", "vp+12", "r+1:2"):
            self.assertIsNone(parse(data), data)


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class ConfirmTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        source = self.conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]
        mid = self.conn.execute(
            "INSERT INTO materials (source_id, url, title, starts_at, status) VALUES (%s, 'https://x', 'Soundpresse', %s, 'done')"
            " RETURNING id", (source, datetime.now(timezone.utc) + timedelta(days=1)),
        ).fetchone()[0]
        self.fid = self.conn.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version) VALUES (%s, '', 'm', 'v') RETURNING id", (mid,)
        ).fetchone()[0]
        self.conn.execute(
            "INSERT INTO taste_dna (finding_id, chat_id, channel, vote, question, tag, terms, status)"
            " VALUES (%s, 1, 'push', 1, 'pure_regional', 'Live · arabisch/türkisch', %s, 'proposed')",
            (self.fid, ["Oud", "Riq", "Darbuka"]),
        )

    def tearDown(self):
        self.conn.close()

    def press(self, data):
        from bot import main as bot

        query = {"id": "q", "from": {"id": 1}, "data": data, "message": {"message_id": 9, "chat": {"id": 1}}}
        with mock.patch.object(bot, "api") as api:
            bot.handle_callback(self.conn, query)
        return {c.args[0]: c.args[1] for c in api.call_args_list}

    def state(self):
        return self.conn.execute("SELECT status, terms, asked_at IS NOT NULL FROM taste_dna").fetchone()

    def test_shown_once(self):
        from bot.dna import ask_new

        sent = []
        self.assertEqual(ask_new(self.conn, lambda c, t, k: sent.append((c, t, k))), 1)
        self.assertEqual(ask_new(self.conn, lambda *a: self.fail("again")), 0)
        chat, body, keyboard = sent[0]
        self.assertEqual(chat, 1)
        self.assertIn("Oud · Riq · Darbuka", body)
        self.assertEqual([b["text"] for b in keyboard[0]], ["passt", "nur teilweise", "nein"])

    def test_passt(self):
        calls = self.press(f"d+{self.fid}:p")
        self.assertEqual(calls["answerCallbackQuery"]["text"], "✓ übernommen")
        self.assertNotIn("reply_markup", calls["editMessageText"])
        self.assertEqual(self.state()[:2], ("confirmed", ["Oud", "Riq", "Darbuka"]))

    def test_nur_teilweise_remove_a_word_then_fertig(self):
        calls = self.press(f"d~{self.fid}:p")
        rows = calls["editMessageText"]["reply_markup"]["inline_keyboard"]
        self.assertEqual(rows[1][0]["text"], "✕ Riq")
        calls = self.press(rows[1][0]["callback_data"])
        self.assertIn("Oud · Darbuka", calls["editMessageText"]["text"])
        self.press(f"d!{self.fid}:p")
        self.assertEqual(self.state()[:2], ("confirmed", ["Oud", "Darbuka"]))

    def test_nein(self):
        self.press(f"d-{self.fid}:p")
        self.assertEqual(self.state()[0], "rejected")

    def test_a_withdrawn_or_answered_dna_ignores_its_buttons(self):
        self.conn.execute("UPDATE taste_dna SET status = 'empty'")
        calls = self.press(f"d+{self.fid}:p")
        self.assertEqual(calls["answerCallbackQuery"]["text"], "schon erledigt")
        self.assertEqual(self.state()[0], "empty")

    def test_all_words_removed_is_rejected(self):
        for _ in range(3):
            self.press(f"dx0.{self.fid}:p")
        self.press(f"d!{self.fid}:p")
        self.assertEqual(self.state()[:2], ("rejected", []))


if __name__ == "__main__":
    unittest.main()
