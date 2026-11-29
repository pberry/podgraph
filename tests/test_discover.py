import hashlib
from types import SimpleNamespace

import pytest

from podgraph import cli, db, discover, people, reports
from podgraph.podcastindex import PodcastIndex, PodcastIndexError


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def item(feed, title, guid, author="Someone Else", description="", published=1700000000):
    return {
        "feedUrl": f"https://feeds.example.com/{feed}",
        "feedTitle": feed.title(),
        "feedAuthor": author,
        "title": title,
        "guid": guid,
        "description": description,
        "datePublished": published,
        "link": f"https://example.com/{guid}",
        "enclosureUrl": f"https://example.com/{guid}.mp3",
    }


def feed(slug, author, newest=1790000000, **extra):
    return {
        "url": f"https://feeds.example.com/{slug}",
        "title": slug.title(),
        "author": author,
        "ownerName": "",
        "newestItemPubdate": newest,
        "dead": 0,
        "duplicateOf": None,
        **extra,
    }


class FakeIndex:
    def __init__(self, results, feeds=None):
        self.results = results
        self.feeds = feeds or {}
        self.searched = []

    def search_by_person(self, name, max_results=100):
        self.searched.append(name)
        if name not in self.results:
            raise PodcastIndexError("boom")
        return self.results[name]

    def search_by_term(self, name, max_results=40):
        return self.feeds.get(name, [])


def on_my_show(conn, show_title, guid, name, role="guest", confidence="high"):
    show = db.upsert_show(conn, f"https://mine.example.com/{show_title}.xml", show_title)
    conn.execute("INSERT OR IGNORE INTO episodes (show_id, guid, title) VALUES (?, ?, ?)", (show, guid, guid))
    ep = conn.execute("SELECT id FROM episodes WHERE show_id = ? AND guid = ?", (show, guid)).fetchone()["id"]
    pid = db.upsert_person(conn, name)
    db.add_appearance(conn, ep, pid, role, "ai", confidence)
    conn.commit()
    return pid


@pytest.mark.parametrize(
    "fields, expected",
    [
        ({"feedAuthor": "Jason Snell"}, ("host", "medium")),
        ({"feedAuthor": "Jason Snell & Myke Hurley"}, ("host", "medium")),
        ({"title": "Ep 4: with Jason Snell"}, ("guest", "medium")),
        ({"description": "<p>Our guest is <b>Jason Snell</b>.</p>"}, ("guest", "low")),
        ({"title": "Jason Snellgrove talks"}, None),  # whole words only
        ({"title": "Jason Gelios on real estate", "feedAuthor": "Jason Gelios"}, None),  # the loose search's other Jasons
        ({}, None),
    ],
)
def test_evidence(fields, expected):
    assert discover.evidence("Jason Snell", fields) == expected


def test_people_to_search_skips_lone_names_and_searched_people(conn):
    on_my_show(conn, "A", "1", "Jason Snell")
    on_my_show(conn, "B", "2", "Jason Snell")
    on_my_show(conn, "A", "3", "John Siracusa")
    on_my_show(conn, "A", "4", "Brian")
    on_my_show(conn, "A", "5", "Low Guess", confidence="low")
    assert [r["name"] for r in discover.people_to_search(conn, 10)] == ["Jason Snell", "John Siracusa"]
    assert [r["name"] for r in discover.people_to_search(conn, 1)] == ["Jason Snell"]

    discover.discover(conn, FakeIndex({"Jason Snell": []}), discover.people_to_search(conn, 1), log=lambda _: None)
    assert [r["name"] for r in discover.people_to_search(conn, 10)] == ["John Siracusa"]
    assert len(discover.people_to_search(conn, 10, refresh=True)) == 2


