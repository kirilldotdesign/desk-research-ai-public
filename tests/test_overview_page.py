"""SPEC 2 part 15 T79: the overview page at / (sources with their runs, events with the decision); the feed at /lenta."""

import json
import os
import threading
import unittest
import urllib.request
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from bot.events import BERLIN

INFO = "Live im Saal, die Band spielt ihr neues Album. " * 4


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class OverviewPageTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        knust = self.conn.execute("SELECT id FROM sources WHERE kind = 'knust'").fetchone()[0]
        cn = self.conn.execute("SELECT id FROM sources WHERE kind = 'concertnews_json'").fetchone()[0]
        run = self.conn.execute("INSERT INTO runs (service, status) VALUES ('collector', 'finished') RETURNING id").fetchone()[0]
        self.conn.execute("INSERT INTO source_runs (run_id, source_id, in_window, new) VALUES (%s, %s, 12, 3)", (run, knust))
        self.conn.execute("INSERT INTO source_runs (run_id, source_id, error) VALUES (%s, %s, 'HTTP Error 403')", (run, cn))
        for title, jev in (("Teratoma", {"never_metal": 0.1, "harsh_noise": 0.4}), ("Weihnachtsjazz", {"never_metal": 0.9})):
            mid = self.conn.execute(
                "INSERT INTO materials (source_id, run_id, url, title, text, starts_at, venue, status)"
                " VALUES (%s, %s, %s, %s, %s, %s, 'Knust', 'done') RETURNING id",
                (knust, run, f"https://k/{title}", title, INFO, datetime.now(BERLIN) + timedelta(days=2)),
            ).fetchone()[0]
            self.conn.execute(
                "INSERT INTO findings (material_id, summary, model, prompt_version, jev, enriched_at)"
                " VALUES (%s, '', 'm', 'v', %s::jsonb, now())",
                (mid, json.dumps(jev)),
            )

    def tearDown(self):
        self.conn.close()

    def test_sources_runs_events_and_decisions(self):
        from bot import overview_page

        th = {"never_metal": 0.65, "harsh_noise": 0.5}
        with mock.patch("bot.push.current_thresholds", return_value=th):
            page = overview_page.render(self.conn)
            only = overview_page.render(self.conn, {"label": "Stopp-Liste"})
        self.assertIn("Quellen", page)
        self.assertIn('title="12 im Fenster, 3 neu">12<', page)
        self.assertIn('title="HTTP Error 403">✕<', page)
        self.assertIn("Teratoma", page)
        self.assertIn("Radar-Kandidat", page)
        self.assertIn("Stopp-Liste <b>1</b>", page)
        self.assertIn("Harsh Noise 0.40 / 0.50", page)
        self.assertIn("Weihnachtsjazz", only)
        self.assertNotIn(">Teratoma<", only)

    def test_served_at_root_and_the_feed_at_lenta(self):
        from bot import main as bot

        server = ThreadingHTTPServer(("127.0.0.1", 0), bot.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with mock.patch.dict(os.environ, {"DATABASE_URL": os.environ["TEST_DATABASE_URL"]}):
                root = urllib.request.urlopen(base + "/?quelle=Knust").read().decode()
                lenta = urllib.request.urlopen(base + "/lenta").read().decode()
        finally:
            server.shutdown()
            server.server_close()
        self.assertIn("Clubnacht · Übersicht", root)
        self.assertIn("Nur Quelle <b>Knust</b>", root)
        self.assertNotIn("Übersicht", lenta)
        self.assertIn("<html", lenta.lower())


if __name__ == "__main__":
    unittest.main()
