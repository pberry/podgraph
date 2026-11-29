import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from podgraph import db, feeds, pipeline, reports
from podgraph.extract import Extractor
from podgraph.opml import parse_opml

FIX = Path(__file__).parent / "fixtures"


def fake_fetcher(url, etag=None, last_modified=None):
    name = url.rsplit("/", 1)[-1]
    return feeds.FetchResult(200, (FIX / name).read_bytes(), '"abc"', None)


class FakeMessages:
    """Stands in for client.beta.messages; answers like the real API would."""

    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        prompt = kwargs["messages"][0]["content"]
        episodes = []
        for line in prompt.splitlines():
            if line.startswith("<episode id="):
                eid = int(line.split('"')[1])
                episodes.append(
                    {
                        "episode_id": eid,
                        "people": [
                            {"name": "Bob", "role": "host", "confidence": "high"},
                            {"name": "Will Larson", "role": "guest", "confidence": "high"},
                        ],
                    }
                )
        episodes.append({"episode_id": 9999, "people": [{"name": "Ghost", "role": "guest", "confidence": "high"}]})
        text = json.dumps({"episodes": episodes})
        return SimpleNamespace(
            stop_reason="end_turn",
            content=[SimpleNamespace(type="text", text=text)],
            usage=SimpleNamespace(input_tokens=100, output_tokens=50, cache_read_input_tokens=0),
        )


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def test_opml_takes_only_feeds_and_dedupes():
    subs = parse_opml((FIX / "overcast.opml").read_bytes())
    assert [s.feed_url for s in subs] == ["https://example.com/tagged.xml", "https://example.com/untagged.xml"]


def test_parse_feed_reads_person_tags():
    parsed = feeds.parse_feed((FIX / "tagged.xml").read_bytes())
    assert [p.name for p in parsed.channel_people] == ["Jane Host"]
    ep2 = next(e for e in parsed.episodes if e.guid == "tagged-2")
    assert [(p.name, p.role) for p in ep2.people] == [("Will Larson", "guest")]
    assert ep2.published == "2026-11-03"
    assert ep2.audio_url == "https://example.com/tagged/2.mp3"
    assert "<p>" not in ep2.description


def test_full_milestone_one(conn):
    pipeline.import_opml(conn, (FIX / "overcast.opml").read_bytes())
    pipeline.fetch_all(conn, log=lambda _: None, fetcher=fake_fetcher)

    # Tagged episode 2 needs no AI; tagged episode 1 and the untagged episode do.
    count, _ = pipeline.estimate(conn, per_show=None)
    assert count == 2

    fake = FakeMessages()
    extractor = Extractor(client=SimpleNamespace(beta=SimpleNamespace(messages=fake)))
    done = pipeline.extract_all(conn, extractor, per_show=None, log=lambda _: None)
    assert done == 2
    assert fake.calls[0]["fallbacks"] == "default"
    # Known hosts from the feed are passed to the AI as context.
    tagged_call = next(c for c in fake.calls if "Tagged Show" in c["messages"][0]["content"])
    assert "Jane Host" in tagged_call["messages"][0]["content"]
    assert pipeline.estimate(conn, per_show=None)[0] == 0

    # Ids the model invents are ignored.
    assert not reports.person_episodes(conn, "Ghost")

    # Person tracking across shows works on local data.
    will = reports.person_episodes(conn, "will larson")
    assert {r["show"] for r in will} == {"Tagged Show", "Untagged Show"}
    # The feed tag wins over the AI for the same episode.
    tagged = next(r for r in will if r["show"] == "Tagged Show" and r["title"].startswith("Episode 2"))
    assert tagged["source"] == "feed_tag"

    show = reports.find_show(conn, "Untagged")
    assert [r["name"] for r in reports.guests(conn, show["id"])] == ["Will Larson"]

    names = [r["name"] for r in reports.connectors(conn)]
    assert "Will Larson" in names


def test_normalize_name():
    assert db.normalize_name("  @José  Ortiz ") == "jose ortiz"
    assert db.normalize_name("Will Larson") == db.normalize_name("will  LARSON")
