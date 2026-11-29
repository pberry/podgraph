import pytest

from podgraph import cli, db, people, reports


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def add_show(conn, title):
    return db.upsert_show(conn, f"https://example.com/{title}.xml", title)


def add_episode(conn, show_id, guid):
    conn.execute("INSERT INTO episodes (show_id, guid, title) VALUES (?, ?, ?)", (show_id, guid, guid))
    return conn.execute("SELECT id FROM episodes WHERE show_id = ? AND guid = ?", (show_id, guid)).fetchone()["id"]


def appear(conn, show_id, guid, name, role="guest", source="ai", confidence="high"):
    ep = add_episode(conn, show_id, guid)
    pid = db.upsert_person(conn, name)
    db.add_appearance(conn, ep, pid, role, source, confidence)
    conn.commit()
    return pid


def pairs(conn):
    return {(c.keep.name, c.merge.name) for c in people.find_candidates(conn)}


@pytest.mark.parametrize(
    "a, b, expected",
    [
        ("ben", "benedict", True),  # short form
        ("jess", "jessica", True),
        ("dave", "david", True),  # nickname
        ("bill", "william", True),
        ("jo", "john", False),  # too short to count as a short form
        ("andrew", "simon", False),
    ],
)
def test_first_names_match(a, b, expected):
    assert people.first_names_match(a, b) is expected


def test_name_parts_drops_titles_and_suffixes():
    assert people.name_parts(db.normalize_name("Dr. Cat Hicks")) == ["cat", "hicks"]
    assert people.name_parts(db.normalize_name("Ed Ongweso Jr.")) == ["ed", "ongweso"]


def test_suggests_variants_of_full_names(conn):
    a, b = add_show(conn, "A"), add_show(conn, "B")
    appear(conn, a, "1", "Ben Evans")
    appear(conn, b, "2", "Benedict Evans")
    appear(conn, a, "3", "Dr. Cat Hicks")
    appear(conn, b, "4", "Cat Hicks")
    appear(conn, a, "5", "Emily M. Bender")
    appear(conn, a, "6", "Emily Bender")
    appear(conn, a, "7", "Brené Brown")
    appear(conn, a, "8", "Andrew Brown")
    appear(conn, a, "9", "Emily Q. Bender")
    found = pairs(conn)
    assert ("Benedict Evans", "Ben Evans") in found
    assert {("Dr. Cat Hicks", "Cat Hicks"), ("Cat Hicks", "Dr. Cat Hicks")} & found
    assert ("Emily M. Bender", "Emily Bender") in found
    assert not any("Brown" in k and "Brown" in m for k, m in found)  # different first names
    assert ("Emily M. Bender", "Emily Q. Bender") not in found  # middle initials disagree


def test_single_names_only_match_on_a_shared_show(conn):
    ride, other = add_show(conn, "Ride"), add_show(conn, "Other")
    appear(conn, ride, "1", "Brian")
    appear(conn, ride, "2", "Brian McCullough", role="host")
    appear(conn, other, "3", "Brian Eno")
    appear(conn, ride, "4", "Lopp")
    appear(conn, ride, "5", "Michael Lopp")
    found = pairs(conn)
    assert ("Brian McCullough", "Brian") in found
    assert ("Brian Eno", "Brian") not in found
    assert ("Michael Lopp", "Lopp") in found


def test_shared_show_pairs_come_first(conn):
    a, b = add_show(conn, "A"), add_show(conn, "B")
    appear(conn, a, "1", "Jess Kerr")
    appear(conn, b, "2", "Jessica Kerr")
    appear(conn, a, "3", "Nick Means")
    appear(conn, a, "4", "Nickolas Means")
    first = people.find_candidates(conn)[0]
    assert {first.keep.name, first.merge.name} == {"Nick Means", "Nickolas Means"}


