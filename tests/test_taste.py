"""SPEC 2 v5 T22 / T25: taste.yaml — stop list, Jev questions, DADA DANCE artists, push thresholds."""

import json
import unittest
from pathlib import Path

from tools.build_taste import artist_names
from worker.taste import load, norm_artist, wants_push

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


class PushTest(unittest.TestCase):
    """SPEC 2 v5 T25: thresholds calibrated on Kirill's labels of 29.11 (Jev's real answers)."""

    @classmethod
    def setUpClass(cls):
        cls.th = load()["thresholds"]
        data = Path(__file__).resolve().parent / "fixtures" / "jev-calibration-answers.json"
        cls.events = json.loads(data.read_text(encoding="utf-8"))["events"]

    def test_all_three_go_events_are_pushed(self):
        go = {k: e for k, e in self.events.items() if e["label"] == "go"}
        self.assertEqual(set(go), {"6228", "6860", "9289"})  # Banda Entopica, Evanora, Permanently Shadowed
        self.assertTrue(all(wants_push(e["jev"], False, self.th) for e in go.values()))

    def test_no_events_stay_quiet(self):
        no = [e for e in self.events.values() if e["label"] == "no"]
        self.assertGreater(len(no), 60)
        false_pushes = sum(wants_push(e["jev"], False, self.th) for e in no)
        self.assertLessEqual(false_pushes / len(no), 0.05)  # KPI: ≤ 5 %

    def test_dada_dance_artist_always_and_unasked_never(self):
        self.assertTrue(wants_push({"never": 0.99}, True, self.th))
        self.assertFalse(wants_push(None, False, self.th))
        self.assertFalse(wants_push({"never": 0.7, "harsh_noise": 0.99}, False, self.th))


if __name__ == "__main__":
    unittest.main()
