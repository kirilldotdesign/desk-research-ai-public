"""SPEC 2 v5 T24: Jev questions, answers in findings.jev — no network (Jev's answer is faked)."""

import io
import json
import os
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from worker import jev as jevmod
from worker.jev import Jev, Stop, artist_match, decide, event_state, questions
from worker.taste import load, norm_artist

TASTE = {
    "never": {"never_quiet": ["Jazz"], "never_electronic": ["Techno"]},
    "questions": {"harsh_noise": "Is this  harsh noise?", "roots_reggae": "Is this roots reggae?"},
    "artists": ["Gabi Lunca", "Bacao Rhythm & Steel Band"],
}


class QuestionsTest(unittest.TestCase):
    def test_ten_questions_from_the_real_taste_file(self):
        """SPEC 2 part 3 T32: five narrow stop-list questions instead of one."""
        qs = questions(load())
        self.assertEqual(
            set(qs),
            {"never_electronic", "never_metal", "never_pop", "never_wave_punk", "never_quiet",
             "harsh_noise", "synth_industrial", "pure_regional", "roots_reggae", "vintage_dj"},
        )
        self.assertTrue(all(q["type"] == "noul" for q in qs.values()))
        self.assertIn("Techno", qs["never_electronic"]["instructions"])
        self.assertIn("Deathcore", qs["never_metal"]["instructions"])
        self.assertIn("Weihnachten", qs["never_quiet"]["instructions"])
        self.assertNotIn("Techno", qs["never_metal"]["instructions"])

    def test_whitespace_in_questions_is_folded(self):
        self.assertEqual(questions(TASTE)["harsh_noise"]["instructions"], "Is this harsh noise?")

    def test_state_has_the_artists_not_only_the_series(self):
        state = event_state("MS Stubnitz", "Permanently Shadowed", ["Birthed", "smr.tni"], "Konzert", "Harsh Noise", "x" * 5000)
        self.assertEqual(state["artists"], "Birthed, smr.tni")
        self.assertEqual(len(state["description"]), jevmod.TEXT_CHARS)
        self.assertNotIn("artists", event_state("Pudel", "Clubnacht", [], "Party", "", ""))


class ArtistMatchTest(unittest.TestCase):
    known = {norm_artist(a) for a in TASTE["artists"]}

    def test_act_in_dada_dance(self):
        self.assertTrue(artist_match(["Someone", "GABI LUNCA"], "Balkan Night", self.known))

    def test_title_counts_only_without_lineup(self):
        self.assertTrue(artist_match([], "Gabi Lunca", self.known))
        self.assertFalse(artist_match(["Someone"], "Gabi Lunca", self.known))
        self.assertFalse(artist_match([], "Gabi Lunca Tribute Night", self.known))


def http_error(code, body=""):
    return urllib.error.HTTPError(jevmod.URL, code, "x", {}, io.BytesIO(body.encode()))


