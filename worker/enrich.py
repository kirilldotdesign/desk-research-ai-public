"""SPEC 2 part 4: the second step. Jev first decides on the line from the venue's list; an event that may
be for Kirill ("suspect") is then read whole: its own page and the SoundCloud / Bandcamp of its acts.
No model here: plain HTTP. Jev is asked again with what was found.

Suspect (T34): next 14 days, not pushed, no stop question at or above its threshold (clear techno / house /
hip-hop / mainstream is left alone), and one of: close to a threshold (near >= NEAR, as in the radar), Jev saw
almost nothing (text shorter than SHORT), or the venue is in taste.yaml deep_venues. Once per event.
"""

import html as htmllib
import json
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin

import db
from collector.venues import music_links
from worker.taste import load, near, norm_artist, stopped

SERVICE = "worker"
DAYS = 14
NEAR = 0.5
SHORT = 300
PAGE_CHARS = 1500  # T35: like the description Jev already gets
BLOCK_CHARS = 40  # shorter blocks are menus, buttons, dates
BATCH = 3  # events per worker cycle: the loop also writes summaries
ACTS = 3  # T36: SoundCloud / Bandcamp profiles per event
BIO_CHARS = 400
PAUSE = 2.0  # seconds before every profile request: at most one request in 2 seconds


def is_deep(venue, deep_venues):
    name = norm_artist(venue)
    return bool(name) and any(norm_artist(v) and norm_artist(v) in name for v in deep_venues)


def suspect(jev, text, venue, taste):
    thresholds = taste["thresholds"]
    if not jev or stopped(jev, thresholds):
        return False
    return near(jev, thresholds) >= NEAR or len((text or "").strip()) < SHORT or is_deep(venue, taste["deep_venues"])


def suspects(conn, taste=None, now=None, limit=None):
    """Rows (finding id, url, venue, links from the source) to read whole, the soonest first."""
    taste = taste or load()
    now = now or datetime.now(timezone.utc)
    rows = conn.execute(
        """SELECT f.id, m.url, coalesce(m.venue, f.entity), m.links, f.jev, m.text
           FROM findings f JOIN materials m ON m.id = f.material_id
           WHERE f.jev IS NOT NULL AND f.enriched_at IS NULL AND f.taste_pushed_at IS NULL
             AND m.starts_at >= %s AND m.starts_at < %s
           ORDER BY m.starts_at""",
        (now, now + timedelta(days=DAYS)),
    ).fetchall()
    out = [(fid, url, venue, links or []) for fid, url, venue, links, jev, text in rows if suspect(jev, text, venue, taste)]
    return out[:limit] if limit else out


# ---------- T35: the event's own page as text ----------

SKIP = {"script", "style", "nav", "header", "footer", "form", "noscript", "svg", "iframe", "button", "select"}
BLOCK = {"p", "div", "section", "article", "main", "li", "ul", "ol", "table", "tr", "td", "dd", "dt", "br",
         "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"}
VOID = {"br", "img", "hr", "meta", "link", "input", "source", "wbr", "area", "base", "col", "embed", "param", "track"}
FRAME = {"html", "body", "main", "article"}  # a "cookie" class here must not hide the whole page (Markthalle)


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.hidden, self.blocks, self.current, self.hrefs = [], 0, [], [], []

    def _flush(self):
        text = " ".join(" ".join(self.current).split())
        if text:
            self.blocks.append(text)
        self.current = []

    def handle_starttag(self, tag, attrs):
        if tag in BLOCK:
            self._flush()
        if tag in VOID:
            return
        if not self.hidden:  # T36: links of the content, not of the venue's menu and footer
            self.hrefs += [v for k, v in attrs if k in ("href", "src") and v]
        marker = " ".join(v or "" for k, v in attrs if k in ("class", "id")).lower()
        hide = tag in SKIP or (tag not in FRAME and ("cookie" in marker or "consent" in marker))
        self.stack.append((tag, hide))
        self.hidden += hide

    def handle_endtag(self, tag):
        if tag in BLOCK:
            self._flush()
        if tag in VOID or all(t != tag for t, _ in self.stack):
            return  # a stray closing tag does not unbalance the rest
        while self.stack:
            open_tag, hide = self.stack.pop()
            self.hidden -= hide
            if open_tag == tag:
                break

    def handle_data(self, data):
        if not self.hidden:
            self.current.append(data)


def read_page(page, limit=PAGE_CHARS):
    """(visible text, music links) of an event page. Text: blocks of BLOCK_CHARS+ characters, without menus,
    scripts, cookie banners. Links: SoundCloud / Bandcamp in the content, as hrefs, players or plain text."""
    parser = _Text()
    parser.feed(page or "")
    parser._flush()
    blocks = []
    for block in parser.blocks:
        if len(block) >= BLOCK_CHARS and block not in blocks:
            blocks.append(block)
    return "\n".join(blocks)[:limit], music_links(" ".join(parser.hrefs + blocks))


