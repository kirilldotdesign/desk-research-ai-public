"""SPEC 2 part 14 T74: export -> import into an empty base keeps every row; counters move on — no network."""

import io
import json
import os
import tarfile
import unittest
from pathlib import Path
from unittest import mock

from tools import move_db

SCHEMA = Path(__file__).resolve().parents[1] / "db" / "schema.sql"


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class MoveDbTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.fresh()
        c = self.conn
        c.execute("INSERT INTO subscribers (chat_id, name) VALUES (1, 'k')")
        source = c.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]
        mid = c.execute(
            "INSERT INTO materials (source_id, url, title, text, starts_at, venue, status, links, artists)"
            " VALUES (%s, 'https://h/1', 'Punkerstammtisch', 'Text, mit \"Komma\"\nund Zeile', now(), 'Hafenklang',"
            " 'done', ARRAY['https://soundcloud.com/x'], ARRAY['A', 'B']) RETURNING id",
            (source,),
        ).fetchone()[0]
        self.fid = c.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version, jev) VALUES (%s, 's', 'm', 'v',"
            " '{\"harsh_noise\": 0.4}') RETURNING id",
            (mid,),
        ).fetchone()[0]
        c.execute("INSERT INTO votes (finding_id, chat_id, channel, vote, reason) VALUES (%s, 1, 'radar', -1, 'musik')", (self.fid,))
        c.execute("INSERT INTO series_out (finding_id, chat_id) VALUES (%s, 1)", (self.fid,))
        radar = c.execute("SELECT nextval('radar_ids')").fetchone()[0]
        c.execute("INSERT INTO radar_cards (radar_id, position, finding_id, jev) VALUES (%s, 0, %s, '{}')", (radar, self.fid))
        c.execute("INSERT INTO vote_texts (finding_id, chat_id, channel, text) VALUES (%s, 1, 'radar', 'Punk als Musikrichtung')", (self.fid,))

    def tearDown(self):
        self.conn.close()

    def fresh(self):
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute(SCHEMA.read_text())

    def test_export_then_import_into_an_empty_base_keeps_every_row(self):
        before = {t: move_db.count(self.conn, t) for t in move_db.tables(self.conn)}
        archive, counts = move_db.export(self.conn)
        self.assertEqual(counts, before)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")  # the new server: nothing there

        now, expected = move_db.restore(self.conn, archive)
        self.assertEqual(now, before)
        self.assertEqual(expected, before)
        row = self.conn.execute(
            "SELECT m.text, m.links, m.artists, f.jev, v.reason FROM findings f JOIN materials m ON m.id = f.material_id"
            " JOIN votes v ON v.finding_id = f.id"
        ).fetchone()
        self.assertEqual(row, ('Text, mit "Komma"\nund Zeile', ["https://soundcloud.com/x"], ["A", "B"],
                               {"harsh_noise": 0.4}, "musik"))

        # counters moved on: new rows do not collide with the moved ones
        mid = self.conn.execute(
            "INSERT INTO materials (source_id, url, title, status) SELECT source_id, 'https://h/2', 'Neu', 'new'"
            " FROM materials LIMIT 1 RETURNING id"
        ).fetchone()[0]
        new = self.conn.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version) VALUES (%s, 's', 'm', 'v') RETURNING id", (mid,)
        ).fetchone()[0]
        self.assertGreater(new, self.fid)
        self.assertGreater(self.conn.execute("SELECT nextval('radar_ids')").fetchone()[0],
                           self.conn.execute("SELECT max(radar_id) FROM radar_cards").fetchone()[0])

    def test_archive_has_a_csv_per_table_and_the_counts(self):
        archive, counts = move_db.export(self.conn)
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            names = set(tar.getnames())
            self.assertEqual(json.loads(tar.extractfile("counts.json").read()), counts)
        self.assertEqual(names, {f"{t}.csv" for t in counts} | {"counts.json"})
        self.assertLess(move_db.tables(self.conn).index("materials"), move_db.tables(self.conn).index("findings"))

    def test_send_posts_the_document_to_every_chat(self):
        calls = []

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(request, timeout):
            calls.append(request)
            return Response(b'{"ok": true, "result": {}}')

        with mock.patch("tools.move_db.urllib.request.urlopen", urlopen):
            move_db.send(b"ARCHIVE", "x.tar.gz", [1, 2], "TOKEN", base="http://t")
        self.assertEqual([r.full_url for r in calls], ["http://t/botTOKEN/sendDocument"] * 2)
        self.assertIn(b'filename="x.tar.gz"', calls[0].data)
        self.assertIn(b"ARCHIVE", calls[0].data)


if __name__ == "__main__":
    unittest.main()