class DecideTest(unittest.TestCase):
    def test_answers_and_cost(self):
        payload = {"answers": {"never": {"noul": 0.1}, "harsh_noise": {"noul": 0.93}}, "usage": {"cost": 0.00002}}
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = json.dumps(payload).encode()
        with mock.patch("urllib.request.urlopen", return_value=resp):
            answers, cost = decide("k", {"title": "x"}, questions(TASTE))
        self.assertEqual(answers, {"never": 0.1, "harsh_noise": 0.93})
        self.assertAlmostEqual(cost, 0.00002)

    def test_key_and_credit_problems_stop(self):
        for code in (401, 403, 402):
            with mock.patch("urllib.request.urlopen", side_effect=http_error(code, "no credits")):
                with self.assertRaises(Stop):
                    decide("k", {}, {})

    def test_t42_retry_after_is_capped_and_no_sleep_after_the_last_try(self):
        err = lambda: http_error(429)  # noqa: E731
        errors = [err(), err(), err()]
        for e in errors:
            e.headers = {"Retry-After": "3600"}
        with mock.patch("urllib.request.urlopen", side_effect=errors), mock.patch("worker.jev.time.sleep") as sleep:
            with self.assertRaises(RuntimeError):
                decide("k", {}, {})
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [jevmod.MAX_WAIT, jevmod.MAX_WAIT])

    def test_other_error_is_runtime_error(self):
        with mock.patch("urllib.request.urlopen", side_effect=http_error(400)):
            with self.assertRaises(RuntimeError):
                decide("k", {}, {})


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class ProcessTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        source = self.conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]
        soon = datetime.now(timezone.utc) + timedelta(days=2)
        rows = [("Permanently Shadowed", ["Birthed"], soon), ("Gabi Lunca", [], soon), ("Gestern", [], soon - timedelta(days=5))]
        for n, (title, artists, when) in enumerate(rows):
            mid = self.conn.execute(
                "INSERT INTO materials (source_id, url, title, starts_at, venue, artists, status)"
                " VALUES (%s, %s, %s, %s, 'MS Stubnitz', %s, 'done') RETURNING id",
                (source, f"https://x/{n}", title, when, artists),
            ).fetchone()[0]
            self.conn.execute(
                "INSERT INTO findings (material_id, summary, model, prompt_version, event_type)"
                " VALUES (%s, 'Harsh Noise', 'm', 'v', 'Konzert')",
                (mid,),
            )
        self.env = mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "test"})
        self.env.start()
        self.log = mock.patch("worker.jev.db.log")
        self.log.start()

    def tearDown(self):
        self.env.stop()
        self.log.stop()
        self.conn.close()

    def stored(self):
        return {
            title: (jev, artist)
            for title, jev, artist in self.conn.execute(
                "SELECT m.title, f.jev, f.taste_artist FROM findings f JOIN materials m ON m.id = f.material_id"
            )
        }

    def test_upcoming_events_get_answers_and_artist_flag(self):
        calls = []

        def ask(key, state, qs):
            calls.append(state["title"])
            return {"never": 0.05, "harsh_noise": 0.9 if "Shadowed" in state["title"] else 0.1}, 0.00001

        asked, cost = Jev(TASTE).process(self.conn, ask=ask)
        self.assertEqual(asked, 2)
        got = self.stored()
        self.assertEqual(got["Permanently Shadowed"], ({"never": 0.05, "harsh_noise": 0.9}, False))
        self.assertEqual(got["Gabi Lunca"][1], True)
        self.assertEqual(got["Gestern"], (None, None))  # past events are not asked
        # asked once: the next loop does not pay again
        self.assertEqual(Jev(TASTE).process(self.conn, ask=ask)[0], 0)
        self.assertEqual(len(calls), 2)

    def test_failure_leaves_the_event_and_is_retried_later(self):
        now = [1000.0]
        jev = Jev(TASTE)

        def broken(key, state, qs):
            raise RuntimeError("HTTP 500")

        self.assertEqual(jev.process(self.conn, ask=broken, clock=lambda: now[0])[0], 0)
        self.assertEqual(self.stored()["Permanently Shadowed"], (None, None))
        ok = lambda key, state, qs: ({"never": 0.1}, 0.0)  # noqa: E731
        self.assertEqual(jev.process(self.conn, ask=ok, clock=lambda: now[0] + 60)[0], 0)  # not yet
        self.assertEqual(jev.process(self.conn, ask=ok, clock=lambda: now[0] + jevmod.RETRY_SECONDS + 1)[0], 2)

    def test_t42_failed_events_do_not_block_the_next_ones(self):
        now = [1000.0]
        jev = Jev(TASTE)

        def broken_first(key, state, qs):
            if state["title"] == "Permanently Shadowed":
                raise RuntimeError("HTTP 500")
            return {"never": 0.1}, 0.0

        with mock.patch.object(jevmod, "BATCH", 1):
            self.assertEqual(jev.process(self.conn, ask=broken_first, clock=lambda: now[0])[0], 0)
            # a minute later the batch of 1 is not taken by the failed event: Gabi Lunca is asked
            self.assertEqual(jev.process(self.conn, ask=broken_first, clock=lambda: now[0] + 60)[0], 1)
        self.assertIsNotNone(self.stored()["Gabi Lunca"][0])

    def test_stop_pauses_all_questions(self):
        now = [1000.0]
        jev = Jev(TASTE)

        def no_credit(key, state, qs):
            raise Stop("HTTP 402")

        self.assertEqual(jev.process(self.conn, ask=no_credit, clock=lambda: now[0])[0], 0)
        ok = lambda key, state, qs: ({"never": 0.1}, 0.0)  # noqa: E731
        self.assertEqual(jev.process(self.conn, ask=ok, clock=lambda: now[0] + 60)[0], 0)
        self.assertEqual(jev.process(self.conn, ask=ok, clock=lambda: now[0] + jevmod.PAUSE_SECONDS + 1)[0], 2)

    def test_no_key_no_calls(self):
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": ""}):
            self.assertEqual(Jev(TASTE).process(self.conn, ask=lambda *a: self.fail("called")), (0, 0.0))


if __name__ == "__main__":
    unittest.main()
