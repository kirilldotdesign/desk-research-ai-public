"""T4: Molotow parser on the saved page; SPEC 2 part 3 T31: the whole text from the event's own page."""

import json
import os
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from collector.venues import BERLIN, molotow_detail, parse_molotow
from tests.helpers import VenueChecks, page

KOMFORT = "https://molotowclub.com/programm/programm.php?nr=67028"
TEASER = "Konzert, Club; Du betrittst den Raum. Ein tiefer Sinuston schiebt alles weg. Ein mieser R..."


class MolotowTest(VenueChecks, unittest.TestCase):
    venue = "Molotow"

    @classmethod
    def setUpClass(cls):
        cls.events = parse_molotow(page("molotow.html"))

    def test_known_event(self):
        fat_dog = [e for e in self.events if e["title"].startswith("FAT DOG")][0]
        self.assertEqual(fat_dog["url"], "https://molotowclub.com/programm/programm.php?nr=66340")
        self.assertEqual(fat_dog["starts_at"].strftime("%Y-%m-%d %H:%M"), "2026-11-05 19:00")
        self.assertIn("Support: SILVERWINGKILLER", fat_dog["title"])
        self.assertTrue(fat_dog["text"].startswith("Konzert, Club"))
        death_valley = [e for e in self.events if e["title"] == "DEATH VALLEY GIRLS"][0]
        self.assertTrue(death_valley["text"].startswith("Konzert, Top Ten Bar"))


class MolotowDetailTest(unittest.TestCase):
    def test_list_cuts_the_text_the_event_page_has_it_whole(self):
        listed = parse_molotow(page("molotow.html"))
        self.assertTrue(all(e["text"].endswith("...") for e in listed))
        text = molotow_detail(page("molotow_event.html"))  # KOMFORTRAUSCHEN, saved 04.12.2026
        self.assertTrue(text.startswith("Konzert, Club; Du betrittst den Raum."))
        self.assertIn("Live Techno-Band aus Berlin", text)
        self.assertFalse(text.endswith("..."))
        self.assertIsNone(molotow_detail("<html>Wartungsarbeiten</html>"))


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class MolotowFullTextDbTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        self.source = self.conn.execute("SELECT id FROM sources WHERE kind = 'molotow'").fetchone()[0]
        starts = datetime.now(BERLIN).replace(microsecond=0) + timedelta(days=1)
        self.event = {"url": KOMFORT, "title": "KOMFORTRAUSCHEN", "text": TEASER, "starts_at": starts, "venue": "Molotow"}
        self.log = mock.patch("collector.main.db.log")
        self.log.start()

    def tearDown(self):
        self.log.stop()
        self.conn.close()

    def test_new_event_gets_the_whole_text(self):
        from collector.main import full_text, save

        event = full_text(self.conn, "molotow", self.event, get=lambda url: page("molotow_event.html"))
        self.assertIn("Techno-Band", event["text"])
        self.assertTrue(save(self.conn, self.source, None, event))
        stored = self.conn.execute("SELECT text FROM materials WHERE url = %s", (KOMFORT,)).fetchone()[0]
        self.assertIn("Techno-Band", stored)

    def test_page_down_keeps_the_cut_text_and_the_event(self):
        from collector.main import full_text

        def down(url):
            raise OSError("timeout")

        self.assertEqual(full_text(self.conn, "molotow", self.event, get=down)["text"], TEASER)

    def test_complete_text_is_not_fetched_again_and_other_sources_are_left_alone(self):
        from collector.main import full_text, save

        save(self.conn, self.source, None, full_text(self.conn, "molotow", self.event, get=lambda u: page("molotow_event.html")))
        again = full_text(self.conn, "molotow", self.event, get=lambda u: self.fail("fetched again"))
        self.assertIn("Techno-Band", again["text"])
        self.assertEqual(full_text(self.conn, "knust", self.event, get=lambda u: self.fail("not a detail source")), self.event)

    def test_stored_cut_text_is_replaced_and_jev_asks_again(self):
        from collector.main import full_text, save

        self.assertTrue(save(self.conn, self.source, None, self.event))  # collected before T31: cut text
        material = self.conn.execute("SELECT id FROM materials").fetchone()[0]
        self.conn.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version, jev, taste_artist, jev_at)"
            " VALUES (%s, 'x', 'm', 'v', %s::jsonb, false, now())",
            (material, json.dumps({"never": 0.6, "harsh_noise": 0.48})),
        )
        event = full_text(self.conn, "molotow", self.event, get=lambda u: page("molotow_event.html"))
        self.assertFalse(save(self.conn, self.source, None, event))  # not new
        text, jev = self.conn.execute(
            "SELECT m.text, f.jev FROM materials m JOIN findings f ON f.material_id = m.id"
        ).fetchone()
        self.assertIn("Techno-Band", text)
        self.assertIsNone(jev)


if __name__ == "__main__":
    unittest.main()
