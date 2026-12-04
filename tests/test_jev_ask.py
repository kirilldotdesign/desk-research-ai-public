"""SPEC 2 part 3 T33: calibration run — asks Jev about the labelled events, writes nothing — no network."""

import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tools.jev_ask import ask_all, labelled_ids


class LabelledIdsTest(unittest.TestCase):
    def test_the_labelled_events(self):
        ids = labelled_ids()
        self.assertEqual(len(ids), 64)  # 04.12: 63 of 67 still in the base + Permanently Shadowed under its new id
        self.assertIn(6228, ids)  # Banda Entopica, "go"


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class AskAllTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        source = self.conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]
        past = datetime.now(timezone.utc) - timedelta(days=5)  # labelled events are past: still asked
        self.ids = [
            self.conn.execute(
                "INSERT INTO materials (source_id, url, title, starts_at, venue, status, text)"
                " VALUES (%s, %s, %s, %s, 'Knust', 'done', 'Live') RETURNING id",
                (source, f"https://k/{title}", title, past),
            ).fetchone()[0]
            for title in ("Banda Entopica", "Broken", "Not labelled")
        ]

    def tearDown(self):
        self.conn.close()

    def test_answers_rounded_failures_left_out_nothing_written(self):
        def ask(key, state, qs):
            self.assertIn("never_metal", qs)
            if state["title"] == "Broken":
                raise RuntimeError("HTTP 500")
            return {"never_metal": 0.123, "harsh_noise": 0.9}, 0.0001

        out, cost = ask_all(self.conn, "k", self.ids[:2], ask=ask)
        self.assertEqual(out, {str(self.ids[0]): {"harsh_noise": 0.9, "never_metal": 0.12}})
        self.assertAlmostEqual(cost, 0.0001)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM findings").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
