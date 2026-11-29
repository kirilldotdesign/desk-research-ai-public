"""SPEC 2 v5 T22: taste.yaml — stop list from the labelling of 29.11, Jev questions, DADA DANCE artists."""

import unittest

from tools.build_taste import artist_names
from worker.taste import load, norm_artist

LABELLED_NEVER = [  # «… niemals» from eval/jev-calibration-labels-*.json
    "Weihnachten", "Singer-Songwriter", "Jazz", "Free Jazz", "Soul", "Deutschpop", "Deutschpunk",
    "Westeuropäischer Folk", "Drum & Bass", "Metal", "Glam Metal", "Black Metal", "80s Funk",
    "Latin Hip-Hop", "Darkwave", "Gothic", "Post-Punk", "House", "UK Garage",
]


class TasteFileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.taste = load()
        cls.artists = {norm_artist(a) for a in cls.taste["artists"]}

    def test_all_19_labelled_never_styles(self):
        for style in LABELLED_NEVER:
            self.assertIn(style, self.taste["never"])

    def test_five_yes_questions(self):
        self.assertEqual(
            set(self.taste["questions"]),
            {"harsh_noise", "synth_industrial", "pure_regional", "roots_reggae", "vintage_dj"},
        )
        self.assertTrue(all(len(q) > 40 for q in self.taste["questions"].values()))

    def test_artists_from_the_folder(self):
        self.assertGreater(len(self.artists), 2000)
        self.assertIn(norm_artist("Gabi Lunca"), self.artists)

    def test_no_placeholders_or_personal_labels(self):
        for label in ("Unknown Artist", "Various Artists", "OWN", "RVB", "DGV", "Charts", "Cover", "Weird"):
            self.assertNotIn(norm_artist(label), self.artists)


class ArtistNamesTest(unittest.TestCase):
    def test_commas_split_long_names_only(self):
        self.assertEqual(
            artist_names("Abelardo Carbonó, Quantic"), {"Abelardo Carbonó, Quantic", "Abelardo Carbonó", "Quantic"}
        )
        self.assertEqual(artist_names("Chris, Cosey"), {"Chris, Cosey"})

    def test_ampersand_keeps_the_band(self):
        self.assertEqual(artist_names("Bacao Rhythm & Steel Band"), {"Bacao Rhythm & Steel Band"})

    def test_placeholders_dropped(self):
        self.assertEqual(artist_names("Unknown Artist"), set())
        self.assertEqual(artist_names("  "), set())

    def test_norm_ignores_case_and_accents(self):
        self.assertEqual(norm_artist("ABELARDO CARBONÓ"), norm_artist("Abelardo Carbonó"))


if __name__ == "__main__":
    unittest.main()
