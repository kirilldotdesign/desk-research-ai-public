"""SPEC 2 part 4: the second step. Jev first decides on the line from the venue's list; an event that may
be for Kirill ("suspect") is then read whole: its own page and the SoundCloud / Bandcamp of its acts.
No model here: plain HTTP. Jev is asked again with what was found.

Suspect (T34): next 14 days, not pushed, no stop question at or above its threshold (clear techno / house /
hip-hop / mainstream is left alone), and one of: close to a threshold (near >= NEAR, as in the radar), Jev saw
almost nothing (text shorter than SHORT), or the venue is in taste.yaml deep_venues. Once per event.
"""

from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

import db
from worker.taste import load, near, norm_artist, stopped

SERVICE = "worker"
DAYS = 14
NEAR = 0.5
SHORT = 300
PAGE_CHARS = 1500  # T35: like the description Jev already gets
BLOCK_CHARS = 40  # shorter blocks are menus, buttons, dates
BATCH = 3  # events per worker cycle: the loop also writes summaries


def is_deep(venue, deep_venues):
    name = norm_artist(venue)
    return bool(name) and any(norm_artist(v) and norm_artist(v) in name for v in deep_venues)


def suspect(jev, text, venue, taste):
    thresholds = taste["thresholds"]
    if not jev or stopped(jev, thresholds):
        return False
    return near(jev, thresholds) >= NEAR or len((text or "").strip()) < SHORT or is_deep(venue, taste["deep_venues"])


def suspects(conn, taste=None, now=None, limit=None):
    """Rows (finding id, url, venue, text) to read whole, the soonest first."""
    taste = taste or load()
    now = now or datetime.now(timezone.utc)
    rows = conn.execute(
        """SELECT f.id, m.url, coalesce(m.venue, f.entity), m.text, f.jev
           FROM findings f JOIN materials m ON m.id = f.material_id
           WHERE f.jev IS NOT NULL AND f.enriched_at IS NULL AND f.taste_pushed_at IS NULL
             AND m.starts_at >= %s AND m.starts_at < %s
           ORDER BY m.starts_at""",
        (now, now + timedelta(days=DAYS)),
    ).fetchall()
    out = [(fid, url, venue, text) for fid, url, venue, text, jev in rows if suspect(jev, text, venue, taste)]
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
        self.stack, self.hidden, self.blocks, self.current = [], 0, [], []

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


def page_text(page, limit=PAGE_CHARS):
    """Visible text of an event page: blocks of BLOCK_CHARS+ characters, without menus, scripts, cookie banners."""
    parser = _Text()
    parser.feed(page or "")
    parser._flush()
    blocks = []
    for block in parser.blocks:
        if len(block) >= BLOCK_CHARS and block not in blocks:
            blocks.append(block)
    return "\n".join(blocks)[:limit]


def read_whole(url, get):
    """What the second step found about one event, as text for Jev ('' = nothing)."""
    try:
        page = get(url)
    except Exception as error:  # noqa: BLE001 — the page does not come: the event keeps what it had
        db.log(SERVICE, f"вторая ступень: страница {url} не пришла: {error}")
        return ""
    return page_text(page)


def enrich(conn, get=None, taste=None, now=None, limit=BATCH):
    """Read a few suspects whole, store what was found (findings.extra). Returns how many were read."""
    from collector.main import fetch

    rows = suspects(conn, taste, now, limit)
    for finding_id, url, _venue, _text in rows:
        extra = read_whole(url, get or fetch)
        conn.execute(
            "UPDATE findings SET extra = %s, enriched_at = now() WHERE id = %s", (extra or None, finding_id)
        )
    return len(rows)
