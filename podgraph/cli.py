"""Command-line entry point: `podgraph <command>`."""

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from . import db, people, pipeline, reports

DEFAULT_DB = "data/podgraph.db"


def cmd_import(conn, args):
    n = pipeline.import_opml(conn, Path(args.opml).read_bytes())
    print(f"Imported {n} shows.")


def cmd_fetch(conn, args):
    pipeline.fetch_all(conn)


def cmd_extract(conn, args):
    per_show = None if args.all else args.per_show
    count, tokens = pipeline.estimate(conn, per_show)
    print(f"{count} episodes to process (roughly {tokens:,} input tokens; a rough guess).")
    if args.dry_run or count == 0:
        return
    from .extract import Extractor

    extractor = Extractor(model=args.model)
    done = pipeline.extract_all(conn, extractor, per_show=per_show, batch_size=args.batch_size)
    print(
        f"Processed {done} episodes. Tokens used: {extractor.input_tokens:,} in, "
        f"{extractor.output_tokens:,} out."
    )


def cmd_shows(conn, args):
    for r in reports.shows(conn):
        note = f"  [fetch error: {r['fetch_error']}]" if r["fetch_error"] else ""
        print(f"{r['id']:>4}  {r['title']}  ({r['episodes']} episodes, {r['processed']} processed, {r['people']} people){note}")


def cmd_guests(conn, args):
    show = reports.find_show(conn, args.show)
    if not show:
        sys.exit(f"No show matching {args.show!r}.")
    rows = reports.guests(conn, show["id"], args.min_confidence)
    print(f"Guests on {show['title']}:")
    for r in rows:
        print(f"* {r['name']} ({r['appearances']})")
    if not rows:
        print("  (none found yet; have you run `extract`?)")


def cmd_person(conn, args):
    rows = reports.person_episodes(conn, args.name)
    if not rows:
        sys.exit(f"No episodes found for {args.name!r}.")
    for r in rows:
        print(f"{r['published'] or '????-??-??'}  {r['show']} — {r['title']}  [{r['role']}, {r['source']}, {r['confidence']}]")


def cmd_connectors(conn, args):
    for r in reports.connectors(conn, args.limit):
        print(f"* {r['name']}: {r['shows']} shows, {r['episodes']} episodes — {r['show_titles']}")


def cmd_dupes(conn, args):
    candidates = people.find_candidates(conn)
    if not candidates:
        print("No likely duplicates found.")
        return
    if args.list:
        for c in candidates:
            print(f"* {c.keep.name} <- {c.merge.name}  ({c.reason})")
        print(f"{len(candidates)} suggested pairs.")
        return
    print(f"{len(candidates)} suggested pairs. Answers are saved as you go; [q] stops and keeps them.")
    counts = people.review(conn, candidates)
    print(f"\nMerged {counts['merged']}, not the same {counts['not_same']}, skipped {counts['skipped']}.")


def cmd_merge(conn, args):
    keep, merge = db.find_person_id(conn, args.keep), db.find_person_id(conn, args.merge)
    for name, pid in ((args.keep, keep), (args.merge, merge)):
        if pid is None:
            sys.exit(f"No person named {name!r}.")
    if keep == merge:
        sys.exit(f"{args.keep!r} and {args.merge!r} are already the same person.")
    people.merge_people(conn, keep, merge)
    print(f"Merged {args.merge!r} into {args.keep!r}.")


def cmd_discover(conn, args):
    from . import discover
    from .podcastindex import PodcastIndex, PodcastIndexError

    todo = discover.people_to_search(conn, args.limit, refresh=args.refresh)
    if not todo:
        print("Nobody left to search. Run `extract` to find more people, or use --refresh to search again.")
        return
    print(f"{len(todo)} people to search on Podcast Index, the ones on the most of your shows first:")
    if args.dry_run:
        for r in todo:
            print(f"* {r['name']} ({r['shows']} shows, {r['episodes']} episodes)")
        return
    try:
        client = PodcastIndex()
    except PodcastIndexError as e:
        sys.exit(str(e))
    new = discover.discover(conn, client, todo, max_results=args.max_results)
    print(f"Found {new} new shows. See them ranked with `podgraph suggest`.")


