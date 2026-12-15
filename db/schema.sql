-- Desk Research: five tables.
-- sources     -> where we collect from
-- materials   -> what the collector brought (one row per link)
-- findings    -> what the worker extracted with the model
-- runs        -> every run of every block, with status
-- subscribers -> who pressed Start in the Telegram bot

CREATE TABLE IF NOT EXISTS sources (
    id          SERIAL PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    kind        TEXT NOT NULL,            -- parser name in collector/
    url         TEXT NOT NULL,
    active      BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS runs (
    id           SERIAL PRIMARY KEY,
    service      TEXT NOT NULL,           -- collector | worker | bot
    status       TEXT NOT NULL,           -- started | running | finished | failed
    started_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at  TIMESTAMPTZ,
    items        INTEGER NOT NULL DEFAULT 0,
    note         TEXT
);

CREATE TABLE IF NOT EXISTS materials (
    id            SERIAL PRIMARY KEY,
    source_id     INTEGER NOT NULL REFERENCES sources(id),
    run_id        INTEGER REFERENCES runs(id),
    url           TEXT NOT NULL UNIQUE,
    title         TEXT NOT NULL,
    text          TEXT,
    published_at  TIMESTAMPTZ,
    collected_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    status        TEXT NOT NULL DEFAULT 'new'   -- new | done | skipped | failed
);

CREATE TABLE IF NOT EXISTS findings (
    id              SERIAL PRIMARY KEY,
    material_id     INTEGER NOT NULL UNIQUE REFERENCES materials(id),
    entity          TEXT,                 -- company the material is about
    summary         TEXT NOT NULL,
    model           TEXT NOT NULL,
    prompt_version  TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- the bot marks a finding when it has been sent to subscribers
ALTER TABLE findings ADD COLUMN IF NOT EXISTS sent_at TIMESTAMPTZ;

-- SPEC 2 v5 T24: Jev's probabilities {question: p}, an act from DADA DANCE, when asked (NULL = not asked yet)
ALTER TABLE findings ADD COLUMN IF NOT EXISTS jev JSONB;
ALTER TABLE findings ADD COLUMN IF NOT EXISTS taste_artist BOOLEAN;
ALTER TABLE findings ADD COLUMN IF NOT EXISTS jev_at TIMESTAMPTZ;
-- SPEC 2 v6 T26: when the event went out as "Neu nach deinem Geschmack" (NULL = not pushed)
ALTER TABLE findings ADD COLUMN IF NOT EXISTS taste_pushed_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS subscribers (
    chat_id     BIGINT PRIMARY KEY,
    name        TEXT,
    started_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- SPEC 1 (T1): events instead of AI news
ALTER TABLE materials ADD COLUMN IF NOT EXISTS starts_at TIMESTAMPTZ;  -- event start, Europe/Berlin
ALTER TABLE materials ADD COLUMN IF NOT EXISTS venue TEXT;            -- club / location name
-- SPEC 2 v5 T23: the acts of the event, where the source names them (NULL = collected before T23)
ALTER TABLE materials ADD COLUMN IF NOT EXISTS artists TEXT[];
ALTER TABLE findings  ADD COLUMN IF NOT EXISTS event_type TEXT;       -- Konzert | Party | Sonstiges

-- remove the AI template: findings -> materials -> sources (idempotent, by source name)
DELETE FROM findings WHERE material_id IN (
    SELECT m.id FROM materials m JOIN sources s ON s.id = m.source_id
    WHERE s.name IN ('Hacker News', 'Hacker News: Anthropic', 'Hacker News: OpenAI', 'arXiv cs.AI', 'Хабр: ИИ'));
DELETE FROM materials WHERE source_id IN (
    SELECT id FROM sources
    WHERE name IN ('Hacker News', 'Hacker News: Anthropic', 'Hacker News: OpenAI', 'arXiv cs.AI', 'Хабр: ИИ'));
DELETE FROM sources
    WHERE name IN ('Hacker News', 'Hacker News: Anthropic', 'Hacker News: OpenAI', 'arXiv cs.AI', 'Хабр: ИИ');

-- kind = name of the parser in collector/
INSERT INTO sources (name, kind, url) VALUES
    ('Grünspan',           'gruenspan', 'https://www.gruenspan.de/'),
    ('Uebel & Gefährlich', 'uebel',     'https://www.uebelundgefaehrlich.com/'),
    ('Molotow',            'molotow',   'https://molotowclub.com/programm/programm.php'),
    ('Knust',              'knust',     'https://knusthamburg.de/programm/')
ON CONFLICT (name) DO NOTHING;
-- T5: Knust dates are on the programme page, not in the API
UPDATE sources SET url = 'https://knusthamburg.de/programm/' WHERE name = 'Knust';

-- SPEC 3: the whole Hamburg club scene (aggregators lose to a venue's own site on duplicates)
INSERT INTO sources (name, kind, url) VALUES
    ('oh schon hell', 'ohschonhell', 'https://ohschonhell.de/ajax/data_cache_db.php?load=initial&osh_page=hamburg'),
    ('Concert News',  'concertnews', 'https://www.concert-news.de/konzertkalender/'),
    ('Golden Pudel Club', 'pudel',   'https://pudel.com/programm/'),
    ('Hafenklang',    'hafenklang',  'https://www.hafenklang.com/programm/'),
    ('Südpol',        'suedpol',     'https://www.suedpol.org/'),
    ('Rote Flora',    'roteflora',   'https://www.rote-flora.de/programm/'),
    ('MS Stubnitz',   'stubnitz',    'https://www.stubnitz.com/events/')
ON CONFLICT (name) DO NOTHING;

-- sperrstunde.org blocks AI crawlers (GPTBot, ClaudeBot) in robots.txt. Kirill decided 04.11: switch it on,
-- collected from the server only (one request a day under the project's User-Agent).
INSERT INTO sources (name, kind, url, active) VALUES ('sperrstunde', 'sperrstunde', 'https://www.sperrstunde.org/', TRUE)
ON CONFLICT (name) DO NOTHING;
UPDATE sources SET active = TRUE WHERE name = 'sperrstunde' AND NOT active;

-- Elbphilharmonie: robots.txt disallows ClaudeBot, generic bots may read /de/programm/. Kirill decided 04.11: take it
-- (traditional / world music). Only the first programme page (≈ next 1–2 days).
INSERT INTO sources (name, kind, url) VALUES ('Elbphilharmonie', 'elbphilharmonie', 'https://www.elbphilharmonie.de/de/programm/')
ON CONFLICT (name) DO NOTHING;

-- SPEC 4 (sources, part 2) — Kirill 04.11: "делай, спеку потом"
INSERT INTO sources (name, kind, url) VALUES
    ('KRACH Metal',   'krach',      'https://krach.app/de/metal-konzerte-hamburg'),
    ('Markthalle',    'markthalle', 'https://markthalle-hamburg.de/'),
    ('Kampnagel',     'kampnagel',  'https://kampnagel.de/kalender'),
    ('VAMH',          'vamh',       'https://vamh.de/gigs'),
    ('Fabrik',        'fabrik',     'https://www.fabrik.de/programm'),
    ('Frau Hedi',     'frauhedi',   'https://frauhedi.de/'),
    ('Pony Bar',      'ponybar',    'https://programm.ponybar.de/'),
    ('KENT Club',     'kentclub',   'https://www.kentclub.de/programm'),
    ('Cascadas',      'cascadas',   'https://cascadas.club/programm/')
ON CONFLICT (name) DO NOTHING;

-- SPEC 2 part 11 T63: KOMET Musik Bar — this month's page. The preview of the next month says "Termine folgen"
-- until late in the month (10.12): as a source it would be "0 events" (= broken) most days, so it is left out.
INSERT INTO sources (name, kind, url) VALUES ('KOMET', 'komet', 'https://komet-st-pauli.de/')
ON CONFLICT (name) DO NOTHING;

-- SPEC-3 T19: concert-news.de times out from the course server. GitHub Actions mirrors it daily
-- (.github/workflows/concertnews.yml) as facts-only JSON on the `data` branch; the collector reads that.
UPDATE sources SET kind = 'concertnews_json',
    url = 'https://raw.githubusercontent.com/kirilldotdesign/desk-research-ai-public/data/concertnews.json'
WHERE name = 'Concert News';

-- SPEC 2 v6 T26: 👍 (1) / 👎 (-1) per event, chat and channel (push | radar); pressing again changes the vote
CREATE TABLE IF NOT EXISTS votes (
    finding_id  INTEGER NOT NULL REFERENCES findings(id) ON DELETE CASCADE,
    chat_id     BIGINT NOT NULL,
    channel     TEXT NOT NULL,
    vote        SMALLINT NOT NULL,
    voted_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (finding_id, chat_id, channel)
);

-- SPEC 2 part 4 T34: the second step (event page, SoundCloud / Bandcamp) was done for this event (NULL = not yet)
ALTER TABLE findings ADD COLUMN IF NOT EXISTS enriched_at TIMESTAMPTZ;
-- SPEC 2 part 4 T35: what the second step found (event page, later SoundCloud / Bandcamp), shown to Jev
ALTER TABLE findings ADD COLUMN IF NOT EXISTS extra TEXT;
-- SPEC 2 part 4 T36: SoundCloud / Bandcamp of the acts, where the source links them (oh schon hell lineup)
ALTER TABLE materials ADD COLUMN IF NOT EXISTS links TEXT[];
-- SPEC 2 part 5 T39: what Kirill saw when he voted: Jev's answers and the closest question {jev, question, p, t}
ALTER TABLE votes ADD COLUMN IF NOT EXISTS seen JSONB;
-- SPEC 2 part 5 T39: Jev's answers at the moment of the push (they can change later: second step, merge)
ALTER TABLE findings ADD COLUMN IF NOT EXISTS push_jev JSONB;
-- SPEC 2 part 5 T40: a radar is frozen when sent: its cards in order, with Jev's answers as shown
CREATE SEQUENCE IF NOT EXISTS radar_ids;
CREATE TABLE IF NOT EXISTS radar_cards (
    radar_id    INTEGER NOT NULL,
    position    INTEGER NOT NULL,
    finding_id  INTEGER REFERENCES findings(id) ON DELETE SET NULL,
    jev         JSONB,
    PRIMARY KEY (radar_id, position)
);
-- SPEC 2 part 5 T42: how often the summary model failed on this material (retried at most 3 times, only upcoming)
ALTER TABLE materials ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 0;
-- SPEC 2 part 6 T44: why 👎 — musik | format | termin (termin: not used for learning)
ALTER TABLE votes ADD COLUMN IF NOT EXISTS reason TEXT;
-- SPEC 2 part 6 T45: the taste DNA of a vote — tag + words from the text that support it; Kirill confirms (T46)
CREATE TABLE IF NOT EXISTS taste_dna (
    finding_id    INTEGER NOT NULL REFERENCES findings(id) ON DELETE CASCADE,
    chat_id       BIGINT NOT NULL,
    channel       TEXT NOT NULL,
    vote          SMALLINT NOT NULL,
    question      TEXT,
    tag           TEXT,
    terms         TEXT[] NOT NULL DEFAULT '{}',
    status        TEXT NOT NULL,          -- proposed | empty | confirmed | rejected
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    asked_at      TIMESTAMPTZ,            -- the bot showed it to Kirill
    confirmed_at  TIMESTAMPTZ,
    PRIMARY KEY (finding_id, chat_id, channel)
);
-- SPEC 2 part 6 T47: DNA words Kirill switched off in /taste (normalised: lower case, single spaces)
CREATE TABLE IF NOT EXISTS taste_muted (
    term      TEXT PRIMARY KEY,
    muted_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- SPEC 2 part 6 T50 / T51: changes to the taste Kirill accepts with one tap, checked on the labelled events first
CREATE TABLE IF NOT EXISTS taste_changes (
    id           SERIAL PRIMARY KEY,
    kind         TEXT NOT NULL,           -- examples | stop_words | threshold
    question     TEXT NOT NULL,
    words        TEXT[] NOT NULL DEFAULT '{}',
    value        REAL,                    -- threshold: the new value
    reason       TEXT,                    -- why it is proposed, shown to Kirill
    status       TEXT NOT NULL,           -- proposed | accepted | applied | failed | declined
    result       JSONB,                   -- the check: go / caught / no / false / passed
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_at      TIMESTAMPTZ,
    decided_at   TIMESTAMPTZ,
    applied_at   TIMESTAMPTZ,
    notified_at  TIMESTAMPTZ
);
-- SPEC 2 part 7 T52: which sent message belongs to which event (a reply to it is Kirill's "why")
CREATE TABLE IF NOT EXISTS bot_messages (
    chat_id     BIGINT NOT NULL,
    message_id  BIGINT NOT NULL,
    finding_id  INTEGER REFERENCES findings(id) ON DELETE CASCADE,
    channel     TEXT NOT NULL,            -- push | radar
    kind        TEXT NOT NULL,            -- push | dna | why
    sent_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (chat_id, message_id)
);
-- SPEC 2 part 7 T52: Kirill's own words why he likes / dislikes an event (kept; deletable in /taste)
CREATE TABLE IF NOT EXISTS vote_texts (
    id            SERIAL PRIMARY KEY,
    finding_id    INTEGER NOT NULL REFERENCES findings(id) ON DELETE CASCADE,
    chat_id       BIGINT NOT NULL,
    channel       TEXT NOT NULL,
    text          TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    processed_at  TIMESTAMPTZ,            -- T53: Haiku read it
    cost          REAL,
    notified_at   TIMESTAMPTZ             -- T54: the bot said what it took from it
);
-- SPEC 2 part 7 T53: what Kirill's text says — aspects with a direction; music / instrument / region / format teach
CREATE TABLE IF NOT EXISTS taste_aspects (
    text_id   INTEGER NOT NULL REFERENCES vote_texts(id) ON DELETE CASCADE,
    term      TEXT NOT NULL,
    kind      TEXT NOT NULL,              -- music | instrument | region | format | venue | crowd | practical
    polarity  SMALLINT NOT NULL,          -- 1 liked, -1 disliked
    active    BOOLEAN NOT NULL DEFAULT TRUE,  -- T54: Kirill can switch an aspect off (korrigieren)
    PRIMARY KEY (text_id, term)
);

-- SPEC 2 part 12 T66: until T66 the second step read Hafenklang's "Vorschau" (other evenings) as the event's text.
-- Upcoming Hafenklang events are read again — once: the first start of the new code marks the fix as done.
CREATE TABLE IF NOT EXISTS schema_fixes (
    name     TEXT PRIMARY KEY,
    done_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
WITH done AS (INSERT INTO schema_fixes (name) VALUES ('T66 hafenklang vorschau') ON CONFLICT DO NOTHING RETURNING name)
UPDATE findings f SET extra = NULL, enriched_at = NULL
FROM materials m, done
WHERE m.id = f.material_id AND m.url LIKE 'https://www.hafenklang.com/%' AND m.starts_at >= now();

-- SPEC 2 part 13 T70: a 👎 keeps the whole series out (same venue + title, compared in bot/series.py);
-- undone_at: lifted with ↺ in /taste or by a 👍 on the same evening. Every 👎 given before T70 counts too.
CREATE TABLE IF NOT EXISTS series_out (
    finding_id  INTEGER NOT NULL REFERENCES findings(id) ON DELETE CASCADE,
    chat_id     BIGINT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    undone_at   TIMESTAMPTZ,
    PRIMARY KEY (finding_id, chat_id)
);
WITH done AS (INSERT INTO schema_fixes (name) VALUES ('T70 series out') ON CONFLICT DO NOTHING RETURNING name)
INSERT INTO series_out (finding_id, chat_id, created_at)
SELECT v.finding_id, v.chat_id, v.voted_at FROM votes v, done WHERE v.vote < 0
ON CONFLICT DO NOTHING;

-- SPEC 2 part 13 T71: pushed evenings listed in "Deine Woche" (an evening comes at most twice)
CREATE TABLE IF NOT EXISTS week_lines (
    finding_id  INTEGER NOT NULL REFERENCES findings(id) ON DELETE CASCADE,
    sent_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- SPEC 2 part 15 T77: what every source gave in every collector run (the overview page shows the last 14)
CREATE TABLE IF NOT EXISTS source_runs (
    run_id     INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    source_id  INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    in_window  INTEGER NOT NULL DEFAULT 0,    -- events of the next 14 days the page gave
    new        INTEGER NOT NULL DEFAULT 0,    -- of them new in the base
    error      TEXT,                          -- the page did not come (HTTP error, timeout, parser)
    at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, source_id)
);
