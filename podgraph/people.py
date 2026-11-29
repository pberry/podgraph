"""Find and merge duplicate people.

Show notes name the same person in different ways ("Ben Evans" and
"Benedict Evans", "Dr. Cat Hicks", or just "Brian"). This module suggests
likely pairs with simple rules, and a person decides. No AI is used.
"""

import sqlite3
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass

from . import db

TITLES = {"dr", "prof", "professor", "mr", "mrs", "ms", "mx", "sir", "dame", "rev"}
SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "phd", "md", "esq"}

# Short forms that aren't simple prefixes of the full name.
NICKNAME_GROUPS = [
    {"david", "dave"},
    {"william", "bill", "will", "billy"},
    {"robert", "bob", "rob", "bobby"},
    {"richard", "rick", "dick", "rich"},
    {"michael", "mike", "mick"},
    {"james", "jim", "jimmy", "jamie"},
    {"joseph", "joe", "joey"},
    {"thomas", "tom", "tommy"},
    {"elizabeth", "liz", "beth", "betsy", "lizzie"},
    {"katherine", "catherine", "kathryn", "kate", "katie", "kathy", "cathy", "cat"},
    {"margaret", "maggie", "meg", "peggy"},
    {"steven", "stephen", "steve"},
    {"anthony", "tony"},
    {"charles", "charlie", "chuck"},
    {"edward", "ed", "eddie", "ted"},
    {"john", "jon", "jack", "johnny"},
    {"jonathan", "jon"},
    {"andrew", "andy", "drew"},
    {"alexander", "alexandra", "alex", "sasha"},
    {"daniel", "dan", "danny"},
    {"matthew", "matt"},
    {"christopher", "chris"},
    {"christine", "christina", "chris", "tina"},
    {"nicholas", "nickolas", "nick"},
    {"gregory", "greg"},
    {"jennifer", "jen", "jenny"},
    {"rebecca", "becky", "becca"},
    {"samuel", "samantha", "sam"},
    {"benjamin", "benedict", "ben"},
    {"patrick", "pat"},
    {"patricia", "pat", "patty", "trish"},
    {"timothy", "tim"},
    {"kenneth", "ken"},
    {"lawrence", "larry"},
    {"susan", "sue", "suzy"},
    {"deborah", "debbie", "deb"},
]
_NICKNAMES: dict[str, set[str]] = defaultdict(set)
for _group in NICKNAME_GROUPS:
    for _name in _group:
        _NICKNAMES[_name] |= _group


def name_parts(normalized: str) -> list[str]:
    """Words of a normalized name without titles and suffixes like Dr. or Jr."""
    words = [w.strip("'-") for w in normalized.split()]
    words = [w for w in words if w]
    while words and words[0] in TITLES:
        words = words[1:]
    while words and words[-1] in SUFFIXES:
        words = words[:-1]
    return words


def first_names_match(a: str, b: str) -> bool:
    """Same first name, a short form of it ("Jess", "Jessica"), or a known nickname."""
    if a == b:
        return True
    short, long = sorted((a, b), key=len)
    if len(short) >= 3 and long.startswith(short):
        return True
    return b in _NICKNAMES.get(a, set())


def _middles_conflict(a: list[str], b: list[str]) -> bool:
    """True when both names have middle names or initials that disagree."""
    ma, mb = a[1:-1], b[1:-1]
    if not ma or not mb:
        return False
    return ma[0][0] != mb[0][0]


@dataclass
class Person:
    id: int
    name: str
    parts: list[str]
    shows: set[int]
    episodes: int


@dataclass
class Candidate:
    keep: Person
    merge: Person
    reason: str
    shared_shows: set[int]


def _load_people(conn: sqlite3.Connection) -> dict[int, Person]:
    people = {
        r["id"]: Person(r["id"], r["name"], name_parts(r["normalized_name"]), set(), 0)
        for r in conn.execute("SELECT id, name, normalized_name FROM people")
    }
    for r in conn.execute(
        """SELECT a.person_id, e.show_id, COUNT(DISTINCT a.episode_id) AS n
           FROM appearances a JOIN episodes e ON e.id = a.episode_id
           GROUP BY a.person_id, e.show_id"""
    ):
        p = people.get(r["person_id"])
        if p:
            p.shows.add(r["show_id"])
            p.episodes += r["n"]
    return people


