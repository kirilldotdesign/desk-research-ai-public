"""SPEC 2 part 15 T77: every collector run leaves one row per source (in window / new / error) — no network."""

import os
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from collector.venues import BERLIN


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class SourceRunsTest(unittest.TestCase):
    def test_a_row_per_source_with_counts_or_the_error(self):
        import psycopg

        from collector import main as collector

        conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        working = conn.execute("SELECT id, kind, url FROM sources WHERE kind = 'knust'").fetchone()
        broken = conn.execute("SELECT id, kind, url FROM sources WHERE kind = 'concertnews_json'").fetchone()
        soon = datetime.now(BERLIN) + timedelta(days=2)
        event = {"url": "https://k/1", "title": "Teratoma", "text": "Live", "starts_at": soon, "venue": "Knust"}

        def fetch(url):
            if url == broken[2]:
                raise RuntimeError("HTTP Error 403: Forbidden")
            return ""

        with mock.patch.object(collector.db, "connect", lambda: conn), \
                mock.patch.object(collector, "fetch", fetch), \
                mock.patch.object(collector, "full_text", lambda c, k, e: e), \
                mock.patch.dict(collector.PARSERS, {"knust": lambda page: [event]}):
            conn.execute("UPDATE sources SET active = false")
            with mock.patch.object(collector.db, "init_schema", lambda c: None):
                conn.execute("UPDATE sources SET active = true WHERE id IN (%s, %s)", (working[0], broken[0]))
                collector.main()
                collector.main()  # second run: the event is known, nothing new
        rows = conn.execute(
            "SELECT run_id, source_id, in_window, new, error FROM source_runs ORDER BY run_id, source_id"
        ).fetchall()
        first, second = sorted({r[0] for r in rows})
        by = {(r[0], r[1]): r[2:] for r in rows}
        self.assertEqual(by[(first, working[0])], (1, 1, None))
        self.assertEqual(by[(second, working[0])], (1, 0, None))
        self.assertEqual(by[(first, broken[0])][:2], (0, 0))
        self.assertIn("HTTP Error 403", by[(first, broken[0])][2])
        conn.close()


if __name__ == "__main__":
    unittest.main()
