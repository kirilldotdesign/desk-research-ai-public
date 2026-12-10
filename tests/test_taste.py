"""SPEC 2 v5 T22 / T25: taste.yaml — stop list, Jev questions, DADA DANCE artists, push thresholds."""

import json
import unittest
from pathlib import Path

from tools.build_taste import artist_names
from worker.taste import evidence, is_stop, load, norm_artist, stop_max, wants_push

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
        styles = [s for group in self.taste["never"].values() for s in group]
        for style in LABELLED_NEVER + ["Techno", "Schlager", "Reggaeton", "Deathcore", "Metalcore", "Grindcore"]:
            self.assertIn(style, styles)
        self.assertEqual(len(styles), len(set(styles)))  # every style in one group only
        self.assertEqual(len(styles), 31)  # 28 + Deathcore, Metalcore, Grindcore (SPEC 2 part 3 T32)

    def test_five_stop_groups_with_thresholds(self):
        groups = {"never_electronic", "never_metal", "never_pop", "never_wave_punk", "never_quiet"}
        self.assertEqual(set(self.taste["never"]), groups)
        self.assertEqual({q for q in self.taste["thresholds"] if is_stop(q)}, groups)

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
        # SPEC 2 part 3 T33: Jev's answers of 04.12 to the five stop questions, thresholds from taste.yaml
        cls.th = load()["thresholds"]
        data = Path(__file__).resolve().parent / "fixtures" / "jev-calibration-answers.json"
        cls.events = json.loads(data.read_text(encoding="utf-8"))["events"]

    def test_all_three_go_events_are_pushed(self):
        go = {k: e for k, e in self.events.items() if e["label"] == "go"}
        self.assertEqual(set(go), {"6228", "6860", "12797"})  # Banda Entopica, Evanora, Permanently Shadowed
        self.assertTrue(all(wants_push(e["jev"], False, self.th) for e in go.values()))

    def test_no_events_stay_quiet(self):
        no = [e for e in self.events.values() if e["label"] == "no"]
        self.assertGreater(len(no), 60)
        false_pushes = sum(wants_push(e["jev"], False, self.th) for e in no)
        self.assertLessEqual(false_pushes / len(no), 0.05)  # KPI: ≤ 5 %

    def test_stop_thresholds_keep_a_margin_for_banda_entopica(self):
        """Banda Entopica gets 0.45 on never_quiet: a stop threshold at or below that loses a 'go'."""
        banda = self.events["6228"]["jev"]
        self.assertTrue(all(t > banda[q] + 0.1 for q, t in self.th.items() if is_stop(q)))

    def test_dada_dance_artist_always_and_unasked_never(self):
        self.assertTrue(wants_push({"never": 0.99}, True, self.th))
        self.assertFalse(wants_push(None, False, self.th))
        self.assertFalse(wants_push({"never": 0.7, "harsh_noise": 0.99}, False, self.th))


class StopQuestionsTest(unittest.TestCase):
    """SPEC 2 part 3 T32: any of the five stop questions at or above its threshold stops the push."""

    TH = {"never_electronic": 0.65, "never_metal": 0.65, "harsh_noise": 0.5}

    def test_one_stop_answer_is_enough(self):
        ok = {"never_electronic": 0.1, "never_metal": 0.1, "harsh_noise": 0.9}
        self.assertTrue(wants_push(ok, False, self.TH))
        self.assertFalse(wants_push(dict(ok, never_electronic=0.8), False, self.TH))
        self.assertFalse(wants_push(dict(ok, never_metal=0.65), False, self.TH))

    def test_old_answers_without_the_new_questions_do_not_push(self):
        """Asked before T32 (only 'never'): no answer to never_* counts as 1.0 until Jev is asked again."""
        self.assertFalse(wants_push({"never": 0.1, "harsh_noise": 0.9}, False, self.TH))
        self.assertEqual(stop_max({"never_electronic": 0.2, "never_metal": 0.4}, self.TH), 0.4)
        self.assertEqual(stop_max({"never_electronic": 0.2}, self.TH), 1.0)


class EvidenceTest(unittest.TestCase):
    """SPEC 2 part 8 T55: no evidence, no push."""

    th = {"never_pop": 0.65, "vintage_dj": 0.5, "synth_industrial": 0.7}

    def test_vinyltaxi_title_only_is_a_guess(self):
        title = "VinylTaxi w/ Klaas Dörte Becker + Johannatan"
        jev = {"never_pop": 0.21, "vintage_dj": 0.52, "synth_industrial": 0.08}
        self.assertFalse(evidence(jev, False, self.th, title, title, None))
        self.assertTrue(evidence(jev, True, self.th, title, title, None))  # a DADA DANCE act
        self.assertTrue(evidence(jev, False, self.th, title, title, "Bandcamp X: vinyl, soul"))  # a profile
        self.assertTrue(evidence(jev, False, self.th, title, title, "Rare grooves from 45s. " * 8))  # a page

    def test_combichrist_jev_knows_the_act(self):
        jev = {"never_pop": 0.1, "vintage_dj": 0.02, "synth_industrial": 0.89}
        self.assertTrue(evidence(jev, False, self.th, "COMBICHRIST - Support: ALIENARE", "ELECTRONIC,METAL", None))



class SameheadsSnapshotTest(unittest.TestCase):
    """SPEC 2 part 10 T60: the one-time Sameheads snapshot in taste.yaml — no house / techno, no short names."""

    def test_snapshot(self):
        import re

        from worker.taste import load

        taste = load()
        acts = {a["name"]: a for a in taste["sameheads"]}
        self.assertTrue(taste["sameheads_reminder"])
        self.assertGreater(len(acts), 300)
        bathing = acts["Bathing Suits"]
        self.assertEqual((bathing["date"], bathing.get("live"), bathing.get("seen")), ("2026-12-05", True, True))
        for house in ("Richii", "Niklas Wandt", "Karolina Bnv", "DJ Fett Burger"):  # house / techno: out
            self.assertNotIn(house, acts)
        for generic in ("Charlie", "Giulia", "Pato", "NAP", "Juba"):  # Kirill 10.12: «raus»
            self.assertNotIn(generic, acts)
        self.assertTrue(all(len(re.sub(r"[^\w]", "", name)) > 4 for name in acts))
        self.assertGreater(len(taste["artists"]), 2000)  # the DADA DANCE list after it is still read

if __name__ == "__main__":
    unittest.main()