def cmd_suggest(conn, args):
    from . import discover

    rows = discover.suggestions(conn, limit=args.limit, min_people=args.min_people)
    if not rows:
        print("No suggestions yet. Run `podgraph discover` first.")
        return
    for i, s in enumerate(rows, 1):
        n = len(s.people)
        when = f"latest episode {s.latest}" if s.latest else f"newest match {s.latest_match or 'unknown'}"
        print(f"\n{i}. {s.title}  ({n} of your people, {when})")
        print(f"   {s.feed_urls[0]}" + (f"  (+{len(s.feed_urls) - 1} more feeds)" if len(s.feed_urls) > 1 else ""))
        for name, p in sorted(s.people.items(), key=lambda kv: (-kv[1]["strength"], -kv[1]["episodes"])):
            eps = f", {p['episodes']} episode{'s' if p['episodes'] != 1 else ''}" if p["episodes"] else ""
            print(f"   - {name}: {p['evidence']}{eps}")
    print("\nA name can belong to more than one person. Shows found through several of your people are the safest bets.")


def main(argv=None, env_file: str | Path = ".env"):
    # Settings and API keys from .env in the current folder. Variables already set in the shell win.
    load_dotenv(env_file, override=False)
    default_db = os.environ.get("PODGRAPH_DB") or DEFAULT_DB

    p = argparse.ArgumentParser(prog="podgraph", description="Map podcasts through their hosts and guests.")
    p.add_argument("--db", default=default_db, help=f"database file (default {default_db})")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("import", help="import subscriptions from an OPML file (Overcast: export OPML)")
    s.add_argument("opml")
    s.set_defaults(func=cmd_import)

    s = sub.add_parser("fetch", help="download episodes for every subscribed show")
    s.set_defaults(func=cmd_fetch)

    s = sub.add_parser("extract", help="use AI to find hosts and guests in show notes")
    s.add_argument("--per-show", type=int, default=25, help="newest N unprocessed episodes per show (default 25)")
    s.add_argument("--all", action="store_true", help="process every unprocessed episode")
    s.add_argument("--batch-size", type=int, default=20, help="episodes per AI request (default 20)")
    s.add_argument("--model", help="Claude model id (default: PODGRAPH_MODEL or claude-sonnet-5-5)")
    s.add_argument("--dry-run", action="store_true", help="only show how much would be sent")
    s.set_defaults(func=cmd_extract)

    s = sub.add_parser("shows", help="list your shows")
    s.set_defaults(func=cmd_shows)

    s = sub.add_parser("guests", help="list guests on a show")
    s.add_argument("show", help="part of the show's title")
    s.add_argument("--min-confidence", choices=["high", "medium", "low"], default="medium")
    s.set_defaults(func=cmd_guests)

    s = sub.add_parser("person", help="list every episode a person is on")
    s.add_argument("name")
    s.set_defaults(func=cmd_person)

    s = sub.add_parser("connectors", help="people who appear on more than one of your shows")
    s.add_argument("--limit", type=int, default=25)
    s.set_defaults(func=cmd_connectors)

    s = sub.add_parser("dupes", help="review people who look like duplicates, and merge them")
    s.add_argument("--list", action="store_true", help="only list the suggested pairs")
    s.set_defaults(func=cmd_dupes)

    s = sub.add_parser("merge", help="merge one person into another by name")
    s.add_argument("keep", help="the name to keep")
    s.add_argument("merge", help="the name to merge into it")
    s.set_defaults(func=cmd_merge)

    s = sub.add_parser("discover", help="search Podcast Index for other shows your people are on")
    s.add_argument("--limit", type=int, default=20, help="how many people to search (default 20)")
    s.add_argument("--max-results", type=int, default=100, help="episodes to fetch per person (default 100)")
    s.add_argument("--refresh", action="store_true", help="search people again even if already searched")
    s.add_argument("--dry-run", action="store_true", help="only list who would be searched")
    s.set_defaults(func=cmd_discover)

    s = sub.add_parser("suggest", help="rank shows found by `discover`")
    s.add_argument("--limit", type=int, default=20)
    s.add_argument("--min-people", type=int, default=1, help="only shows with at least this many of your people")
    s.set_defaults(func=cmd_suggest)

    args = p.parse_args(argv)
    conn = db.connect(args.db)
    try:
        args.func(conn, args)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