def page_text(page, limit=PAGE_CHARS):
    return read_page(page, limit)[0]


# ---------- T36: what the acts' own pages say ----------


def _one_line(text, limit=BIO_CHARS):
    return " ".join(htmllib.unescape(text or "").split())[:limit]


def soundcloud(page):
    """'SoundCloud RVDS*: Electro/Ambient ×8, Techno, Ambient · <bio>' from a profile page, or None."""
    user = {}
    hydration = re.search(r"window\.__sc_hydration = (\[.*?\]);\s*</script>", page or "", re.S)
    if hydration:
        try:
            user = next((x.get("data") or {} for x in json.loads(hydration.group(1)) if x.get("hydratable") == "user"), {})
        except ValueError:
            user = {}
    genres = Counter(g.strip() for g in re.findall(r'itemprop="genre" content="([^"]*)"', page or "") if g.strip())
    bio = _one_line(user.get("description"))
    if not genres and not bio:
        return None
    tags = ", ".join(f"{g} ×{n}" if n > 1 else g for g, n in genres.most_common(5))
    return f"SoundCloud {user.get('username') or '?'}: " + " · ".join(part for part in (tags, bio) if part)


def _bandcamp_tags(page):
    return [_one_line(t, 40) for t in re.findall(r'<a class="tag"[^>]*>([^<]+)</a>', page or "")][:8]


def bandcamp(page, base, get):
    """'Bandcamp Teratoma: berlin, death metal, metal · <bio>' — the artist page gives the bio, the first
    album (one more request) the tags. None if there is neither."""
    name = re.search(r'<meta property="og:site_name" content="([^"]*)"', page or "")
    bio = re.search(r'(?s)<p id="bio-text"[^>]*>(.*?)</p>', page or "")
    bio = _one_line(re.sub(r"<[^>]+>", " ", bio.group(1))) if bio else ""
    tags = _bandcamp_tags(page)
    first = re.search(r'href="((?:https://[^"/]+)?/(?:album|track)/[^"?#]+)', page or "")
    if not tags and first:
        try:
            time.sleep(PAUSE)
            tags = _bandcamp_tags(get(urljoin(base, first.group(1))))
        except Exception as error:  # noqa: BLE001 — the bio is still worth something
            db.log(SERVICE, f"вторая ступень: альбом {base} не пришёл: {error}")
    if not tags and not bio:
        return None
    label = htmllib.unescape(name.group(1)) if name else base
    return f"Bandcamp {label}: " + " · ".join(part for part in (", ".join(tags), bio) if part)


def profile(link, get):
    """One act's line for Jev, or None (page down, nothing on it)."""
    try:
        time.sleep(PAUSE)
        page = get(link)
    except Exception as error:  # noqa: BLE001
        db.log(SERVICE, f"вторая ступень: {link} не пришёл: {error}")
        return None
    return soundcloud(page) if "soundcloud.com" in link else bandcamp(page, link, get)


def read_whole(url, get, links=()):
    """What the second step found about one event, as text for Jev ('' = nothing):
    the acts' lines first (short, the genres), then the event page."""
    text, found = "", []
    try:
        text, found = read_page(get(url))
    except Exception as error:  # noqa: BLE001 — the page does not come: the event keeps what it had
        db.log(SERVICE, f"вторая ступень: страница {url} не пришла: {error}")
    acts = list(dict.fromkeys(list(links) + found))[:ACTS]
    lines = [line for line in (profile(link, get) for link in acts) if line]
    return "\n".join(lines + [text] if text else lines)


def enrich(conn, get=None, taste=None, now=None, limit=BATCH):
    """Read a few suspects whole, store what was found (findings.extra) and let Jev ask again.
    Returns how many were read."""
    from collector.main import fetch

    rows = suspects(conn, taste, now, limit)
    found = 0
    for finding_id, url, _venue, links in rows:
        extra = read_whole(url, get or fetch, links)
        if extra:
            # T37: Jev is asked again with what was found; push and radar wait for the new answer
            conn.execute(
                """UPDATE findings SET extra = %s, enriched_at = now(), jev = NULL, jev_at = NULL, taste_artist = NULL
                   WHERE id = %s""",
                (extra, finding_id),
            )
            found += 1
        else:  # nothing more to read: the old answer stays, not asked again
            conn.execute("UPDATE findings SET enriched_at = now() WHERE id = %s", (finding_id,))
    if rows:
        db.log(SERVICE, f"вторая ступень: прочитано {len(rows)} событий, нашлось что-то у {found}")
    return len(rows)