def test_discover_stores_other_shows_and_skips_mine(conn):
    on_my_show(conn, "Mine", "1", "Jason Snell")
    on_my_show(conn, "Mine", "2", "John Siracusa")
    index = FakeIndex(
        {
            "Jason Snell": [
                item("upgrade", "Upgrade 500", "u1", author="Jason Snell"),
                item("rebound", "The Rebound with Jason Snell", "r1"),
                item("realestate", "Jason Gelios talks houses", "j1", author="Jason Gelios"),  # not him: dropped
                # My own show, listed under a different feed URL: skipped by title.
                {**item("mine-mirror", "x", "m1"), "feedTitle": "Mine"},
            ],
            "John Siracusa": [
                item("rebound", "Rebound 2", "r2", description="Guest John Siracusa joins."),
                item("bankonit", "Fintech chat", "b1", author="John Siracusa"),
            ],
        }
    )
    todo = discover.people_to_search(conn, 10)
    new = discover.discover(conn, index, todo, log=lambda _: None)
    assert new == 3
    assert {r["title"] for r in conn.execute("SELECT title FROM shows WHERE discovered_via = 'podcastindex'")} == {
        "Upgrade", "Rebound", "Bankonit",
    }
    # Discovered shows are never fetched or sent to the AI.
    assert conn.execute("SELECT COUNT(*) FROM shows WHERE subscribed = 1").fetchone()[0] == 1

    ranked = discover.suggestions(conn)
    assert ranked[0].title == "Rebound"  # two of my people
    assert (ranked[0].latest, ranked[0].latest_match) == (None, "2023-11-14")  # only a match date is known
    assert set(ranked[0].people) == {"Jason Snell", "John Siracusa"}
    assert ranked[0].people["John Siracusa"]["evidence"] == "named in show notes"
    assert [s.title for s in discover.suggestions(conn, min_people=2)] == ["Rebound"]

    # A person's page now includes shows beyond yours, but connectors still means your shows.
    assert {r["show"] for r in reports.person_episodes(conn, "Jason Snell")} == {"Mine", "Upgrade", "Rebound"}
    assert reports.connectors(conn) == []


def test_rerun_doesnt_duplicate(conn):
    on_my_show(conn, "Mine", "1", "Jason Snell")
    index = FakeIndex({"Jason Snell": [item("upgrade", "Upgrade 500", "u1", author="Jason Snell")]})
    for _ in range(2):
        discover.discover(conn, index, discover.people_to_search(conn, 10, refresh=True), log=lambda _: None)
    assert conn.execute("SELECT COUNT(*) FROM episodes e JOIN shows s ON s.id = e.show_id WHERE s.subscribed = 0").fetchone()[0] == 1
    assert discover.suggestions(conn)[0].people["Jason Snell"]["episodes"] == 1


def test_a_failed_search_is_retried_next_time(conn):
    on_my_show(conn, "Mine", "1", "Jason Snell")
    logs = []
    discover.discover(conn, FakeIndex({}), discover.people_to_search(conn, 10), log=logs.append)
    assert "boom" in logs[0]
    assert [r["name"] for r in discover.people_to_search(conn, 10)] == ["Jason Snell"]


def test_merge_works_after_a_search(conn):
    ben = on_my_show(conn, "Mine", "1", "Ben Evans")
    benedict = on_my_show(conn, "Mine", "2", "Benedict Evans")
    index = FakeIndex({"Ben Evans": [], "Benedict Evans": []}, feeds={"Ben Evans": [feed("stratechery", "Ben Evans")]})
    discover.discover(conn, index, discover.people_to_search(conn, 10), log=lambda _: None)
    people.merge_people(conn, benedict, ben)  # searches and hosted shows must not block deleting the merged row
    assert [r[0] for r in conn.execute("SELECT person_id FROM person_searches")] == [benedict]
    assert [r[0] for r in conn.execute("SELECT person_id FROM show_hosts")] == [benedict]


