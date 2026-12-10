"""SPEC 2 part 6 T45: the taste DNA of a vote — Haiku's answer is faked, no network."""

import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from tests.helpers import page
from worker.dna import extract, verified
from worker.enrich import page_text
from worker.taste import load

SOUNDPRESSE = page_text(page("event_sperrstunde_soundpresse.html"))  # saved 04.12.2026, Gängeviertel


class VerifiedTest(unittest.TestCase):
    def test_only_words_from_the_text(self):
        text = "Mit Oud, Riq, Nay und Darbuka spielen sie arabische und türkische Lieder."
        self.assertEqual(
            verified(["oud", "Darbuka", "Saz", "türkische  Lieder", "OUD", ""], text),
            ["oud", "Darbuka", "türkische Lieder"],
        )
        self.assertEqual(len(verified([f"w{i}" for i in range(10)], " ".join(f"w{i}" for i in range(10)))), 6)
        self.assertEqual(verified(None, text), [])
        # T45d: terms, not phrases
        self.assertEqual(verified(["Oud, Riq, Nay und Darbuka", "Nay"], text), ["Nay"])


class ExtractTest(unittest.TestCase):
    def test_soundpresse_like(self):
        self.assertIn("Oud, Riq, Nay und Darbuka", SOUNDPRESSE)
        prompts = []

        def ask(prompt):
            prompts.append(prompt)
            return {"tag": "Live · arabisch/türkisch traditionell", "terms": ["Oud", "Riq", "Nay", "Darbuka",
                                                                             "türkischer Musik", "Kora"]}, 0.0002

        tag, terms, cost = extract(1, None, "pure_regional", "Soundpresse Jamsession", "Gängeviertel",
                                   "DIY, Konzert\n" + SOUNDPRESSE, load(), ask)
        self.assertEqual(tag, "Live · arabisch/türkisch traditionell")
        self.assertEqual(terms, ["Oud", "Riq", "Nay", "Darbuka", "türkischer Musik"])  # Kora: not in the text
        self.assertAlmostEqual(cost, 0.0002)
        self.assertIn("traditional or folk music from a specific region", prompts[0])  # the assumption that fired
        self.assertIn("bestätigt die Annahme", prompts[0])

    def test_dislike_asks_what_does_not_fit(self):
        prompts = []
        ask = lambda p: (prompts.append(p), ({"tag": "Jam-Session", "terms": ["Jamsession"]}, 0.0))[1]  # noqa: E731
        tag, terms, _ = extract(-1, "format", "pure_regional", "Soundpresse Jamsession", "", SOUNDPRESSE, load(), ask)
        self.assertEqual(terms, ["Jamsession"])
        self.assertIn("wegen des Formats", prompts[0])


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class ProcessTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        source = self.conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]
        self.ids = {}
        for title, vote, reason in (("liked", 1, None), ("no reason", -1, None), ("too late", -1, "termin"),
                                    ("not my music", -1, "musik")):
            mid = self.conn.execute(
                "INSERT INTO materials (source_id, url, title, starts_at, venue, status, text)"
                " VALUES (%s, %s, %s, %s, 'Gängeviertel', 'done', 'DIY, Konzert') RETURNING id",
                (source, f"https://x/{title}", title, datetime.now(timezone.utc) + timedelta(days=1)),
            ).fetchone()[0]
            fid = self.conn.execute(
                "INSERT INTO findings (material_id, summary, model, prompt_version, extra) VALUES (%s, '', 'm', 'v', %s)"
                " RETURNING id", (mid, SOUNDPRESSE),
            ).fetchone()[0]
            self.conn.execute(
                "INSERT INTO votes (finding_id, chat_id, channel, vote, reason, seen) VALUES (%s, 1, 'push', %s, %s, %s)",
                (fid, vote, reason, json.dumps({"question": "pure_regional"})),
            )
            self.ids[title] = fid
        self.env = mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "test"})
        self.env.start()
        self.log = mock.patch("worker.dna.db.log")
        self.log.start()

    def tearDown(self):
        self.env.stop()
        self.log.stop()
        self.conn.close()

    def test_likes_and_music_or_format_dislikes_get_a_dna_once(self):
        from worker.dna import process

        ask = lambda p: ({"tag": "Live · arabisch/türkisch", "terms": ["Oud", "Darbuka"]}, 0.0001)  # noqa: E731
        self.assertEqual(process(self.conn, ask=ask), 2)
        self.assertEqual(process(self.conn, ask=ask), 0)  # once
        rows = dict(self.conn.execute("SELECT finding_id, status FROM taste_dna"))
        self.assertEqual(rows, {self.ids["liked"]: "proposed", self.ids["not my music"]: "proposed"})
        terms = self.conn.execute("SELECT terms FROM taste_dna WHERE finding_id = %s", (self.ids["liked"],)).fetchone()[0]
        self.assertEqual(terms, ["Oud", "Darbuka"])

    def test_nothing_found_and_failures(self):
        from worker.dna import process

        def broken(p):
            raise RuntimeError("HTTP 500")

        self.assertEqual(process(self.conn, ask=broken), 0)  # stays pending
        self.assertEqual(process(self.conn, ask=lambda p: ({"tag": "", "terms": ["Saz"]}, 0.0)), 2)
        self.assertEqual({r[0] for r in self.conn.execute("SELECT status FROM taste_dna")}, {"empty"})

    def test_t45b_vote_without_snapshot_and_page_not_read(self):
        """The 👍 on Soundpresse came before T39 (no snapshot) and its page text had been reset."""
        from worker.dna import process

        fid = self.ids["liked"]
        self.conn.execute("UPDATE votes SET seen = NULL WHERE finding_id = %s", (fid,))
        self.conn.execute("UPDATE findings SET extra = NULL, jev = %s WHERE id = %s",
                          (json.dumps({"pure_regional": 0.52, "harsh_noise": 0.05, "never_pop": 0.1}), fid))
        prompts, reads = [], []

        def read(url, get, links, starts_at):
            reads.append(url)
            return SOUNDPRESSE

        def ask(prompt):
            prompts.append(prompt)
            return {"tag": "Live · arabisch/türkisch", "terms": ["Oud", "Darbuka"]}, 0.0

        states = []

        def decide(key, state, qs):  # Jev with the whole page: the regional question leads
            states.append(state)
            return {"pure_regional": 0.62, "synth_industrial": 0.2, "never_pop": 0.1}, 0.00003

        process(self.conn, ask=ask, read=read, decide=decide)
        self.assertEqual(reads, ["https://x/liked"])
        self.assertTrue(all("Oud, Riq, Nay und Darbuka" in s["description"] for s in states))
        self.assertEqual(len(states), 1)  # only the vote without a snapshot
        liked = [p for p in prompts if "Event: liked" in p][0]
        self.assertIn("traditional or folk music from a specific region", liked)  # the closest question
        self.assertIn("Oud, Riq, Nay und Darbuka", liked)  # the page, read now
        row = self.conn.execute("SELECT terms, status FROM taste_dna WHERE finding_id = %s", (fid,)).fetchone()
        self.assertEqual(row, (["Oud", "Darbuka"], "proposed"))
        self.assertIn("Darbuka", self.conn.execute("SELECT extra FROM findings WHERE id = %s", (fid,)).fetchone()[0])

    def test_t67_no_evidence_no_dna(self):
        """Punkerstammtisch: a title, the list line and an empty page — nothing to name the music by."""
        from worker.dna import process

        fid = self.ids["not my music"]
        self.conn.execute("UPDATE findings SET extra = NULL WHERE id = %s", (fid,))
        self.conn.execute("UPDATE materials SET title = 'Punkerstammtisch', text = 'Performance; Goldener Salon; mit Rundlauf'"
                          " WHERE id = (SELECT material_id FROM findings WHERE id = %s)", (fid,))
        prompts = []

        def ask(prompt):
            prompts.append(prompt)
            return {"tag": "DJ-Sets und Bass", "terms": ["Rundlauf"]}, 0.0

        self.assertEqual(process(self.conn, ask=ask, read=lambda *a: ""), 1)  # only the 👍 with a description
        self.assertFalse([p for p in prompts if "Punkerstammtisch" in p])
        rows = dict(self.conn.execute("SELECT finding_id, status FROM taste_dna"))
        self.assertEqual(rows, {self.ids["liked"]: "empty", fid: "no_evidence"})
        self.assertEqual(process(self.conn, ask=ask, read=lambda *a: ""), 0)  # not asked again

    def test_no_key_no_calls(self):
        from worker.dna import process

        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": ""}):
            self.assertEqual(process(self.conn, ask=lambda p: self.fail("called")), 0)


if __name__ == "__main__":
    unittest.main()
