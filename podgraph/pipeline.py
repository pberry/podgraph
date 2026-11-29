"""The steps of milestone 1: import subscriptions, fetch episodes, find people."""

import sqlite3
from collections.abc import Callable
from datetime import datetime, timezone

from . import db, feeds
from .extract import EpisodeInput, ExtractionError, Extractor
from .opml import parse_opml

Log = Callable[[str], None]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def import_opml(conn: sqlite3.Connection, data: bytes) -> int:
    subs = parse_opml(data)
    for s in subs:
        db.upsert_show(conn, s.feed_url, s.title, subscribed=True)
    conn.commit()
    return len(subs)


def store_feed(conn: sqlite3.Connection, show_id: int, parsed: feeds.ParsedFeed) -> int:
    """Save a parsed feed. Returns how many episodes were new."""
    conn.execute(
        "UPDATE shows SET title = COALESCE(?, title), link = COALESCE(?, link) WHERE id = ?",
        (parsed.title, parsed.link, show_id),
    )
    new = 0
    for ep in parsed.episodes:
        cur = conn.execute(
            """INSERT OR IGNORE INTO episodes (show_id, guid, title, published, description, link, audio_url)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (show_id, ep.guid, ep.title, ep.published, ep.description, ep.link, ep.audio_url),
        )
        new += cur.rowcount
        episode_id = conn.execute(
            "SELECT id FROM episodes WHERE show_id = ? AND guid = ?", (show_id, ep.guid)
        ).fetchone()["id"]

        # People named by the feed itself are trusted as-is.
        for person in parsed.channel_people + ep.people:
            pid = db.upsert_person(conn, person.name, person.href)
            if pid:
                role = person.role if person.role in ("host", "guest") else "unknown"
                db.add_appearance(conn, episode_id, pid, role, "feed_tag", "high")
        if ep.people:
            # The episode names its own people, so there's no need to ask the AI.
            conn.execute(
                "UPDATE episodes SET people_extracted_at = COALESCE(people_extracted_at, ?) WHERE id = ?",
                (_now(), episode_id),
            )
    return new


def fetch_all(conn: sqlite3.Connection, log: Log = print, fetcher=feeds.fetch) -> None:
    shows = conn.execute(
        "SELECT id, feed_url, title, etag, last_modified FROM shows WHERE subscribed = 1 ORDER BY id"
    ).fetchall()
    for show in shows:
        label = show["title"] or show["feed_url"]
        try:
            result = fetcher(show["feed_url"], show["etag"], show["last_modified"])
        except Exception as e:  # network errors, bad status codes
            conn.execute("UPDATE shows SET fetch_error = ?, fetched_at = ? WHERE id = ?", (str(e), _now(), show["id"]))
            conn.commit()
            log(f"  ! {label}: {e}")
            continue
        if result.status == 304:
            conn.execute("UPDATE shows SET fetched_at = ?, fetch_error = NULL WHERE id = ?", (_now(), show["id"]))
            conn.commit()
            log(f"  = {label}: unchanged")
            continue
        parsed = feeds.parse_feed(result.content)
        new = store_feed(conn, show["id"], parsed)
        conn.execute(
            "UPDATE shows SET etag = ?, last_modified = ?, fetched_at = ?, fetch_error = NULL WHERE id = ?",
            (result.etag, result.last_modified, _now(), show["id"]),
        )
        conn.commit()
        log(f"  + {parsed.title or label}: {len(parsed.episodes)} episodes ({new} new)")


def pending_episodes(conn: sqlite3.Connection, per_show: int | None) -> dict[int, list[sqlite3.Row]]:
    """Episodes still needing AI extraction, newest first, grouped by show."""
    rows = conn.execute(
        """SELECT e.id, e.show_id, e.title, e.published, e.description
           FROM episodes e JOIN shows s ON s.id = e.show_id
           WHERE e.people_extracted_at IS NULL AND s.subscribed = 1
           ORDER BY e.show_id, e.published DESC"""
    ).fetchall()
    grouped: dict[int, list[sqlite3.Row]] = {}
    for r in rows:
        bucket = grouped.setdefault(r["show_id"], [])
        if per_show is None or len(bucket) < per_show:
            bucket.append(r)
    return grouped


def estimate(conn: sqlite3.Connection, per_show: int | None) -> tuple[int, int]:
    """(episode count, rough input tokens). Tokens are a 4-characters-per-token guess."""
    grouped = pending_episodes(conn, per_show)
    count = sum(len(v) for v in grouped.values())
    chars = sum(len(r["title"] or "") + min(len(r["description"] or ""), 6000) for v in grouped.values() for r in v)
    return count, chars // 4


def extract_all(
    conn: sqlite3.Connection,
    extractor: Extractor,
    per_show: int | None = 25,
    batch_size: int = 20,
    log: Log = print,
) -> int:
    """Ask the AI about episodes not yet processed. Returns episodes processed."""
    done = 0
    for show_id, rows in pending_episodes(conn, per_show).items():
        show = conn.execute("SELECT title, feed_url FROM shows WHERE id = ?", (show_id,)).fetchone()
        title = show["title"] or show["feed_url"]
        hosts = [
            r["name"]
            for r in conn.execute(
                """SELECT DISTINCT p.name FROM appearances a
                   JOIN people p ON p.id = a.person_id JOIN episodes e ON e.id = a.episode_id
                   WHERE e.show_id = ? AND a.role = 'host' AND a.source = 'feed_tag'""",
                (show_id,),
            )
        ]
        for i in range(0, len(rows), batch_size):
            batch = rows[i : i + batch_size]
            inputs = [EpisodeInput(r["id"], r["title"] or "", r["published"], r["description"] or "") for r in batch]
            try:
                result = extractor.extract(title, hosts, inputs)
            except ExtractionError as e:
                log(f"  ! {title}: {e}")
                continue
            for ep in result.episodes:
                for person in ep.people:
                    pid = db.upsert_person(conn, person.name)
                    if pid:
                        db.add_appearance(conn, ep.episode_id, pid, person.role, "ai", person.confidence)
            conn.executemany(
                "UPDATE episodes SET people_extracted_at = ? WHERE id = ?",
                [(_now(), ep.id) for ep in inputs],
            )
            conn.commit()
            done += len(inputs)
            log(f"  + {title}: {done} episodes processed so far")
    return done
