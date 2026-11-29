"""Download podcast feeds and pull out episodes and any <podcast:person> tags."""

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import feedparser
import requests
from bs4 import BeautifulSoup
from defusedxml import ElementTree as ET

# The Podcasting 2.0 namespace, which defines <podcast:person>.
PODCAST_NS = "https://podcastindex.org/namespace/1.0"
USER_AGENT = "podgraph/0.1 (personal podcast graph)"


@dataclass
class TaggedPerson:
    name: str
    role: str  # host | guest | other role from the tag, lowercased
    href: str | None = None


@dataclass
class Episode:
    guid: str
    title: str
    published: str | None
    description: str
    link: str | None
    audio_url: str | None
    people: list[TaggedPerson] = field(default_factory=list)


@dataclass
class ParsedFeed:
    title: str | None
    link: str | None
    channel_people: list[TaggedPerson]
    episodes: list[Episode]


def html_to_text(html: str) -> str:
    if not html:
        return ""
    return BeautifulSoup(html, "html.parser").get_text(" ", strip=True)


def _person_from_element(el) -> TaggedPerson | None:
    name = (el.text or "").strip()
    if not name:
        return None
    # The spec's default role is "host".
    return TaggedPerson(name=name, role=(el.get("role") or "host").strip().lower(), href=el.get("href"))


def _tagged_people(raw: bytes) -> tuple[list[TaggedPerson], dict[str, list[TaggedPerson]]]:
    """Return (channel-level people, {episode guid or link: people})."""
    try:
        root = ET.fromstring(raw)
    except Exception:
        return [], {}
    channel = root.find("channel")
    if channel is None:
        return [], {}
    tag = f"{{{PODCAST_NS}}}person"
    channel_people = [p for el in channel.findall(tag) if (p := _person_from_element(el))]
    by_item: dict[str, list[TaggedPerson]] = {}
    for item in channel.findall("item"):
        people = [p for el in item.findall(tag) if (p := _person_from_element(el))]
        if not people:
            continue
        key = (item.findtext("guid") or item.findtext("link") or "").strip()
        if key:
            by_item[key] = people
    return channel_people, by_item


def _published(entry) -> str | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    return datetime.fromtimestamp(time.mktime(parsed), tz=timezone.utc).date().isoformat()


def parse_feed(raw: bytes) -> ParsedFeed:
    d = feedparser.parse(raw)
    channel_people, by_item = _tagged_people(raw)
    episodes = []
    for e in d.entries:
        guid = (e.get("id") or e.get("link") or e.get("title") or "").strip()
        if not guid:
            continue
        audio = next((l.get("href") for l in e.get("links", []) if l.get("rel") == "enclosure"), None)
        content = e.get("content") or []
        html = max([e.get("summary", "")] + [c.get("value", "") for c in content], key=len)
        episodes.append(
            Episode(
                guid=guid,
                title=e.get("title", "").strip(),
                published=_published(e),
                description=html_to_text(html),
                link=e.get("link"),
                audio_url=audio,
                people=by_item.get(guid) or by_item.get(e.get("link") or "", []),
            )
        )
    return ParsedFeed(
        title=d.feed.get("title"),
        link=d.feed.get("link"),
        channel_people=channel_people,
        episodes=episodes,
    )


@dataclass
class FetchResult:
    status: int
    content: bytes | None
    etag: str | None
    last_modified: str | None


def fetch(url: str, etag: str | None = None, last_modified: str | None = None, timeout: float = 30) -> FetchResult:
    """Conditional GET, so unchanged feeds aren't downloaded again."""
    headers = {"User-Agent": USER_AGENT}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    r = requests.get(url, headers=headers, timeout=timeout)
    if r.status_code == 304:
        return FetchResult(304, None, etag, last_modified)
    r.raise_for_status()
    return FetchResult(r.status_code, r.content, r.headers.get("ETag"), r.headers.get("Last-Modified"))