def test_old_database_gets_new_column(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE shows (id INTEGER PRIMARY KEY, feed_url TEXT NOT NULL UNIQUE, title TEXT, subscribed INTEGER NOT NULL DEFAULT 1)")
    old.execute("INSERT INTO shows (feed_url, title) VALUES ('https://x', 'X')")
    old.commit()
    old.close()
    conn = db.connect(path)
    row = conn.execute("SELECT title, discovered_via FROM shows").fetchone()
    assert (row["title"], row["discovered_via"]) == ("X", None)


def test_podcastindex_signs_requests():
    sent = {}

    class Session:
        def get(self, url, params, headers, timeout):
            sent.update(url=url, params=params, headers=headers)
            return SimpleNamespace(status_code=200, json=lambda: {"status": "true", "items": [{"title": "x"}]})

    client = PodcastIndex("key", "secret", session=Session(), clock=lambda: 1700000000)
    assert client.search_by_person("Jason Snell", max_results=5) == [{"title": "x"}]
    assert sent["url"].endswith("/search/byperson")
    assert sent["params"] == {"q": "Jason Snell", "max": 5}
    assert sent["headers"]["X-Auth-Date"] == "1700000000"
    assert sent["headers"]["Authorization"] == hashlib.sha1(b"keysecret1700000000").hexdigest()


def test_podcastindex_errors(monkeypatch):
    monkeypatch.delenv("PODCASTINDEX_API_KEY", raising=False)
    monkeypatch.delenv("PODCASTINDEX_API_SECRET", raising=False)
    with pytest.raises(PodcastIndexError, match="PODCASTINDEX_API_KEY"):
        PodcastIndex()

    class Session:
        def get(self, *a, **k):
            return SimpleNamespace(status_code=401, json=lambda: {})

    with pytest.raises(PodcastIndexError, match="rejected"):
        PodcastIndex("k", "s", session=Session()).search_by_person("x")


def test_cli_dry_run_and_suggest(conn, tmp_path, capsys):
    on_my_show(conn, "Mine", "1", "Jason Snell")
    path = str(tmp_path / "t.db")
    cli.main(["--db", path, "discover", "--dry-run"], env_file=tmp_path / "none")
    cli.main(["--db", path, "suggest"], env_file=tmp_path / "none")
    out = capsys.readouterr().out
    assert "* Jason Snell (1 shows, 1 episodes)" in out
    assert "No suggestions yet" in out


def test_hosted_shows_come_from_feed_search(conn):
    on_my_show(conn, "Mine", "1", "Jason Snell")
    on_my_show(conn, "Mine", "2", "John Siracusa")
    index = FakeIndex(
        {"Jason Snell": [], "John Siracusa": []},
        feeds={
            "Jason Snell": [
                feed("robot", "John Siracusa and Jason Snell"),
                feed("incomparable", "Jason Snell", newest=1795798800),
                feed("papers", "Jason Frank, Linda Snell"),  # not him
                feed("oldone", "Jason Snell", dead=1),  # dead feed
            ],
            "John Siracusa": [feed("robot", "John Siracusa and Jason Snell")],
        },
    )
    discover.discover(conn, index, discover.people_to_search(conn, 10), log=lambda _: None)
    ranked = discover.suggestions(conn)
    assert [s.title for s in ranked] == ["Robot", "Incomparable"]
    assert ranked[0].people["Jason Snell"] == {**ranked[0].people["Jason Snell"], "evidence": "host", "episodes": 0}
    assert ranked[1].latest == "2026-11-27"


def test_duplicate_feeds_are_one_suggestion(conn):
    on_my_show(conn, "Mine", "1", "Kent Beck")
    a = item("se-radio", "SE Radio: Kent Beck", "k1")
    b = {**a, "feedUrl": "https://feeds.example.com/se-radio-mirror"}  # same show and episode, other feed
    discover.discover(conn, FakeIndex({"Kent Beck": [a, b]}), discover.people_to_search(conn, 10), log=lambda _: None)
    [only] = discover.suggestions(conn)
    assert len(only.feed_urls) == 2
    assert only.people["Kent Beck"]["episodes"] == 1
