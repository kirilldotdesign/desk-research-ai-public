"""SPEC 2 part 5 T42: the worker loop survives a lost database; failed summaries are not retried forever."""

import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from worker import main as worker


class LoopTest(unittest.TestCase):
    def setUp(self):
        self.log = mock.patch("worker.main.db.log")
        self.log.start()

    def tearDown(self):
        self.log.stop()

    def test_no_database_on_reconnect_is_not_fatal(self):
        broken = mock.MagicMock()
        with mock.patch.object(worker, "process_new", side_effect=OSError("server closed the connection")), \
                mock.patch.object(worker, "retry_failed"), \
                mock.patch("worker.main.db.connect", side_effect=OSError("connection refused")):
            conn, _ = worker.cycle(broken, mock.MagicMock(), 0.0, clock=lambda: 1.0)
            self.assertIsNone(conn)  # no exception: the loop sleeps and tries again
            conn, _ = worker.cycle(None, mock.MagicMock(), 0.0, clock=lambda: 1.0)
            self.assertIsNone(conn)

    def test_the_database_comes_back(self):
        fresh = mock.MagicMock()
        jev = mock.MagicMock()
        with mock.patch("worker.main.db.connect", return_value=fresh), mock.patch.object(worker, "process_new"), \
                mock.patch.object(worker, "retry_failed"), mock.patch.object(worker, "enrich") as enrich:
            conn, _ = worker.cycle(None, jev, 0.0, clock=lambda: 1.0)
        self.assertIs(conn, fresh)
        jev.process.assert_called_once_with(fresh)
        enrich.assert_called_once_with(fresh)


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class RetryFailedTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        source = self.conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]
        now = datetime.now(timezone.utc)
        for title, days, attempts in (("soon", 2, 1), ("past", -2, 1), ("given up", 2, 3)):
            self.conn.execute(
                "INSERT INTO materials (source_id, url, title, starts_at, status, attempts)"
                " VALUES (%s, %s, %s, %s, 'failed', %s)",
                (source, f"https://x/{title}", title, now + timedelta(days=days), attempts),
            )

    def tearDown(self):
        self.conn.close()

    def test_only_upcoming_and_at_most_three_times(self):
        with mock.patch("worker.main.db.log"):
            worker.retry_failed(self.conn)
        back = [r[0] for r in self.conn.execute("SELECT title FROM materials WHERE status = 'new'")]
        self.assertEqual(back, ["soon"])

    def test_a_failure_counts(self):
        mid = self.conn.execute("SELECT id FROM materials WHERE title = 'soon'").fetchone()[0]
        self.conn.execute("UPDATE materials SET status = 'new' WHERE id = %s", (mid,))
        with mock.patch("worker.main.db.log"), mock.patch.object(worker, "ask_model", side_effect=RuntimeError("500")), \
                mock.patch("worker.main.db.start_run", return_value=1), mock.patch("worker.main.db.finish_run"):
            worker.process_new(self.conn)
        self.assertEqual(self.conn.execute("SELECT attempts FROM materials WHERE id = %s", (mid,)).fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
