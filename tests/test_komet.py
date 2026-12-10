"""SPEC 2 part 11 T63: KOMET Musik Bar — saved 10.12.2026, ISO-8859-1, dates without a year — no network."""

import unittest
from datetime import datetime

from collector.main import decode
from collector.venues import BERLIN, parse_komet
from tests.helpers import FIXTURES, VenueChecks

SAVED = datetime(2026, 12, 10, 12, 0, tzinfo=BERLIN)


class KometTest(VenueChecks, unittest.TestCase):
    venue = "KOMET Musik Bar"

    @classmethod
    def setUpClass(cls):
        cls.events = parse_komet(decode((FIXTURES / "komet.html").read_bytes()), now=SAVED)

    def by_title(self, start):
        return [e for e in self.events if e["title"].startswith(start)][0]

    def test_rockin_steady(self):
        e = self.by_title("ROCKIN' STEADY!")
        self.assertEqual(e["starts_at"], datetime(2026, 12, 10, 21, 0, tzinfo=BERLIN))
        self.assertIn("Rocksteady Ska Reggae", e["text"])
        self.assertNotIn("Beginn", e["text"])

    def test_umlauts_and_the_italian_night(self):
        e = self.by_title("The ITALIAN Night")
        self.assertEqual(e["starts_at"].strftime("%d.%m %H:%M"), "18.12 20:00")
        self.assertIn("Folklore aus Sizilien", e["text"])
        self.assertIn("schönste", self.by_title("Sonntag ist der")["title"])  # ISO-8859-1 read right
        self.assertNotIn("�", " ".join(e["title"] + e["text"] for e in self.events))

    def test_closed_is_not_an_event(self):
        self.assertFalse([e for e in self.events if e["title"].upper().startswith("GESCHLOSSEN")])

    def test_bandcamp_link_kept(self):
        self.assertIn("https://weirdbloomband.bandcamp.com", self.by_title("BASTER'S BEATBOX!")["links"])

    def test_aggregator_spellings_are_the_same_venue(self):
        from collector.dedup import same_venue

        for name in ("Komet", "KOMET", "Komet St. Pauli", "Komet Musik Bar"):
            self.assertTrue(same_venue(name, "KOMET Musik Bar"), name)

    def test_january_dates_get_next_year(self):
        jan = parse_komet("<tr><td><b>Do</b></td><td><b>14.01.</b></td><td><b>ROCKIN' STEADY!</b><br>Beginn: 21:00</td></tr>",
                          now=SAVED)
        self.assertEqual(jan[0]["starts_at"].year, 2027)


if __name__ == "__main__":
    unittest.main()
