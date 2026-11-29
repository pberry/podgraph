"""Find podcasts beyond your subscriptions through the people on your shows.

Each person gets two Podcast Index searches:

* Episodes (search/byperson): guest spots and hosted episodes. The match is
  loose, so a result is kept only if the full name appears in the feed author,
  the episode title or the show notes.
* Shows (search/byterm): shows the person hosts, kept only if the name is in
  the feed's author or owner.

A name can still belong to a different person (there's more than one John
Siracusa podcasting). So suggestions are ranked by how many of *your* people
turn up on a show, and each one shows how the name matched.
"""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import db
from .feeds import html_to_text
from .people import name_parts
from .podcastindex import PodcastIndexError

SOURCE = "podcastindex"
Log = Callable[[str], None]

# How a name matched, strongest first: (role, confidence) -> (label, strength).
EVIDENCE = {
    ("host", "medium"): ("host", 3),
    ("guest", "medium"): ("named in episode titles", 2),
    ("guest", "low"): ("named in show notes", 1),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _contains(text: str | None, key: str) -> bool:
    return bool(text) and f" {key} " in f" {db.normalize_name(text)} "


def evidence(name: str, item: dict) -> tuple[str, str] | None:
    """(role, confidence) for an episode result, or None when the name isn't really in it."""
    key = db.normalize_name(name)
    if _contains(item.get("feedAuthor"), key):
        return "host", "medium"
    if _contains(item.get("title"), key):
        return "guest", "medium"
    if _contains(html_to_text(item.get("description") or ""), key):
        return "guest", "low"
    return None


def hosts_feed(name: str, feed: dict) -> bool:
    key = db.normalize_name(name)
    return _contains(feed.get("author"), key) or _contains(feed.get("ownerName"), key)


def _url_key(url: str) -> str:
    url = url.strip().lower()
    for prefix in ("https://", "http://"):
        url = url.removeprefix(prefix)
    return url.removeprefix("www.").rstrip("/")


def _date(timestamp) -> str | None:
    try:
        return datetime.fromtimestamp(int(timestamp), tz=timezone.utc).date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def people_to_search(conn: sqlite3.Connection, limit: int, refresh: bool = False) -> list[sqlite3.Row]:
    """People on your shows, the ones on the most shows first. Skips names already searched, and lone first names."""
    rows = conn.execute(
        """SELECT p.id, p.name, COUNT(DISTINCT e.show_id) AS shows, COUNT(DISTINCT a.episode_id) AS episodes
           FROM appearances a
           JOIN people p ON p.id = a.person_id
           JOIN episodes e ON e.id = a.episode_id JOIN shows s ON s.id = e.show_id
           WHERE s.subscribed = 1 AND a.confidence IN ('high', 'medium')
             AND (? OR p.id NOT IN (SELECT person_id FROM person_searches WHERE source = ?))
           GROUP BY p.id
           ORDER BY shows DESC, episodes DESC, p.name""",
        (int(refresh), SOURCE),
    ).fetchall()
    # A single name like "Brian" or "@jsnell" would match thousands of strangers.
    return [r for r in rows if len(name_parts(db.normalize_name(r["name"]))) >= 2][:limit]


class _Shows:
    """Finds or adds discovered shows, never touching shows you imported."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.mine_urls, self.mine_titles = set(), set()
        for r in conn.execute("SELECT feed_url, title FROM shows WHERE discovered_via IS NULL"):
            self.mine_urls.add(_url_key(r["feed_url"]))
            if r["title"]:
                self.mine_titles.add(r["title"].strip().lower())
        self.new = 0

    def get(self, feed_url: str | None, title: str | None, latest: str | None = None) -> int | None:
        feed_url, title = (feed_url or "").strip(), (title or "").strip() or None
        if not feed_url or _url_key(feed_url) in self.mine_urls or (title and title.lower() in self.mine_titles):
            return None
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO shows (feed_url, title, subscribed, discovered_via) VALUES (?, ?, 0, ?)",
            (feed_url, title, SOURCE),
        )
        self.new += cur.rowcount
        row = self.conn.execute("SELECT id, discovered_via FROM shows WHERE feed_url = ?", (feed_url,)).fetchone()
        if row["discovered_via"] is None:
            return None  # an imported show under a URL we didn't recognize
        if latest:
            self.conn.execute(
                "UPDATE shows SET latest_episode = MAX(COALESCE(latest_episode, ''), ?) WHERE id = ?", (latest, row["id"])
            )
        return row["id"]


def store_episodes(conn: sqlite3.Connection, shows: _Shows, person_id: int, name: str, items: list[dict]) -> int:
    """Save episode results that really name the person. Returns how many were kept."""
    kept = 0
    for item in items:
        found = evidence(name, item)
        guid = str(item.get("guid") or item.get("id") or "").strip()
        if not found or not guid:
            continue
        show_id = shows.get(item.get("feedUrl"), item.get("feedTitle"))
        if show_id is None:
            continue
        conn.execute(
            """INSERT OR IGNORE INTO episodes (show_id, guid, title, published, description, link, audio_url)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                show_id,
                guid,
                item.get("title"),
                _date(item.get("datePublished")),
                html_to_text(item.get("description") or ""),
                item.get("link"),
                item.get("enclosureUrl"),
            ),
        )
        episode_id = conn.execute(
            "SELECT id FROM episodes WHERE show_id = ? AND guid = ?", (show_id, guid)
        ).fetchone()["id"]
        role, confidence = found
        db.add_appearance(conn, episode_id, person_id, role, SOURCE, confidence)
        kept += 1
    return kept


