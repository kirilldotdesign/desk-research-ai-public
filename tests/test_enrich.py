"""SPEC 2 part 4: the second step — who is read whole (T34) — no network."""

import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from unittest import mock

from tests.helpers import page
from worker.enrich import is_deep, page_text, suspect
from worker.jev import event_state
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


class PageTextTest(unittest.TestCase):
    """T35: the event's own page, saved 04.12.2026; the list line had 17–65 characters."""

    def test_the_description_from_four_venue_pages(self):
        cases = {
            "event_stubnitz.html": "progressive rock | psychedelic rock",
            "event_knust.html": "Ihre Musik ist ebenso Folk- wie Indierock",
            "event_hafenklang.html": "old-school death metal outfit Teratoma",
            "event_markthalle.html": "Sharaktah ist zurück!",
        }
        for name, phrase in cases.items():
            text = page_text(page(name))
            self.assertIn(phrase, text, name)
            self.assertGreater(len(text), 1000, name)
            self.assertLessEqual(len(text), 1500, name)
            self.assertNotIn("function(", text, name)

    def test_scripts_menus_and_cookie_banners_are_left_out(self):
        html = (
            "<html><body class='cookie-consent-pending'><nav><a>Programm und Tickets und Gutscheine und mehr</a></nav>"
            "<div class='cookie-banner'><p>Wir verwenden Cookies, um dir das beste Erlebnis zu bieten</p></div>"
            "<script>var x = 'a very long script line that is not text at all';</script>"
            "<p>kurz</p><p>Harsh noise wall from Osaka, three hours without a break.</p></span></b>"
            "<p>Harsh noise wall from Osaka, three hours without a break.</p></body></html>"
        )
        self.assertEqual(page_text(html), "Harsh noise wall from Osaka, three hours without a break.")
        self.assertEqual(page_text(""), "")

    def test_jev_gets_the_page_after_the_list_line(self):
        state = event_state("Knust", "Nichtseattle", None, "Konzert", "Live", "Liedermacherin", "Folk- wie Indierock")
        self.assertEqual(state["description"], "Liedermacherin\n\nFolk- wie Indierock")
        self.assertEqual(event_state("K", "T", None, "", "", "x" * 2000)["description"], "x" * 1500)
        self.assertNotIn("description", event_state("K", "T", None, "", "", None, ""))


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

    def test_the_page_is_stored_once_and_a_dead_page_loses_nothing(self):
        from worker.enrich import enrich

        self.add("knust", dict(CALM, harsh_noise=0.0), venue="Knust")
        self.add("dead", dict(CALM, harsh_noise=0.0), text="Live")

        def get(url):
            if url.endswith("dead"):
                raise OSError("HTTP 404")
            return page("event_knust.html")

        with mock.patch("worker.enrich.db.log") as log:
            self.assertEqual(enrich(self.conn, get, TASTE, self.now), 2)
            self.assertEqual(enrich(self.conn, get, TASTE, self.now), 0)  # once per event
        self.assertIn("не пришла", log.call_args.args[1])
        rows = dict(self.conn.execute("SELECT id, extra FROM findings WHERE enriched_at IS NOT NULL").fetchall())
        self.assertIn("Folk- wie Indierock", rows[self.ids["knust"]])
        self.assertIsNone(rows[self.ids["dead"]])


if __name__ == "__main__":
    unittest.main()
