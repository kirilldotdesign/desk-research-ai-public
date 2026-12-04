"""SPEC 2 part 6 T50: proposals from the DNA, Kirill's tap, the check on the labelled events — no network."""

import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from worker import changes
from worker.jev import questions
from worker.taste import load


class ApplyAndCheckTest(unittest.TestCase):
    def test_examples_go_into_the_question_and_stop_words_into_a_group(self):
        taste = changes.apply(load(), "examples", "pure_regional", ["Oud", "Darbuka"], None)
        taste = changes.apply(taste, "stop_words", changes.LEARNED_STOP, ["Jamsession"], None)
        qs = questions(taste)
        self.assertTrue(qs["pure_regional"]["instructions"].endswith("For example: Oud, Darbuka."))
        self.assertIn("Jamsession", qs[changes.LEARNED_STOP]["instructions"])
        self.assertEqual(taste["thresholds"][changes.LEARNED_STOP], 0.65)
        self.assertNotIn("examples", load())  # the base is untouched
        self.assertEqual(changes.apply(load(), "threshold", "pure_regional", [], 0.35)["thresholds"]["pure_regional"], 0.35)

    def test_check_on_the_labelled_events(self):
        labelled = changes.labels()
        stored = {mid: jev for mid, (_l, jev) in labelled.items()}
        th = load()["thresholds"]
        ok = changes.check(stored, labelled, th)
        self.assertEqual((ok["caught"], ok["go"], ok["passed"]), (3, 3, True))
        lost = {**stored, 6228: dict(stored[6228], pure_regional=0.1)}  # Banda Entopica not caught any more
        self.assertFalse(changes.check(lost, labelled, th)["passed"])
        loose = changes.check(stored, labelled, dict(th, pure_regional=0.05))  # far too many false pushes
        self.assertGreater(loose["false"] / loose["no"], 0.05)
        self.assertFalse(loose["passed"])


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class ChangesDbTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        self.conn.execute("INSERT INTO subscribers (chat_id, name) VALUES (1, 'k')")
        self.source = self.conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]
        self.n = 0
        self.log = mock.patch("bot.proposals.db.log")
        self.log.start()

    def tearDown(self):
        self.log.stop()
        self.conn.close()

    def finding(self, title, jev=None):
        self.n += 1
        mid = self.conn.execute(
            "INSERT INTO materials (source_id, url, title, starts_at, status) VALUES (%s, %s, %s, %s, 'done') RETURNING id",
            (self.source, f"https://x/{self.n}", title, datetime.now(timezone.utc) + timedelta(days=1)),
        ).fetchone()[0]
        return self.conn.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version, jev) VALUES (%s, '', 'm', 'v', %s)"
            " RETURNING id", (mid, None if jev is None else json.dumps(jev)),
        ).fetchone()[0]

    def dna(self, vote, terms, question="pure_regional"):
        fid = self.finding(f"e{self.n}")
        self.conn.execute(
            "INSERT INTO taste_dna (finding_id, chat_id, channel, vote, question, tag, terms, status, confirmed_at)"
            " VALUES (%s, 1, 'push', %s, %s, 't', %s, 'confirmed', now())", (fid, vote, question, terms),
        )

    def test_proposals_once_from_three_likes_and_two_dislikes(self):
        base = load()["thresholds"]
        for _ in range(3):
            self.dna(1, ["Oud"])
        self.dna(1, ["Darbuka"])  # one 👍: not yet
        self.dna(-1, ["Jamsession"])
        self.assertEqual(len(changes.new_proposals(self.conn, base)), 1)
        self.dna(-1, ["Jamsession"])
        self.assertEqual(len(changes.new_proposals(self.conn, base)), 1)
        self.assertEqual(changes.new_proposals(self.conn, base), [])  # each word once
        got = [(k, q, w) for _id, k, q, w, _v, _s in changes.rows(self.conn)]
        self.assertEqual(got, [("examples", "pure_regional", ["Oud"]), ("stop_words", changes.LEARNED_STOP, ["Jamsession"])])

    def test_tap_check_apply_and_tell(self):
        from bot import main as bot
        from bot.proposals import notify, send_new

        for _ in range(3):
            self.dna(1, ["Oud"])
        upcoming = self.finding("Soon", {"never_pop": 0.1})
        sent = []
        self.assertEqual(send_new(self.conn, lambda c, t, k: sent.append((t, k))), 1)
        self.assertIn("Jevs Frage „Regional, traditionell“ bekommt Beispiele: Oud (je 3+ 👍).", sent[0][0])
        accept = sent[0][1][0][0]["callback_data"]
        with mock.patch.object(bot, "api") as api:
            bot.handle_callback(self.conn, {"id": "q", "from": {"id": 1}, "data": accept,
                                            "message": {"message_id": 4, "chat": {"id": 1}, "text": "Vorschlag"}})
        self.assertEqual(api.call_args_list[0].args[1]["text"], "Ich prüfe …")
        self.assertEqual(changes.rows(self.conn, "accepted")[0][1], "examples")

        seen = []

        def ask_all(conn, key, ids, taste=None):
            seen.append(questions(taste)["pure_regional"]["instructions"])
            return {str(mid): jev for mid, (_l, jev) in changes.labels().items()}, 0.002

        self.assertEqual(changes.process_accepted(self.conn, "k", ask_all=ask_all)[:2], (1, 0))
        self.assertTrue(seen[0].endswith("For example: Oud."))
        self.assertIsNone(self.conn.execute("SELECT jev FROM findings WHERE id = %s", (upcoming,)).fetchone()[0])
        told = []
        self.assertEqual(notify(self.conn, lambda c, t, k: told.append(t)), 1)
        self.assertIn("✓ Übernommen", told[0])
        self.assertIn("Gegenprobe: 3 von 3 Lieblings-Events", told[0])
        self.assertEqual(notify(self.conn, lambda *a: self.fail("again")), 0)

    def test_a_change_that_loses_a_go_is_not_applied(self):
        self.conn.execute(
            "INSERT INTO taste_changes (kind, question, words, status) VALUES ('stop_words', %s, %s, 'accepted')",
            (changes.LEARNED_STOP, ["Folk"]),
        )

        def ask_all(conn, key, ids, taste=None):
            answers = {str(mid): dict(jev, never_learned=0.1) for mid, (_l, jev) in changes.labels().items()}
            answers["6228"]["never_learned"] = 0.9  # Banda Entopica would be stopped
            return answers, 0.0

        self.assertEqual(changes.process_accepted(self.conn, "k", ask_all=ask_all)[:2], (0, 1))
        self.assertNotIn(changes.LEARNED_STOP, changes.thresholds(self.conn, load()["thresholds"]))

    def test_declined_and_applied_stop_group_counts_in_the_bot(self):
        from bot.proposals import press
        from bot.push import current_thresholds

        cid = self.conn.execute(
            "INSERT INTO taste_changes (kind, question, words, status) VALUES ('stop_words', %s, %s, 'proposed') RETURNING id",
            (changes.LEARNED_STOP, ["Jamsession"]),
        ).fetchone()[0]
        self.assertEqual(press(self.conn, f"c-{cid}"), ("abgelehnt", "✕ abgelehnt"))
        self.assertEqual(press(self.conn, f"c+{cid}"), ("schon entschieden", None))
        self.assertIsNone(press(self.conn, "vp+1"))
        self.conn.execute("UPDATE taste_changes SET status = 'applied' WHERE id = %s", (cid,))
        self.assertEqual(current_thresholds(self.conn)[changes.LEARNED_STOP], 0.65)


if __name__ == "__main__":
    unittest.main()
