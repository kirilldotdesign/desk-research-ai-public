"""SPEC 2 part 15 T78: the label of every event agrees with what push and the daily radar really do — no network."""

import json
import os
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from bot import overview as o
from bot.events import BERLIN

TH = {"never": 0.65, "harsh_noise": 0.5, "synth_industrial": 0.7}
INFO = "Live im Saal, die Band spielt ihr neues Album. " * 4  # >= 150 characters: evidence (T55)


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class OverviewDbTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        self.conn.execute("INSERT INTO subscribers (chat_id, name) VALUES (1, 'k')")
        self.source = self.conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]
        self.now = datetime.now(BERLIN)
        self.ids = {}
        self.log = mock.patch("bot.push.db.log")
        self.log.start()
        add = self.add
        add("pushed", {"never": 0.1, "harsh_noise": 0.9}, pushed=True)
        add("push next", {"never": 0.1, "harsh_noise": 0.9})
        add("title only yes", {"never": 0.1, "harsh_noise": 0.55}, text="")  # wants a push, no evidence
        add("stop", {"never": 0.8, "harsh_noise": 0.9})
        add("stop near", {"never": 0.45, "harsh_noise": 0.4})
        add("too far", {"never": 0.1, "harsh_noise": 0.1})
        add("radar", {"never": 0.1, "harsh_noise": 0.4})
        add("radar later", {"never": 0.1, "harsh_noise": 0.4}, days=10)
        add("shown", {"never": 0.1, "harsh_noise": 0.4})
        add("liked", {"never": 0.1, "harsh_noise": 0.4})
        add("disliked", {"never": 0.1, "harsh_noise": 0.4})
        add("not asked", None)
        add("waits", {"never": 0.1, "harsh_noise": 0.9}, enriched=False)  # a push once its page is read (T41)
        add("near, unread", {"never": 0.1, "harsh_noise": 0.45}, enriched=False)  # the radar does not wait
        self.conn.execute("INSERT INTO radar_cards (radar_id, position, finding_id) VALUES (1, 0, %s)", (self.ids["shown"],))
        self.conn.execute("INSERT INTO votes (finding_id, chat_id, channel, vote) VALUES (%s, 1, 'radar', 1)", (self.ids["liked"],))
        from bot.push import record_vote

        record_vote(self.conn, 1, f"vp-{self.ids['disliked']}")

    def tearDown(self):
        self.log.stop()
        self.conn.close()

    def add(self, title, jev, days=2, pushed=False, text=INFO, enriched=True):
        mid = self.conn.execute(
            "INSERT INTO materials (source_id, url, title, text, starts_at, venue, status)"
            " VALUES (%s, %s, %s, %s, %s, 'Knust', 'done') RETURNING id",
            (self.source, f"https://k/{title}", title, text, self.now + timedelta(days=days)),
        ).fetchone()[0]
        self.ids[title] = self.conn.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version, jev, taste_pushed_at, enriched_at)"
            " VALUES (%s, '', 'm', 'v', %s::jsonb, CASE WHEN %s THEN now() END, CASE WHEN %s THEN now() END)"
            " RETURNING id",
            (mid, None if jev is None else json.dumps(jev), pushed, enriched),
        ).fetchone()[0]

    def labels(self):
        out, counts, _ctx = o.funnel(self.conn, self.now, thresholds=TH)
        return {row[6]: label for row, label in out}, counts

    def test_every_event_gets_the_label_of_its_step(self):
        labels, counts = self.labels()
        self.assertEqual(labels, {
            "pushed": o.PUSHED, "push next": o.PUSH_NEXT, "title only yes": o.NO_EVIDENCE, "stop": o.STOP,
            "stop near": o.STOP_NEAR, "too far": o.TOO_FAR, "radar": o.RADAR_NEXT, "radar later": o.OUT_OF_RADAR,
            "shown": o.RADAR_SHOWN, "liked": o.OWN_YES, "disliked": o.OWN_NO, "not asked": o.NOT_ASKED,
            "waits": o.WAITS, "near, unread": o.RADAR_NEXT,
        })
        self.assertEqual(sum(counts.values()), 14)
        self.assertEqual(list(counts), o.LABELS)

    def test_labels_agree_with_push_candidates_and_the_daily_radar(self):
        from bot import push, radar

        labels, _counts = self.labels()
        by_id = {self.ids[t]: label for t, label in labels.items()}
        pushes = {row[0] for row in push.candidates(self.conn, TH)}
        self.assertEqual(pushes, {fid for fid, label in by_id.items() if label == o.PUSH_NEXT})
        daily = {row[0] for row in radar.pick(self.conn, TH, self.now, size=100, fresh=True)}
        self.assertEqual(daily, {fid for fid, label in by_id.items() if label == o.RADAR_NEXT})


if __name__ == "__main__":
    unittest.main()