def _not_same(conn: sqlite3.Connection) -> set[tuple[int, int]]:
    return {(r["person_a"], r["person_b"]) for r in conn.execute("SELECT person_a, person_b FROM not_same_people")}


def _pick_keeper(a: Person, b: Person) -> tuple[Person, Person]:
    """Keep the fuller name: more words, then a longer first name, then more episodes."""

    def score(p: Person):
        return (len(p.parts), len(p.parts[0]) if p.parts else 0, p.episodes, -p.id)

    return (a, b) if score(a) >= score(b) else (b, a)


def _reason(a: Person, b: Person) -> str | None:
    """Why two people might be the same, or None if they don't look alike."""
    pa, pb = a.parts, b.parts
    if not pa or not pb:
        return None
    if len(pa) >= 2 and len(pb) >= 2:
        if pa[-1] != pb[-1] or _middles_conflict(pa, pb) or not first_names_match(pa[0], pb[0]):
            return None
        if pa[0] == pb[0]:
            return "same name apart from a title, suffix or middle name"
        return f'same surname, and "{pa[0].title()}" / "{pb[0].title()}" can be the same first name'
    if len(pa) == 1 and len(pb) == 1:
        return None
    single, full = (pa, pb) if len(pa) == 1 else (pb, pa)
    if first_names_match(single[0], full[0]):
        return "first name only, on a show they share"
    if single[0] == full[-1]:
        return "surname only, on a show they share"
    return None


def find_candidates(conn: sqlite3.Connection) -> list[Candidate]:
    """Likely duplicate pairs, the ones sharing a show first."""
    people = _load_people(conn)
    rejected = _not_same(conn)
    full_by_last: dict[str, list[Person]] = defaultdict(list)
    full_by_word: dict[str, list[Person]] = defaultdict(list)
    singles: list[Person] = []
    for p in people.values():
        if len(p.parts) >= 2:
            full_by_last[p.parts[-1]].append(p)
            full_by_word[p.parts[0]].append(p)
            full_by_word[p.parts[-1]].append(p)
        elif p.parts:
            singles.append(p)

    pairs: list[tuple[Person, Person]] = []
    for group in full_by_last.values():
        pairs += [(a, b) for i, a in enumerate(group) for b in group[i + 1 :]]
    for s in singles:
        word = s.parts[0]
        others = {o.id: o for o in full_by_word[word]}
        # Short forms and nicknames of a first name, such as "Will" for "William".
        for first, group in full_by_word.items():
            if first != word and first_names_match(word, first):
                others.update({o.id: o for o in group if o.parts[0] == first})
        # A lone name is only a candidate on a show the two have in common.
        pairs += [(s, o) for o in others.values() if s.shows & o.shows]

    found: list[Candidate] = []
    seen: set[tuple[int, int]] = set()
    for a, b in pairs:
        key = (min(a.id, b.id), max(a.id, b.id))
        if key in seen or key in rejected:
            continue
        seen.add(key)
        reason = _reason(a, b)
        if reason:
            keep, merge = _pick_keeper(a, b)
            found.append(Candidate(keep, merge, reason, a.shows & b.shows))
    found.sort(key=lambda c: (-len(c.shared_shows), -(c.keep.episodes + c.merge.episodes), c.keep.name.lower()))
    return found