def test_merge_moves_appearances_and_keeps_an_alias(conn):
    a, b = add_show(conn, "A"), add_show(conn, "B")
    ben = appear(conn, a, "1", "Ben Evans")
    benedict = appear(conn, b, "2", "Benedict Evans")
    people.merge_people(conn, benedict, ben)

    assert conn.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 1
    rows = reports.person_episodes(conn, "Ben Evans")  # the old name still works
    assert sorted(r["show"] for r in rows) == ["A", "B"]
    # A later extract that says "Ben Evans" lands on the kept person.
    assert db.upsert_person(conn, "Ben Evans") == benedict
    assert [r["name"] for r in reports.connectors(conn)] == ["Benedict Evans"]


def test_merge_keeps_the_better_appearance(conn):
    a = add_show(conn, "A")
    ep = add_episode(conn, a, "1")
    keep = db.upsert_person(conn, "Cameron Casher")
    lose = db.upsert_person(conn, "Cam Casher")
    db.add_appearance(conn, ep, keep, "guest", "ai", "low")
    db.add_appearance(conn, ep, lose, "guest", "feed_tag", "high")
    people.merge_people(conn, keep, lose)
    row = conn.execute("SELECT person_id, source, confidence FROM appearances").fetchall()
    assert [tuple(r) for r in row] == [(keep, "feed_tag", "high")]


def test_merging_twice_carries_aliases_along(conn):
    a = add_show(conn, "A")
    dave = appear(conn, a, "1", "Dave Baszucki")
    david = appear(conn, a, "2", "David Baszucki")
    dr = appear(conn, a, "3", "Dr. David Baszucki")
    people.merge_people(conn, david, dave)
    people.merge_people(conn, dr, david)
    assert db.find_person_id(conn, "Dave Baszucki") == dr
    assert db.find_person_id(conn, "David Baszucki") == dr


def test_review_saves_answers(conn):
    a = add_show(conn, "A")
    appear(conn, a, "1", "Ben Evans")
    appear(conn, a, "2", "Benedict Evans")
    appear(conn, a, "3", "Chris Ford")
    appear(conn, a, "4", "Christa Ford")
    out = []

    def ask(_prompt):
        return "n" if "Ford" in out[-1] else "y"  # out[-1] is the "merge:" line of this pair

    counts = people.review(conn, people.find_candidates(conn), ask=ask, say=out.append)
    assert counts == {"merged": 1, "not_same": 1, "skipped": 0}
    assert db.find_person_id(conn, "Ben Evans") == db.find_person_id(conn, "Benedict Evans")
    assert pairs(conn) == set()  # "not the same" isn't asked again


def test_review_reverse_and_quit(conn):
    a = add_show(conn, "A")
    appear(conn, a, "1", "Dave Baszucki")
    appear(conn, a, "2", "David Baszucki")
    appear(conn, a, "3", "Jess Kerr")
    appear(conn, a, "4", "Jessica Kerr")
    answers = iter(["?", "r", "q"])  # an unknown answer is asked again
    people.review(conn, people.find_candidates(conn), ask=lambda _: next(answers), say=lambda _: None)
    names = {r["name"] for r in conn.execute("SELECT name FROM people")}
    assert "Dave Baszucki" in names and "David Baszucki" not in names
    assert {"Jess Kerr", "Jessica Kerr"} <= names  # quit before this pair


def test_cli_merge_and_list(conn, tmp_path, capsys):
    a = add_show(conn, "A")
    appear(conn, a, "1", "Rands")
    appear(conn, a, "2", "Michael Lopp")
    appear(conn, a, "3", "Jess Kerr")
    appear(conn, a, "4", "Jessica Kerr")
    path = str(tmp_path / "t.db")
    cli.main(["--db", path, "merge", "Michael Lopp", "Rands"])
    cli.main(["--db", path, "dupes", "--list"])
    out = capsys.readouterr().out
    assert "Merged 'Rands' into 'Michael Lopp'." in out
    assert "Jessica Kerr <- Jess Kerr" in out
    with pytest.raises(SystemExit):
        cli.main(["--db", path, "merge", "Michael Lopp", "Rands"])  # already merged
