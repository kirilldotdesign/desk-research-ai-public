"""SPEC 2 part 4: the second step — who is read whole (T34) — no network."""

import json
import os
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from unittest import mock

from collector.venues import music_links, parse_ohschonhell
from tests.helpers import page
from worker.enrich import bandcamp, is_deep, page_text, read_page, read_whole, soundcloud, suspect
from worker.jev import event_state
from worker.taste import load

TASTE = {
    "thresholds": {"never_electronic": 0.65, "never_pop": 0.65, "harsh_noise": 0.5, "synth_industrial": 0.7},
    "deep_venues": ["MS Stubnitz", "Knust", "Golden Pudel Club"],
}
LONG = "x" * 400
CALM = {"never_electronic": 0.1, "never_pop": 0.1}


class SuspectTest(unittest.TestCase):
    def test_clear_stop_style_is_left_alone_even_at_a_deep_venue(self):
        jev = dict(CALM, never_electronic=0.7, harsh_noise=0.45)
        self.assertFalse(suspect(jev, "", "Knust", TASTE))

    def test_close_to_a_threshold(self):
        self.assertTrue(suspect(dict(CALM, harsh_noise=0.3), LONG, "Molotow", TASTE))  # 0.6
        self.assertFalse(suspect(dict(CALM, harsh_noise=0.2), LONG, "Molotow", TASTE))  # 0.4

    def test_short_text(self):
        self.assertTrue(suspect(dict(CALM, harsh_noise=0.0), "Live-Konzert", "Molotow", TASTE))
        self.assertTrue(suspect(dict(CALM, harsh_noise=0.0), None, "Molotow", TASTE))

    def test_deep_venue_without_closeness(self):
        self.assertTrue(suspect(dict(CALM, harsh_noise=0.05), LONG, "Knust", TASTE))
        self.assertTrue(is_deep("MS STUBNITZ", TASTE["deep_venues"]))
        self.assertTrue(is_deep("Golden Pudel Club", TASTE["deep_venues"]))
        self.assertFalse(is_deep("Uebel & Gefährlich", TASTE["deep_venues"]))
        self.assertFalse(is_deep("", TASTE["deep_venues"]))

    def test_t59_a_link_is_always_read_unless_a_clear_stop(self):
        """SPEC 2 part 9 T59, live 09.12: Vibe Tribe Vol. 2 — Jev 0.06, text 563, five SoundCloud links."""
        jev = dict(CALM, harsh_noise=0.03)  # near 0.06
        links = ["https://soundcloud.com/astra_luna"]
        self.assertFalse(suspect(jev, LONG, "Beat Boutique", TASTE))
        self.assertTrue(suspect(jev, LONG, "Beat Boutique", TASTE, links=links))
        self.assertFalse(suspect(dict(jev, never_electronic=0.98), LONG, "Beat Boutique", TASTE, links=links))  # Basswerk

    def test_not_asked_yet(self):
        self.assertFalse(suspect(None, "", "Knust", TASTE))
        self.assertFalse(suspect({}, "", "Knust", TASTE))

    def test_taste_yaml_has_the_eight_deep_venues(self):
        venues = load()["deep_venues"]
        for name in ("MS Stubnitz", "Knust", "Hafenklang", "Markthalle", "SENDER", "Lilli Escher", "Frau Hedi", "Gängeviertel"):
            self.assertIn(name, venues)
        self.assertTrue(is_deep("Golden Pudel Club", venues))
        self.assertTrue(is_deep("GÄNGEVIERTEL", venues))


