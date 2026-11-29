"""SPEC 2 v5 T23: the acts of an event as their own field (pages saved 29.11.2026)."""

import os
import unittest
from datetime import datetime
from pathlib import Path

from collector.venues import (
    BERLIN,
    parse_hafenklang,
    parse_krach,
    parse_ohschonhell,
    parse_sperrstunde,
    parse_vamh,
    split_acts,
)
from tests.helpers import page


def acts(events, title_start):
    return [e for e in events if e["title"].startswith(title_start)][0]["artists"]


class SourcesTest(unittest.TestCase):
    def test_sperrstunde_series_name_is_not_an_artist(self):
        # live 29.11: title "Permanently Shadowed" is the series, the five acts are in the first text line
        self.assertEqual(
            acts(parse_sperrstunde(page("sperrstunde-1129.html")), "Permanently Shadowed"),
            ["Birthed", "Jugendwerkhof", ".PK.", "smr.tni", "Tintin Patrone"],
        )

    def test_sperrstunde_genre_line_gives_no_artists(self):
        events = parse_sperrstunde(page("sperrstunde-1129.html"))
        self.assertTrue(all("|" not in a for e in events for a in e["artists"]))

    def test_krach_lineup_line(self):
        events = parse_krach(page("krach-1129.html"))
        self.assertEqual(
            acts(events, "Excrementory Grindfuckers"), ["Excrementory Grindfuckers", "Midnight Prey", "Ritvs"]
        )
        self.assertEqual(acts(events, "Baby Lasagna"), ["Baby Lasagna"])  # no lineup line: the card is one band

    def test_hafenklang_title_with_support(self):
        events = parse_hafenklang(page("hafenklang-1129.html"))
        self.assertEqual(acts(events, "Evanora"), ["Evanora", "Angus Scratch Green", "San Cha"])
        self.assertEqual(acts(events, "NOWAR"), ["NOWAR", "Offcell"])
        self.assertEqual(acts(events, "OFF THE RADAR CLUB***Nadja"), ["Nadja", "MoE", "Slap Rash"])
        self.assertEqual(acts(events, "Loud Women Fest"), [])  # a festival name is not an act
        self.assertEqual(acts(events, "Toxic"), [])  # parties: no acts from the title

    def test_vamh_mit(self):
        events = parse_vamh(page("vamh-1129.html"))
        self.assertEqual(acts(events, "HOKETUS 2"), ["La Festa delle Rane", "Chien Fer", "Brutto"])

    def test_ohschonhell_only_names_after_w(self):
        events = parse_ohschonhell(page("ohschonhell.json"))
        self.assertEqual(acts(events, "VinylTaxi w/ Constantin Groll"), ["Constantin Groll"])
        self.assertEqual(acts(events, "Trance with Friends"), [])
        self.assertEqual(acts(events, "OPEN DECKS by ODC"), [])


class SplitActsTest(unittest.TestCase):
    def test_ampersand_stays_one_act(self):
        self.assertEqual(split_acts("Dosenstolz + Valy & The Vodkas"), ["Dosenstolz", "Valy & The Vodkas"])

    def test_labels_and_tails_go(self):
        self.assertEqual(
            split_acts("Live: Nic Krog, Djs: Ratkat, Felix Kröcher - 4h Set, STEVEN SHADE | TECHNO"),
            ["Nic Krog", "Ratkat", "Felix Kröcher", "STEVEN SHADE"],
        )

    def test_brackets_with_commas_do_not_split(self):
        self.assertEqual(split_acts("Ultra Light Plus DJs (aka Syrtaki, Thomas Hoffmann)"), ["Ultra Light Plus DJs"])


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class SaveArtistsTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        self.source = self.conn.execute("SELECT id FROM sources WHERE kind = 'sperrstunde'").fetchone()[0]
        self.event = {
            "url": "https://www.sperrstunde.org/events/2026-12-04-permanently-shadowed",
            "title": "Permanently Shadowed",
            "text": "Konzert",
            "starts_at": datetime(2026, 12, 4, 19, 30, tzinfo=BERLIN),
            "venue": "MS Stubnitz",
            "artists": ["Birthed", "Jugendwerkhof"],
        }

    def tearDown(self):
        self.conn.close()

    def artists(self):
        return self.conn.execute("SELECT artists FROM materials WHERE url = %s", (self.event["url"],)).fetchone()[0]

    def test_saved_with_artists(self):
        from collector.main import save

        self.assertTrue(save(self.conn, self.source, None, self.event, True))
        self.assertEqual(self.artists(), ["Birthed", "Jugendwerkhof"])

    def test_old_row_gets_artists_on_the_next_run_and_stays_not_new(self):
        from collector.main import save

        self.assertTrue(save(self.conn, self.source, None, dict(self.event, artists=[]), True))
        self.conn.execute("UPDATE materials SET artists = NULL")  # collected before T23
        self.assertFalse(save(self.conn, self.source, None, self.event, True))
        self.assertEqual(self.artists(), ["Birthed", "Jugendwerkhof"])

    def test_event_without_artists_key(self):
        from collector.main import save

        event = {k: v for k, v in self.event.items() if k != "artists"}
        self.assertTrue(save(self.conn, self.source, None, event, True))
        self.assertEqual(self.artists(), [])


if __name__ == "__main__":
    unittest.main()