def merge_people(conn: sqlite3.Connection, keep_id: int, merge_id: int) -> None:
    """Fold merge_id into keep_id: move appearances, remember the old name as an alias."""
    if keep_id == merge_id:
        raise ValueError("can't merge a person into themselves")
    lost = conn.execute("SELECT normalized_name, href FROM people WHERE id = ?", (merge_id,)).fetchone()
    if lost is None or conn.execute("SELECT 1 FROM people WHERE id = ?", (keep_id,)).fetchone() is None:
        raise ValueError("person not found")
    for a in conn.execute(
        "SELECT episode_id, role, source, confidence FROM appearances WHERE person_id = ?", (merge_id,)
    ).fetchall():
        db.add_appearance(conn, a["episode_id"], keep_id, a["role"], a["source"], a["confidence"])
    conn.execute("DELETE FROM appearances WHERE person_id = ?", (merge_id,))
    conn.execute("UPDATE people SET href = COALESCE(href, ?) WHERE id = ?", (lost["href"], keep_id))
    conn.execute("UPDATE person_aliases SET person_id = ? WHERE person_id = ?", (keep_id, merge_id))
    for r in conn.execute(
        "SELECT person_a, person_b FROM not_same_people WHERE ? IN (person_a, person_b)", (merge_id,)
    ).fetchall():
        other = r["person_b"] if r["person_a"] == merge_id else r["person_a"]
        if other != keep_id:
            mark_not_same(conn, keep_id, other, commit=False)
    conn.execute("DELETE FROM not_same_people WHERE ? IN (person_a, person_b)", (merge_id,))
    conn.execute(
        "INSERT OR IGNORE INTO show_hosts (show_id, person_id, source) SELECT show_id, ?, source FROM show_hosts WHERE person_id = ?",
        (keep_id, merge_id),
    )
    conn.execute("DELETE FROM show_hosts WHERE person_id = ?", (merge_id,))
    # Keep the kept person's own search history; drop the merged one's (a new name may find more).
    conn.execute("DELETE FROM person_searches WHERE person_id = ?", (merge_id,))
    conn.execute("DELETE FROM people WHERE id = ?", (merge_id,))
    conn.execute(
        "INSERT OR REPLACE INTO person_aliases (normalized_name, person_id) VALUES (?, ?)",
        (lost["normalized_name"], keep_id),
    )
    conn.commit()


def mark_not_same(conn: sqlite3.Connection, a: int, b: int, commit: bool = True) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO not_same_people (person_a, person_b) VALUES (?, ?)", (min(a, b), max(a, b))
    )
    if commit:
        conn.commit()


def describe(conn: sqlite3.Connection, p: Person) -> str:
    titles = [
        r["t"]
        for r in conn.execute(
            f"SELECT COALESCE(title, feed_url) AS t FROM shows WHERE id IN ({','.join('?' * len(p.shows))}) ORDER BY t",
            tuple(p.shows),
        )
    ] if p.shows else []
    shows = ", ".join(titles) or "no shows"
    return f"{p.name}  ({shows}; {p.episodes} episode{'s' if p.episodes != 1 else ''})"


def review(
    conn: sqlite3.Connection,
    candidates: list[Candidate],
    ask: Callable[[str], str] = input,
    say: Callable[[str], None] = print,
) -> dict[str, int]:
    """Ask about each pair. Merges and "not the same" answers are saved as you go."""
    counts = {"merged": 0, "not_same": 0, "skipped": 0}
    gone: set[int] = set()
    for i, c in enumerate(candidates, 1):
        if c.keep.id in gone or c.merge.id in gone:
            continue  # one of them was merged away earlier in this session
        say(f"\n{i}/{len(candidates)}  {c.reason}")
        say(f"  keep:  {describe(conn, c.keep)}")
        say(f"  merge: {describe(conn, c.merge)}")
        while True:
            try:
                answer = ask(f'Same person? [y]es / [r]everse, keep "{c.merge.name}" / [n]o / [s]kip / [q]uit: ')
            except EOFError:
                answer = "q"
            answer = answer.strip().lower()[:1]
            if answer in ("y", "r", "n", "s", "q"):
                break
        if answer == "q":
            break
        if answer == "s":
            counts["skipped"] += 1
        elif answer == "n":
            mark_not_same(conn, c.keep.id, c.merge.id)
            counts["not_same"] += 1
        else:
            keep, merge = (c.keep, c.merge) if answer == "y" else (c.merge, c.keep)
            merge_people(conn, keep.id, merge.id)
            gone.add(merge.id)
            counts["merged"] += 1
            say(f"  merged into {keep.name}")
    return counts