class PageTextTest(unittest.TestCase):
    """T35: the event's own page, saved 04.12.2026; the list line had 17–65 characters."""

    def test_the_description_from_four_venue_pages(self):
        cases = {
            "event_stubnitz.html": "progressive rock | psychedelic rock",
            "event_knust.html": "Ihre Musik ist ebenso Folk- wie Indierock",
            "event_hafenklang.html": "old-school death metal outfit Teratoma",
            "event_markthalle.html": "Sharaktah ist zurück!",
        }
        for name, phrase in cases.items():
            text = page_text(page(name))
            self.assertIn(phrase, text, name)
            self.assertGreater(len(text), 1000, name)
            self.assertLessEqual(len(text), 1500, name)
            self.assertNotIn("function(", text, name)

    def test_scripts_menus_and_cookie_banners_are_left_out(self):
        html = (
            "<html><body class='cookie-consent-pending'><nav><a>Programm und Tickets und Gutscheine und mehr</a></nav>"
            "<div class='cookie-banner'><p>Wir verwenden Cookies, um dir das beste Erlebnis zu bieten</p></div>"
            "<script>var x = 'a very long script line that is not text at all';</script>"
            "<p>kurz</p><p>Harsh noise wall from Osaka, three hours without a break.</p></span></b>"
            "<p>Harsh noise wall from Osaka, three hours without a break.</p>"
            "<p>Bring earplugs: the wall is loud, the room is small, the bar is open until the very last noise stops.</p>"
            "</body></html>"
        )
        self.assertEqual(
            page_text(html),
            "Harsh noise wall from Osaka, three hours without a break.\n"
            "Bring earplugs: the wall is loud, the room is small, the bar is open until the very last noise stops.",
        )
        self.assertEqual(page_text(""), "")

    def test_a_title_line_alone_is_nothing_new(self):
        """T35b: an oh schon hell page is a title line for search engines; Jev already has the title."""
        self.assertEqual(page_text(page("event_ohschonhell.html"), day=date(2026, 12, 4)), "")

    def test_an_anchor_into_the_list_page_reads_only_that_event(self):
        """T35b: Cascadas links #article-2998 on its whole programme, and does not close the element."""
        text = page_text(page("event_cascadas_list.html"), anchor="article-2998", day=date(2026, 12, 4))
        self.assertIn("Mit den Knallern der New Wave, NDW und Italo Disco", text)
        self.assertNotIn("Les Beats", text)
        self.assertNotIn("JUNGBRUNNEN", text)
        self.assertEqual(page_text("<div id='event_1'><p>" + "x " * 100 + "</p></div>", anchor="event_9"), "")

    def test_other_events_on_the_page_are_left_out(self):
        """T35b: Uebel lists more events in capitals, other pages under their dates."""
        self.assertEqual(page_text(page("event_uebel.html"), day=date(2026, 12, 4)), "")
        html = "<p>" + "Heute: Krautrock mit langen Jams und Orgel, die ganze Nacht im kleinen Saal. " * 2 + "</p>"
        html += "<p>Stellwerk Hamburg – 12.12.2026 – Basswerk Beatgruft mit vielen DJs</p>"
        html += "<p>Frau Holle – 12. Dezember – ZN SOUNDS Birthday Bash with friends</p>"
        html += "<p>Am 04.12. ab 21 Uhr, Einlass 20:30, Eintritt frei, Spende erwünscht</p>"
        text = page_text(html, day=date(2026, 12, 4))
        self.assertIn("Krautrock", text)
        self.assertIn("Am 04.12. ab 21 Uhr", text)
        self.assertNotIn("Basswerk", text)
        self.assertNotIn("ZN SOUNDS", text)

    def test_t43_a_long_description_with_a_release_date_stays(self):
        album = ("Das neue Album erschien am 17. November: Oud und Darbuka, arabische Lieder, dazu Field Recordings "
                 "aus Kairo und Istanbul. Live spielen sie die Stücke als Duo, ohne Elektronik, ganz nah am Publikum im kleinen Saal.")
        self.assertGreaterEqual(len(album), 200)
        self.assertEqual(page_text(f"<p>{album}</p>", day=date(2026, 12, 4)), album)

    def test_t43_no_links_of_the_next_event_after_the_anchor(self):
        html = (
            "<div id='event_1'><p>" + "Live: arabische und türkische Lieder mit Oud und Darbuka im Wohnzimmer. " * 3
            + "</p></div><div id='event_2'><p>Techno all night long with resident DJs and guests</p>"
            "<a href='https://soundcloud.com/technodj'>SoundCloud</a></div>"
        )
        text, links = read_page(html, anchor="event_1")
        self.assertIn("Oud und Darbuka", text)
        self.assertEqual(links, [])

    def test_jev_gets_the_page_after_the_list_line(self):
        state = event_state("Knust", "Nichtseattle", None, "Konzert", "Live", "Liedermacherin", "Folk- wie Indierock")
        self.assertEqual(state["description"], "Liedermacherin\n\nFolk- wie Indierock")
        self.assertEqual(event_state("K", "T", None, "", "", "x" * 2000)["description"], "x" * 1500)
        self.assertNotIn("description", event_state("K", "T", None, "", "", None, ""))


