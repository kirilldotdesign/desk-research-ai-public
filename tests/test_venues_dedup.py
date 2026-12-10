"""SPEC 3 T9: one venue name across sources; aggregator vs venue site duplicates on real pages."""

import os
import unittest
from pathlib import Path

from collector.dedup import canonical_venue, same_venue
from collector.main import upcoming
from collector.venues import parse_ohschonhell, parse_pudel
from tests.helpers import SAVED_ON, page


class AliasTest(unittest.TestCase):
    def test_spellings(self):
        self.assertEqual(canonical_venue("Gruenspan"), "Grünspan")
        self.assertEqual(canonical_venue("Uebel und Gefährlich"), "Uebel & Gefährlich")
        self.assertEqual(canonical_venue("Uebel & Gefährlich [ ]"), "Uebel & Gefährlich")
        self.assertEqual(canonical_venue("Jazz Café (Mojo Club)"), "Mojo Club")
        self.assertEqual(canonical_venue("Hafenklang Goldener Salon"), "Hafenklang")
        self.assertEqual(canonical_venue("Knust"), "Knust")

    def test_same_long_beginning(self):
        from collector.dedup import same_title

        self.assertTrue(same_title(
            "Radwan Ghazi Moumneh (Jerusalem In My Heart) (ca/lb) & Frédéric D. Oberland (Oiseaux-Tempête) (fr)",
            "Radwan Ghazi Moumneh & Frédéric D. Oberland (lb/fr), support: Jessica Moss (ca)",
        ))
        self.assertFalse(same_title("Afrotronic", "Afro House Night"))
        self.assertTrue(same_title("Holy Mother - The Holy Storm Tour 2026 plus Support", "Holy Mother + Wicked Maraya – The Holy Storm Tour"))
        self.assertTrue(same_title("Billy Zach + Support: Snakevision", "Billy Zach („A little Hope“ Release Konzert) + Snakevision"))
        self.assertFalse(same_title("Top Ten", "Top Gun Night"))

    def test_t20_long_first_word_is_enough(self):
        from collector.dedup import same_title

        # live 05.11: Kampnagel site vs Concert News, shown twice
        self.assertTrue(same_title("ÜBERJAZZ Kampnagel", "Überjazz Festival"))
        # short first words still need more than that
        self.assertFalse(same_title("The Notwist", "The Hirsch Effekt"))
        self.assertFalse(same_title("Kiss Kiss", "Kiss the Sky"))
        # known trade-off: a generic long first word merges two shows of one venue on one day,
        # if they come from two different sources (live 29.11: 0 such pairs in the feed)
        self.assertTrue(same_title("Night Moves", "Night Beats"))

    def test_t20_betty_one_name(self):
        self.assertEqual(canonical_venue("BETTY"), "Betty")
        self.assertEqual(canonical_venue("Betty"), "Betty")

    def test_fabrik_is_not_gaengeviertel(self):
        self.assertFalse(same_venue("Fabrik", "Fabrik Im Gängeviertel"))
        self.assertTrue(same_venue("Fabrik Im Gängeviertel", "Gängeviertel"))


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class PudelTwoSourcesTest(unittest.TestCase):
    """The same 20 Pudel nights come from ohschonhell (22:00 everywhere) and pudel.com (exact times)."""

    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())

    def tearDown(self):
        self.conn.close()

    def source(self, kind):
        return self.conn.execute("SELECT id FROM sources WHERE kind = %s", (kind,)).fetchone()[0]

    def test_venue_site_time_wins(self):
        from collector.main import save

        osh = [e for e in upcoming(parse_ohschonhell(page("ohschonhell.json")), now=SAVED_ON) if e["venue"] == "Golden Pudel Club"]
        pudel = upcoming(parse_pudel(page("pudel.html")), now=SAVED_ON)
        for e in osh:
            save(self.conn, self.source("ohschonhell"), None, e, True)
        for e in pudel:
            save(self.conn, self.source("pudel"), None, e, False)
        for e in osh:  # next morning the aggregator comes again
            save(self.conn, self.source("ohschonhell"), None, e, True)
        rows = self.conn.execute(
            "SELECT m.title, to_char(m.starts_at AT TIME ZONE 'Europe/Berlin', 'DD.MM HH24:MI'), s.kind"
            " FROM materials m JOIN sources s ON s.id = m.source_id WHERE m.venue = 'Golden Pudel Club'"
        ).fetchall()
        self.assertEqual(len(rows), len(pudel))
        self.assertTrue(all(kind == "pudel" for _, _, kind in rows))
        tripno = [when for title, when, _ in rows if title.startswith("Ab 19 Uhr: TRIPNO")]
        self.assertEqual(tripno, ["08.11 19:00"])


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class TwoAggregatorsTest(unittest.TestCase):
    """Bug found in the live run 04.11: an event from two aggregators kept one copy next to the venue row."""

    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())

    def tearDown(self):
        self.conn.close()

    def test_venue_replaces_all_aggregator_copies(self):
        from collector.main import save
        from collector.venues import at

        kind = lambda k: self.conn.execute("SELECT id FROM sources WHERE kind = %s", (k,)).fetchone()[0]
        base = {"title": "Fahnenflucht - 25 Jahre Beissreflex", "text": "", "venue": "Hafenklang", "starts_at": at("2026-11-06")}
        self.conn.execute("UPDATE sources SET active = TRUE")
        save(self.conn, kind("ohschonhell"), None, dict(base, url="https://osh/1"), True)
        # second aggregator, inserted directly as if the first match had been missed earlier
        self.conn.execute(
            "INSERT INTO materials (source_id, url, title, starts_at, venue) VALUES (%s, 'https://cn/1', %s, %s, 'Hafenklang')",
            (kind("concertnews_json"), base["title"], base["starts_at"]),
        )
        save(self.conn, kind("hafenklang"), None, dict(base, url="https://www.hafenklang.com/programm?cpnr=1", starts_at=at("2026-11-06", "20:00")), False)
        urls = [r[0] for r in self.conn.execute("SELECT url FROM materials")]
        self.assertEqual(urls, ["https://www.hafenklang.com/programm?cpnr=1"])


    def test_t58_the_venue_row_gets_the_aggregator_links(self):
        """SPEC 2 part 9 T58, live 09.12: Pudel has "Girls Are The Real Players" without links, oh schon hell has
        the SoundCloud players; oh schon hell is the duplicate and is dropped — its links go to the Pudel row."""
        from collector.main import save
        from collector.venues import at

        kind = lambda k: self.conn.execute("SELECT id FROM sources WHERE kind = %s", (k,)).fetchone()[0]
        base = {"title": "Girls Are The Real Players w/ 0megavybe, beccs", "text": "", "venue": "Golden Pudel Club",
                "starts_at": at("2026-12-10", "23:00")}
        save(self.conn, kind("pudel"), None, dict(base, url="https://pudel.com/1"), False)
        links = ["https://soundcloud.com/o_0megavybe", "https://soundcloud.com/beccslrj"]
        self.assertFalse(save(self.conn, kind("ohschonhell"), None, dict(base, url="https://osh/1", links=links), True))
        rows = self.conn.execute("SELECT url, title, links FROM materials").fetchall()
        self.assertEqual(rows, [("https://pudel.com/1", base["title"], links)])
        # links already there are not overwritten
        save(self.conn, kind("ohschonhell"), None, dict(base, url="https://osh/1", links=["https://soundcloud.com/x"]), True)
        self.assertEqual(self.conn.execute("SELECT links FROM materials").fetchone()[0], links)

    def test_t61b_the_venue_row_gets_the_aggregator_acts(self):
        from collector.main import save
        from collector.venues import at

        kind = lambda k: self.conn.execute("SELECT id FROM sources WHERE kind = %s", (k,)).fetchone()[0]
        base = {"title": "OTAKU and Friends", "text": "", "venue": "Golden Pudel Club", "starts_at": at("2026-12-11", "23:00")}
        save(self.conn, kind("pudel"), None, dict(base, url="https://pudel.com/3"), False)
        save(self.conn, kind("ohschonhell"), None, dict(base, url="https://osh/3", artists=["riak", "Wosto"]), True)
        self.assertEqual(self.conn.execute("SELECT artists FROM materials").fetchone()[0], ["riak", "Wosto"])
        save(self.conn, kind("ohschonhell"), None, dict(base, url="https://osh/3", artists=["other"]), True)
        self.assertEqual(self.conn.execute("SELECT artists FROM materials").fetchone()[0], ["riak", "Wosto"])  # kept

    def test_t61b_a_pudel_row_saved_without_acts_gets_them_on_the_next_run(self):
        from collector.main import save
        from collector.venues import at

        pudel = self.conn.execute("SELECT id FROM sources WHERE kind = 'pudel'").fetchone()[0]
        event = {"title": "OTAKU and Friends w/ riak, Wosto", "text": "", "venue": "Golden Pudel Club",
                 "starts_at": at("2026-12-11", "23:00"), "url": "https://pudel.com/4"}
        save(self.conn, pudel, None, dict(event, artists=[]), False)  # as before T61b
        self.assertEqual(self.conn.execute("SELECT artists FROM materials").fetchone()[0], [])
        save(self.conn, pudel, None, dict(event, artists=["riak", "Wosto"]), False)
        self.assertEqual(self.conn.execute("SELECT artists FROM materials").fetchone()[0], ["riak", "Wosto"])

    def test_t59b_links_after_the_second_step_read_it_again(self):
        """Kirill 10.12: «lies noch mal Pudel» — OTAKU was read (Pudel is a deep venue) before the links came."""
        from collector.main import save
        from collector.venues import at

        kind = lambda k: self.conn.execute("SELECT id FROM sources WHERE kind = %s", (k,)).fetchone()[0]
        base = {"title": "OTAKU and Friends w/ riak, Wosto", "text": "", "venue": "Golden Pudel Club",
                "starts_at": at("2026-12-11", "23:00")}
        save(self.conn, kind("pudel"), None, dict(base, url="https://pudel.com/2"), False)
        mid = self.conn.execute("SELECT id FROM materials").fetchone()[0]
        self.conn.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version, enriched_at) VALUES (%s, '', 'm', 'v', now())",
            (mid,),
        )
        save(self.conn, kind("ohschonhell"), None, dict(base, url="https://osh/2", links=["https://soundcloud.com/wosto"]), True)
        self.assertIsNone(self.conn.execute("SELECT enriched_at FROM findings").fetchone()[0])
        # read again once: links already there -> nothing changes
        self.conn.execute("UPDATE findings SET enriched_at = now()")
        save(self.conn, kind("ohschonhell"), None, dict(base, url="https://osh/2", links=["https://soundcloud.com/wosto"]), True)
        self.assertIsNotNone(self.conn.execute("SELECT enriched_at FROM findings").fetchone()[0])

    def test_t38_votes_and_push_survive_the_venue_row(self):
        """SPEC 2 part 5 T38: Kirill voted on the oh schon hell row, it was pushed; then Hafenklang's own row came."""
        from collector.main import save
        from collector.venues import at

        kind = lambda k: self.conn.execute("SELECT id FROM sources WHERE kind = %s", (k,)).fetchone()[0]
        base = {"title": "Fahnenflucht - 25 Jahre Beissreflex", "text": "", "venue": "Hafenklang", "starts_at": at("2026-11-06")}
        save(self.conn, kind("ohschonhell"), None, dict(base, url="https://osh/1"), True)
        self.conn.execute(
            "INSERT INTO materials (source_id, url, title, starts_at, venue) VALUES (%s, 'https://cn/1', %s, %s, 'Hafenklang')",
            (kind("concertnews_json"), base["title"], base["starts_at"]),
        )
        osh, cn = [r[0] for r in self.conn.execute("SELECT id FROM materials ORDER BY id")]
        f1 = self.conn.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version, jev, taste_pushed_at, sent_at)"
            " VALUES (%s, 'Punk', 'm', 'v', '{\"never_metal\": 0.1}', now(), now()) RETURNING id", (osh,)
        ).fetchone()[0]
        f2 = self.conn.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version) VALUES (%s, 'Punk', 'm', 'v') RETURNING id", (cn,)
        ).fetchone()[0]
        self.conn.execute("INSERT INTO votes (finding_id, chat_id, channel, vote) VALUES (%s, 1, 'push', 1)", (f1,))
        self.conn.execute("INSERT INTO votes (finding_id, chat_id, channel, vote) VALUES (%s, 1, 'radar', -1)", (f2,))
        venue_url = "https://www.hafenklang.com/programm?cpnr=1"
        save(self.conn, kind("hafenklang"), None, dict(base, url=venue_url, text="Deutschpunk-Jubiläum"), False)

        rows = self.conn.execute(
            "SELECT f.id, m.url, m.status, f.jev, f.taste_pushed_at IS NOT NULL, f.sent_at IS NOT NULL"
            " FROM findings f JOIN materials m ON m.id = f.material_id"
        ).fetchall()
        self.assertEqual(rows, [(f1, venue_url, "done", None, True, True)])  # jev asked again with the venue's text
        votes = self.conn.execute("SELECT finding_id, channel, vote FROM votes ORDER BY channel").fetchall()
        self.assertEqual(votes, [(f1, "push", 1), (f1, "radar", -1)])
        self.assertEqual([r[0] for r in self.conn.execute("SELECT url FROM materials")], [venue_url])


if __name__ == "__main__":
    unittest.main()
