"""Read-only questions you can ask the database."""

import sqlite3

from .db import find_person_id


def find_show(conn: sqlite3.Connection, query: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id, title FROM shows WHERE title LIKE ? ORDER BY subscribed DESC, length(title) LIMIT 1",
        (f"%{query}%",),
    ).fetchone()


def shows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT s.id, COALESCE(s.title, s.feed_url) AS title, s.fetch_error,
                  COUNT(DISTINCT e.id) AS episodes,
                  COUNT(DISTINCT CASE WHEN e.people_extracted_at IS NOT NULL THEN e.id END) AS processed,
                  COUNT(DISTINCT a.person_id) AS people
           FROM shows s
           LEFT JOIN episodes e ON e.show_id = s.id
           LEFT JOIN appearances a ON a.episode_id = e.id
           WHERE s.subscribed = 1
           GROUP BY s.id ORDER BY title COLLATE NOCASE"""
    ).fetchall()


def guests(conn: sqlite3.Connection, show_id: int, min_confidence: str = "medium") -> list[sqlite3.Row]:
    """Everyone who guested on a show, with how many episodes. Like the README's Talk Show list."""
    allowed = {"high": ("high",), "medium": ("high", "medium"), "low": ("high", "medium", "low")}[min_confidence]
    marks = ",".join("?" * len(allowed))
    return conn.execute(
        f"""SELECT p.name, COUNT(DISTINCT a.episode_id) AS appearances
            FROM appearances a
            JOIN people p ON p.id = a.person_id JOIN episodes e ON e.id = a.episode_id
            WHERE e.show_id = ? AND a.role IN ('guest', 'unknown') AND a.confidence IN ({marks})
              AND a.person_id NOT IN (
                  SELECT a2.person_id FROM appearances a2 JOIN episodes e2 ON e2.id = a2.episode_id
                  WHERE e2.show_id = ? AND a2.role = 'host')
            GROUP BY p.id ORDER BY p.name COLLATE NOCASE""",
        (show_id, *allowed, show_id),
    ).fetchall()


def person_episodes(conn: sqlite3.Connection, name: str) -> list[sqlite3.Row]:
    """Every episode a person is on, newest first. The seed of person tracking."""
    return conn.execute(
        """SELECT e.published, COALESCE(s.title, s.feed_url) AS show, e.title, e.link,
                  a.role, a.source, a.confidence
           FROM appearances a
           JOIN people p ON p.id = a.person_id
           JOIN episodes e ON e.id = a.episode_id JOIN shows s ON s.id = e.show_id
           WHERE p.id = ?
           ORDER BY e.published DESC""",
        (find_person_id(conn, name),),
    ).fetchall()


def connectors(conn: sqlite3.Connection, limit: int = 25) -> list[sqlite3.Row]:
    """People who appear on more than one of your shows: the edges of the graph."""
    return conn.execute(
        """SELECT p.name, COUNT(DISTINCT e.show_id) AS shows, COUNT(DISTINCT a.episode_id) AS episodes,
                  GROUP_CONCAT(DISTINCT COALESCE(s.title, s.feed_url)) AS show_titles
           FROM appearances a
           JOIN people p ON p.id = a.person_id
           JOIN episodes e ON e.id = a.episode_id JOIN shows s ON s.id = e.show_id
           WHERE a.confidence IN ('high', 'medium') AND s.subscribed = 1
           GROUP BY p.id HAVING shows > 1
           ORDER BY shows DESC, episodes DESC LIMIT ?""",
        (limit,),
    ).fetchall()