TERATOMA = "https://teratomadeathmetal.bandcamp.com"
PAGES = {  # saved 04.12.2026
    "https://soundcloud.com/rvds": "soundcloud_rvds.html",
    TERATOMA: "bandcamp_teratoma.html",
    TERATOMA + "/album/live-voracity": "bandcamp_teratoma_album.html",
    "https://www.hafenklang.com/programm?cpnr=70063": "event_hafenklang.html",
}


def get(url):
    if url not in PAGES:
        raise OSError(f"HTTP 404 {url}")
    return page(PAGES[url])


@mock.patch("worker.enrich.time.sleep")
@mock.patch("worker.enrich.db.log")
class ActsTest(unittest.TestCase):
    """T36: the acts' SoundCloud / Bandcamp — the genres the venue does not name."""

    def test_links_from_players_hrefs_and_plain_text(self, _log, _sleep):
        lineup = (
            'instagram.com/x<br /><iframe src="https://w.soundcloud.com/player/?url=https%3A//soundcloud.com/rvds'
            '&amp;color=ff5500"></iframe> https://api.soundcloud.com/tracks/123 www.blumes.bandcamp.com/album/a '
            'https://f4.bcbits.com/img/1.jpg https://bandcamp.com/discover/berlin soundcloud.com/RVDS'
        )
        self.assertEqual(music_links(lineup), ["https://soundcloud.com/rvds", "https://blumes.bandcamp.com"])
        self.assertEqual(music_links(None), [])

    def test_oh_schon_hell_keeps_the_links_of_its_lineup(self, _log, _sleep):
        events = parse_ohschonhell(page("ohschonhell.json"))
        moony = [e for e in events if e["title"].startswith("Moony Delights")][0]
        self.assertEqual(moony["links"], ["https://soundcloud.com/rvds"])
        self.assertGreaterEqual(sum(bool(e["links"]) for e in events), 20)

    def test_event_pages_link_the_acts_not_the_venue(self, _log, _sleep):
        self.assertEqual(
            read_page(page("event_hafenklang.html"))[1],
            [TERATOMA, "https://cutthroat666.bandcamp.com", "https://cancervoid.bandcamp.com"],
        )
        self.assertEqual(read_page(page("event_knust.html"))[1][0], "https://nichtseattle.bandcamp.com")
        self.assertEqual(read_page(page("event_markthalle.html"))[1], [])

    def test_t66_hafenklang_vorschau_is_not_the_event(self, _log, _sleep):
        """Punkerstammtisch (14.12) has no description of its own; the "Vorschau" under it lists other evenings."""
        self.assertEqual(read_page(page("event_hafenklang_stammtisch.html")), ("", []))
        text = read_page(page("event_hafenklang.html"))[0]
        self.assertIn("Teratoma", text)
        self.assertNotIn("Vorschau", text)
        for other in ("CPT. TRANCE", "Sylvestro", "Drumbule"):  # its own Vorschau
            self.assertNotIn(other, text)

    def test_soundcloud_profile(self, _log, _sleep):
        line = soundcloud(page("soundcloud_rvds.html"))
        self.assertTrue(line.startswith("SoundCloud RVDS*: Electro/Ambient ×8, Techno, Ambient · "), line)
        self.assertIn("resident DJ at the Golden Pudel Club", line)
        self.assertIsNone(soundcloud("<html>Not found</html>"))
        amp = soundcloud('<meta itemprop="genre" content="Breaks &amp; Bass"><meta itemprop="genre" content="Breaks &amp; Bass">')
        self.assertEqual(amp, "SoundCloud ?: Breaks & Bass ×2")

    def test_bandcamp_bio_and_the_first_albums_tags(self, _log, sleep):
        line = bandcamp(page("bandcamp_teratoma.html"), TERATOMA, get)
        self.assertEqual(line, "Bandcamp Teratoma: berlin, death metal, metal, gothenburg, live album, underground, Berlin"
                               " · Immigrant Death Metal Squad")
        self.assertEqual(sleep.call_count, 1)
        self.assertIsNone(bandcamp("<html></html>", TERATOMA, get))

    def test_the_acts_first_then_the_page_at_most_three_dead_ones_skipped(self, log, sleep):
        extra = read_whole("https://www.hafenklang.com/programm?cpnr=70063", get, ["https://soundcloud.com/rvds"])
        lines = extra.split("\n")
        self.assertTrue(lines[0].startswith("SoundCloud RVDS*"))
        self.assertTrue(lines[1].startswith("Bandcamp Teratoma: berlin, death metal"))
        self.assertTrue(lines[2].startswith("Teratoma + Cutthroat"))  # cutthroat666: 404, skipped, no third act
        self.assertIn("не пришёл", log.call_args_list[0].args[1])
        self.assertEqual(read_whole("https://gone", get), "")


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not set")
class EnrichDbTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True)
        self.conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        self.conn.execute((Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text())
        self.source = self.conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]
        self.now = datetime.now(timezone.utc)
        self.ids = {}

    def tearDown(self):
        self.conn.close()

    def add(self, title, jev, venue="Molotow", text=LONG, days=2, pushed=False, enriched=False):
        mid = self.conn.execute(
            "INSERT INTO materials (source_id, url, title, starts_at, venue, status, text)"
            " VALUES (%s, %s, %s, %s, %s, 'done', %s) RETURNING id",
            (self.source, f"https://e/{title}", title, self.now + timedelta(days=days), venue, text),
        ).fetchone()[0]
        self.ids[title] = self.conn.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version, jev, taste_pushed_at, enriched_at)"
            " VALUES (%s, '', 'm', 'v', %s::jsonb, CASE WHEN %s THEN now() END, CASE WHEN %s THEN now() END)"
            " RETURNING id",
            (mid, None if jev is None else json.dumps(jev), pushed, enriched),
        ).fetchone()[0]

    def titles(self, **kw):
        from worker.enrich import suspects

        return [row[1].rsplit("/", 1)[1] for row in suspects(self.conn, TASTE, self.now, **kw)]

    def test_who_is_read_whole(self):
        self.add("close", dict(CALM, harsh_noise=0.3))
        self.add("short", dict(CALM, harsh_noise=0.0), text="Live")
        self.add("knust", dict(CALM, harsh_noise=0.0), venue="Knust")
        self.add("techno", dict(CALM, never_electronic=0.7, harsh_noise=0.3))
        self.add("far", dict(CALM, harsh_noise=0.1))
        self.add("done before", dict(CALM, harsh_noise=0.3), enriched=True)
        self.add("pushed", dict(CALM, harsh_noise=0.6), pushed=True)
        self.add("not asked", None)
        self.add("in 20 days", dict(CALM, harsh_noise=0.3), days=20)
        self.add("past", dict(CALM, harsh_noise=0.3), days=-1)
        self.assertEqual(sorted(self.titles()), ["close", "knust", "short"])
        self.assertEqual(len(self.titles(limit=2)), 2)

    @mock.patch("worker.enrich.time.sleep")
    def test_links_saved_by_the_collector_reach_the_second_step(self, _sleep):
        from collector.main import save
        from worker.enrich import enrich

        event = {"url": "https://ohschonhell.de/e/1", "title": "Moony Delights w/ RVDS", "text": "Live",
                 "starts_at": self.now + timedelta(days=1), "venue": "Golden Pudel Club"}
        save(self.conn, self.source, None, dict(event))  # collected before T36: no links
        save(self.conn, self.source, None, dict(event, links=["https://soundcloud.com/rvds"]))
        self.assertEqual(self.conn.execute("SELECT links FROM materials").fetchone()[0], ["https://soundcloud.com/rvds"])
        mid = self.conn.execute("SELECT id FROM materials").fetchone()[0]
        self.conn.execute(
            "INSERT INTO findings (material_id, summary, model, prompt_version, jev) VALUES (%s, '', 'm', 'v', %s)",
            (mid, json.dumps(dict(CALM, harsh_noise=0.0))),
        )
        with mock.patch("worker.enrich.db.log"):
            enrich(self.conn, get, TASTE, self.now)
        extra = self.conn.execute("SELECT extra FROM findings").fetchone()[0]
        self.assertTrue(extra.startswith("SoundCloud RVDS*: Electro/Ambient ×8"), extra)

    def test_the_page_is_stored_once_and_a_dead_page_loses_nothing(self):
        from worker.enrich import enrich

        self.add("knust", dict(CALM, harsh_noise=0.0), venue="Knust")
        self.add("dead", dict(CALM, harsh_noise=0.0), text="Live")

        def get(url):
            if url.endswith("dead"):
                raise OSError("HTTP 404")
            if "bandcamp" in url:
                raise OSError("HTTP 403")
            return page("event_knust.html")

        with mock.patch("worker.enrich.db.log") as log, mock.patch("worker.enrich.time.sleep"):
            self.assertEqual(enrich(self.conn, get, TASTE, self.now), 2)
            self.assertEqual(enrich(self.conn, get, TASTE, self.now), 0)  # once per event
        self.assertTrue(any("страница https://e/dead не пришла" in c.args[1] for c in log.call_args_list))
        rows = {fid: (extra, jev) for fid, extra, jev in self.conn.execute(
            "SELECT id, extra, jev FROM findings WHERE enriched_at IS NOT NULL")}
        self.assertIn("Folk- wie Indierock", rows[self.ids["knust"]][0])
        self.assertIsNone(rows[self.ids["knust"]][1])  # T37: Jev asks again
        self.assertEqual(rows[self.ids["dead"]], (None, dict(CALM, harsh_noise=0.0)))  # nothing new: answer kept

    def test_jev_asks_again_with_the_page_in_the_description(self):
        from worker.enrich import enrich
        from worker.jev import Jev

        self.add("knust", dict(CALM, harsh_noise=0.0), venue="Knust")
        with mock.patch("worker.enrich.db.log"), mock.patch("worker.enrich.time.sleep"):
            enrich(self.conn, lambda url: page("event_knust.html") if "e/knust" in url else "", TASTE, self.now)
        seen = []

        def ask(key, state, qs):
            seen.append(state["description"])
            return dict(CALM, harsh_noise=0.1, never_quiet=0.7), 0.00003

        taste = dict(load(), artists=[])
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "k"}), mock.patch("worker.jev.db.log"):
            self.assertEqual(Jev(taste).process(self.conn, ask=ask)[0], 1)
        self.assertTrue(seen[0].startswith(LONG + "\n\n"), seen[0][:420])
        self.assertIn("Ihre Musik ist ebenso Folk- wie Indierock", seen[0])
        self.assertEqual(self.conn.execute("SELECT jev->>'never_quiet' FROM findings").fetchone()[0], "0.7")

    def test_t66_upcoming_hafenklang_is_read_again_once(self):
        schema = (Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text()
        for title, url, days in (("stammtisch", "https://www.hafenklang.com/programm?cpnr=70145", 4),
                                 ("past", "https://www.hafenklang.com/programm?cpnr=1", -2),
                                 ("knust", "https://knusthamburg.de/x", 4)):
            mid = self.conn.execute(
                "INSERT INTO materials (source_id, url, title, starts_at, status) VALUES (%s, %s, %s, %s, 'done')"
                " RETURNING id", (self.source, url, title, self.now + timedelta(days=days)),
            ).fetchone()[0]
            self.conn.execute(
                "INSERT INTO findings (material_id, summary, model, prompt_version, extra, enriched_at)"
                " VALUES (%s, '', 'm', 'v', 'Sylvestro***mainfloor: Drumbule', now())", (mid,),
            )
        self.conn.execute("DELETE FROM schema_fixes")  # as on the live base before T66
        self.conn.execute(schema)
        read = "SELECT m.title, f.extra IS NULL, f.enriched_at IS NULL FROM findings f" \
               " JOIN materials m ON m.id = f.material_id ORDER BY m.title"
        self.assertEqual(self.conn.execute(read).fetchall(),
                         [("knust", False, False), ("past", False, False), ("stammtisch", True, True)])
        self.conn.execute("UPDATE findings SET extra = 'own text', enriched_at = now()")  # read again by the worker
        self.conn.execute(schema)  # the next start: nothing reset any more
        self.assertEqual({row[1] for row in self.conn.execute(read)}, {False})


if __name__ == "__main__":
    unittest.main()
