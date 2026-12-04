"""SPEC 2 part 4: the second step — who is read whole (T34) — no network."""

import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from worker.enrich import is_deep, suspect
from worker.taste import load

TASTE = {
    "thresholds": {"never_electronic": 0.65, "never_pop": 0.65, "harsh_noise": 0.5, "synth_industrial": 0.7},
    "deep_venues": ["MS Stubnitz", "Knust", "Golden Pudel Club"],
}
LONG = "x" * 400
CALM = {"never_electronic": 0.1, "never_pop": 0.1}


class SuspectTest(unittest.TestCase):
    def test_clear_stop_style_is_left_alone_even_at_a_deep_venue(self):
        jev = dict(CALM, never_electronic=0.7, harsh_noise=0.45)
        self.assertFalse(suspect(jev, "", "Knust", TASTE))

    def test_close_to_a_threshold(self):
        self.assertTrue(suspect(dict(CALM, harsh_noise=0.3), LONG, "Molotow", TASTE))  # 0.6
        self.assertFalse(suspect(dict(CALM, harsh_noise=0.2), LONG, "Molotow", TASTE))  # 0.4

    def test_short_text(self):
        self.assertTrue(suspect(dict(CALM, harsh_noise=0.0), "Live-Konzert", "Molotow", TASTE))
        self.assertTrue(suspect(dict(CALM, harsh_noise=0.0), None, "Molotow", TASTE))

    def test_deep_venue_without_closeness(self):
        self.assertTrue(suspect(dict(CALM, harsh_noise=0.05), LONG, "Knust", TASTE))
        self.assertTrue(is_deep("MS STUBNITZ", TASTE["deep_venues"]))
        self.assertTrue(is_deep("Golden Pudel Club", TASTE["deep_venues"]))
        self.assertFalse(is_deep("Uebel & Gefährlich", TASTE["deep_venues"]))
        self.assertFalse(is_deep("", TASTE["deep_venues"]))

    def test_not_asked_yet(self):
        self.assertFalse(suspect(None, "", "Knust", TASTE))
        self.assertFalse(suspect({}, "", "Knust", TASTE))

    def test_taste_yaml_has_the_eight_deep_venues(self):
        venues = load()["deep_venues"]
        for name in ("MS Stubnitz", "Knust", "Hafenklang", "Markthalle", "SENDER", "Lilli Escher", "Frau Hedi"):
            self.assertIn(name, venues)
        self.assertTrue(is_deep("Golden Pudel Club", venues))


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class EnrichDbTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        self.source = self.conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]
        self.now = datetime.now(timezone.utc)
        self.ids = {}

    def tearDown(self):
        self.conn.close()

    def add(self, title, jev, venue="Molotow", text=LONG, days=2, pushed=False, enriched=False):
        mid = self.conn.execute(
            "INSERT INTO materials (source_id, url, title, starts_at, venue, status, text)"
            " VALUES (%s, %s, %s, %s, %s, 'done', %s) RETURNING id",
            (self.source, f"https://e/{title}", title, self.now + timedelta(days=days), venue, text),
        ).fetchone()[0]
        self.ids[title] = self.conn.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version, jev, taste_pushed_at, enriched_at)"
            " VALUES (%s, '', 'm', 'v', %s::jsonb, CASE WHEN %s THEN now() END, CASE WHEN %s THEN now() END)"
            " RETURNING id",
            (mid, None if jev is None else json.dumps(jev), pushed, enriched),
        ).fetchone()[0]

    def titles(self, **kw):
        from worker.enrich import suspects

        return [url.rsplit("/", 1)[1] for _fid, url, _venue, _text in suspects(self.conn, TASTE, self.now, **kw)]

    def test_who_is_read_whole(self):
        self.add("close", dict(CALM, harsh_noise=0.3))
        self.add("short", dict(CALM, harsh_noise=0.0), text="Live")
        self.add("knust", dict(CALM, harsh_noise=0.0), venue="Knust")
        self.add("techno", dict(CALM, never_electronic=0.7, harsh_noise=0.3))
        self.add("far", dict(CALM, harsh_noise=0.1))
        self.add("done before", dict(CALM, harsh_noise=0.3), enriched=True)
        self.add("pushed", dict(CALM, harsh_noise=0.6), pushed=True)
        self.add("not asked", None)
        self.add("in 20 days", dict(CALM, harsh_noise=0.3), days=20)
        self.add("past", dict(CALM, harsh_noise=0.3), days=-1)
        self.assertEqual(sorted(self.titles()), ["close", "knust", "short"])
        self.assertEqual(len(self.titles(limit=2)), 2)


if __name__ == "__main__":
    unittest.main()