def store_hosted(conn: sqlite3.Connection, shows: _Shows, person_id: int, name: str, feeds: list[dict]) -> int:
    """Save shows the person hosts, by the feed's author or owner. Returns how many."""
    kept = 0
    for feed in feeds:
        if feed.get("dead") or feed.get("duplicateOf") or not hosts_feed(name, feed):
            continue
        show_id = shows.get(feed.get("url"), feed.get("title"), _date(feed.get("newestItemPubdate")))
        if show_id is None:
            continue
        conn.execute(
            "INSERT OR IGNORE INTO show_hosts (show_id, person_id, source) VALUES (?, ?, ?)", (show_id, person_id, SOURCE)
        )
        kept += 1
    return kept


def discover(conn: sqlite3.Connection, client, people: list[sqlite3.Row], max_results: int = 100, log: Log = print) -> int:
    """Search for each person and save what's found. Saved after each person, so it can be stopped and rerun."""
    total_new = 0
    for i, p in enumerate(people, 1):
        try:
            items = client.search_by_person(p["name"], max_results=max_results)
            feeds = client.search_by_term(p["name"])
        except PodcastIndexError as e:
            log(f"  ! {p['name']}: {e}")
            continue
        shows = _Shows(conn)
        episodes = store_episodes(conn, shows, p["id"], p["name"], items)
        hosted = store_hosted(conn, shows, p["id"], p["name"], feeds)
        conn.execute(
            """INSERT OR REPLACE INTO person_searches (person_id, source, searched_at, results)
               VALUES (?, ?, ?, ?)""",
            (p["id"], SOURCE, _now(), episodes + hosted),
        )
        conn.commit()
        total_new += shows.new
        log(
            f"  {i}/{len(people)} {p['name']}: {episodes} of {len(items)} episodes really name them, "
            f"hosts {hosted} other shows, {shows.new} new shows"
        )
    return total_new


@dataclass
class Suggestion:
    title: str
    feed_urls: list[str]
    latest: str | None  # newest episode, when the directory reported it (shows found by feed search)
    latest_match: str | None = None  # newest episode that named one of your people
    people: dict[str, dict] = field(default_factory=dict)  # name -> {"episodes": n, "evidence": str, "strength": int}

    @property
    def strong(self) -> int:
        """People who host the show or are named in an episode title, not just the notes."""
        return sum(1 for p in self.people.values() if p["strength"] >= 2)

    @property
    def episodes(self) -> int:
        return sum(p["episodes"] for p in self.people.values())


def suggestions(conn: sqlite3.Connection, limit: int = 20, min_people: int = 1) -> list[Suggestion]:
    """Unsubscribed shows ranked by how many of your people appear on them, then how strongly, then how often.

    The same show often has several feed URLs in the directory, so shows are grouped by title.
    """
    rows = conn.execute(
        """SELECT s.id, COALESCE(s.title, s.feed_url) AS title, s.feed_url, p.name, a.role, a.confidence,
                  COUNT(DISTINCT a.episode_id) AS episodes, MAX(e.published) AS latest, s.latest_episode
           FROM shows s
           JOIN episodes e ON e.show_id = s.id
           JOIN appearances a ON a.episode_id = e.id
           JOIN people p ON p.id = a.person_id
           WHERE s.subscribed = 0 AND s.discovered_via IS NOT NULL
           GROUP BY s.id, p.id, a.role, a.confidence
           UNION ALL
           SELECT s.id, COALESCE(s.title, s.feed_url), s.feed_url, p.name, 'host', 'medium', 0, NULL, s.latest_episode
           FROM shows s
           JOIN show_hosts h ON h.show_id = s.id
           JOIN people p ON p.id = h.person_id
           WHERE s.subscribed = 0 AND s.discovered_via IS NOT NULL"""
    ).fetchall()
    shows: dict[str, Suggestion] = {}
    for r in rows:
        sug = shows.setdefault(r["title"].strip().lower(), Suggestion(r["title"], [], None))
        if r["feed_url"] not in sug.feed_urls:
            sug.feed_urls.append(r["feed_url"])
        if r["latest_episode"] and (sug.latest is None or r["latest_episode"] > sug.latest):
            sug.latest = r["latest_episode"]
        if r["latest"] and (sug.latest_match is None or r["latest"] > sug.latest_match):
            sug.latest_match = r["latest"]
        label, strength = EVIDENCE.get((r["role"], r["confidence"]), (r["role"], 0))
        entry = sug.people.setdefault(r["name"], {"episodes": 0, "evidence": "", "strength": -1, "by_feed": {}})
        # Duplicate feeds of one show carry the same episodes, so count the biggest feed rather than adding them up.
        entry["by_feed"][r["feed_url"]] = entry["by_feed"].get(r["feed_url"], 0) + r["episodes"]
        entry["episodes"] = max(entry["by_feed"].values())
        if strength > entry["strength"]:
            entry["strength"], entry["evidence"] = strength, label
    ranked = [s for s in shows.values() if len(s.people) >= min_people]
    ranked.sort(key=lambda s: (-len(s.people), -s.strong, -s.episodes, s.title.lower()))
    return ranked[:limit]
