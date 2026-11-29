"""SQLite storage.

The schema is built around people, not just shows, so that "follow a person
across podcasts" can be added later: a show we only know about because a
tracked person guested on it is stored with subscribed = 0.
"""

import re
import sqlite3
import unicodedata
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS shows (
    id            INTEGER PRIMARY KEY,
    feed_url      TEXT NOT NULL UNIQUE,
    title         TEXT,
    link          TEXT,
    subscribed    INTEGER NOT NULL DEFAULT 1,
    etag          TEXT,
    last_modified TEXT,
    fetched_at    TEXT,
    fetch_error   TEXT,
    discovered_via TEXT,                -- NULL for shows you imported; 'podcastindex' for suggestions
    latest_episode TEXT                 -- newest episode date, as reported by a podcast directory
);

CREATE TABLE IF NOT EXISTS episodes (
    id                   INTEGER PRIMARY KEY,
    show_id              INTEGER NOT NULL REFERENCES shows(id),
    guid                 TEXT NOT NULL,
    title                TEXT,
    published            TEXT,
    description          TEXT,
    link                 TEXT,
    audio_url            TEXT,
    people_extracted_at  TEXT,
    UNIQUE (show_id, guid)
);

CREATE TABLE IF NOT EXISTS people (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    normalized_name TEXT NOT NULL UNIQUE,
    href            TEXT
);

-- Who was on which episode, in what role, and how we know.
CREATE TABLE IF NOT EXISTS appearances (
    episode_id  INTEGER NOT NULL REFERENCES episodes(id),
    person_id   INTEGER NOT NULL REFERENCES people(id),
    role        TEXT NOT NULL,            -- host | guest | unknown
    source      TEXT NOT NULL,            -- feed_tag | ai
    confidence  TEXT NOT NULL,            -- high | medium | low
    PRIMARY KEY (episode_id, person_id, role)
);

-- Other spellings of a person, kept after a merge so later extracts find the same row.
CREATE TABLE IF NOT EXISTS person_aliases (
    normalized_name TEXT PRIMARY KEY,
    person_id       INTEGER NOT NULL REFERENCES people(id)
);

-- Pairs someone has said are different people, so they aren't suggested again.
CREATE TABLE IF NOT EXISTS not_same_people (
    person_a INTEGER NOT NULL REFERENCES people(id),
    person_b INTEGER NOT NULL REFERENCES people(id),
    PRIMARY KEY (person_a, person_b),
    CHECK (person_a < person_b)
);

-- People known to host a show as a whole (from a directory's feed author), not tied to one episode.
CREATE TABLE IF NOT EXISTS show_hosts (
    show_id   INTEGER NOT NULL REFERENCES shows(id),
    person_id INTEGER NOT NULL REFERENCES people(id),
    source    TEXT NOT NULL,
    PRIMARY KEY (show_id, person_id)
);

-- When each person was last searched for in a podcast directory, so searches aren't repeated.
CREATE TABLE IF NOT EXISTS person_searches (
    person_id   INTEGER NOT NULL REFERENCES people(id),
    source      TEXT NOT NULL,
    searched_at TEXT NOT NULL,
    results     INTEGER NOT NULL,
    PRIMARY KEY (person_id, source)
);

CREATE INDEX IF NOT EXISTS idx_appearances_person ON appearances(person_id);
CREATE INDEX IF NOT EXISTS idx_episodes_show ON episodes(show_id);
"""


def connect(path: str | Path) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    _migrate(conn)
    conn.executescript(SCHEMA)
    return conn


# Columns added after a table first shipped. CREATE TABLE IF NOT EXISTS won't add them to an old database.
ADDED_COLUMNS = [("shows", "discovered_via", "TEXT"), ("shows", "latest_episode", "TEXT")]


def _migrate(conn: sqlite3.Connection) -> None:
    for table, column, kind in ADDED_COLUMNS:
        existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if existing and column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    conn.commit()


def normalize_name(name: str) -> str:
    """Rough key for matching the same person across sources.

    Lowercase, strip accents, punctuation and extra spaces, drop a leading '@'.
    Nicknames and other variants are handled by merging (see people.py).
    """
    text = unicodedata.normalize("NFKD", name)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower().strip().lstrip("@")
    text = re.sub(r"[^\w\s'-]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def upsert_show(conn, feed_url: str, title: str | None = None, subscribed: bool = True) -> int:
    conn.execute(
        """INSERT INTO shows (feed_url, title, subscribed) VALUES (?, ?, ?)
           ON CONFLICT(feed_url) DO UPDATE SET
             title = COALESCE(shows.title, excluded.title),
             subscribed = MAX(shows.subscribed, excluded.subscribed)""",
        (feed_url, title, int(subscribed)),
    )
    return conn.execute("SELECT id FROM shows WHERE feed_url = ?", (feed_url,)).fetchone()["id"]


def find_person_id(conn, name: str) -> int | None:
    """The person with this name, or with this name as a merged alias."""
    key = normalize_name(name)
    row = conn.execute("SELECT id FROM people WHERE normalized_name = ?", (key,)).fetchone()
    if row:
        return row["id"]
    row = conn.execute("SELECT person_id FROM person_aliases WHERE normalized_name = ?", (key,)).fetchone()
    return row["person_id"] if row else None


def upsert_person(conn, name: str, href: str | None = None) -> int | None:
    key = normalize_name(name)
    if not key:
        return None
    alias = conn.execute("SELECT person_id FROM person_aliases WHERE normalized_name = ?", (key,)).fetchone()
    if alias:
        conn.execute("UPDATE people SET href = COALESCE(href, ?) WHERE id = ?", (href, alias["person_id"]))
        return alias["person_id"]
    conn.execute(
        """INSERT INTO people (name, normalized_name, href) VALUES (?, ?, ?)
           ON CONFLICT(normalized_name) DO UPDATE SET href = COALESCE(people.href, excluded.href)""",
        (name.strip(), key, href),
    )
    return conn.execute("SELECT id FROM people WHERE normalized_name = ?", (key,)).fetchone()["id"]


CONFIDENCE_RANK = {"low": 0, "medium": 1, "high": 2}


def add_appearance(conn, episode_id: int, person_id: int, role: str, source: str, confidence: str) -> None:
    """Record an appearance. A feed tag beats AI; higher confidence beats lower."""
    existing = conn.execute(
        "SELECT source, confidence FROM appearances WHERE episode_id=? AND person_id=? AND role=?",
        (episode_id, person_id, role),
    ).fetchone()
    if existing:
        if existing["source"] == "feed_tag" and source != "feed_tag":
            return
        if source == existing["source"] and CONFIDENCE_RANK[confidence] <= CONFIDENCE_RANK[existing["confidence"]]:
            return
    conn.execute(
        """INSERT OR REPLACE INTO appearances (episode_id, person_id, role, source, confidence)
           VALUES (?, ?, ?, ?, ?)""",
        (episode_id, person_id, role, source, confidence),
    )
