"""Read a subscription list exported from Overcast (or any app) as OPML."""

from dataclasses import dataclass

from defusedxml import ElementTree as ET


@dataclass
class Subscription:
    title: str | None
    feed_url: str


def parse_opml(data: bytes) -> list[Subscription]:
    """Return every feed in the file.

    Overcast's export nests episode entries under each feed; those have no
    xmlUrl, so taking only outlines with an xmlUrl gives just the shows.
    """
    root = ET.fromstring(data)
    seen: set[str] = set()
    subs: list[Subscription] = []
    for outline in root.iter("outline"):
        url = (outline.get("xmlUrl") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        subs.append(Subscription(title=outline.get("title") or outline.get("text"), feed_url=url))
    return subs
