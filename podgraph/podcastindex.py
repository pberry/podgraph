"""A small client for the Podcast Index API (https://podcastindex-org.github.io/docs-api/).

Needs a free API key and secret from https://api.podcastindex.org, read from
PODCASTINDEX_API_KEY and PODCASTINDEX_API_SECRET (put them in .env).
"""

import hashlib
import os
import time

import requests

from .feeds import USER_AGENT

BASE_URL = "https://api.podcastindex.org/api/1.0"


class PodcastIndexError(Exception):
    pass


class PodcastIndex:
    def __init__(self, key: str | None = None, secret: str | None = None, session=None, clock=time.time):
        self.key = key or os.environ.get("PODCASTINDEX_API_KEY")
        self.secret = secret or os.environ.get("PODCASTINDEX_API_SECRET")
        if not self.key or not self.secret:
            raise PodcastIndexError(
                "Set PODCASTINDEX_API_KEY and PODCASTINDEX_API_SECRET in .env (free from https://api.podcastindex.org)."
            )
        self.session = session or requests.Session()
        self.clock = clock

    def _headers(self) -> dict[str, str]:
        # The API signs each request: sha1(key + secret + unix time), sent with that same time.
        now = str(int(self.clock()))
        return {
            "User-Agent": USER_AGENT,
            "X-Auth-Key": self.key,
            "X-Auth-Date": now,
            "Authorization": hashlib.sha1((self.key + self.secret + now).encode()).hexdigest(),
        }

    def search_by_person(self, name: str, max_results: int = 100) -> list[dict]:
        """Episodes that may name this person. The match is loose (a search for one "Jason" can return
        other Jasons), and the API returns at most 100, so check each result."""
        return self._get("search/byperson", name, max_results, "items")

    def search_by_term(self, name: str, max_results: int = 40) -> list[dict]:
        """Shows (feeds) matching a term in their title, author or owner. Finds the shows someone hosts."""
        return self._get("search/byterm", name, max_results, "feeds")

    def _get(self, path: str, query: str, max_results: int, key: str) -> list[dict]:
        try:
            r = self.session.get(
                f"{BASE_URL}/{path}",
                params={"q": query, "max": max_results},
                headers=self._headers(),
                timeout=30,
            )
        except requests.RequestException as e:
            raise PodcastIndexError(str(e)) from e
        if r.status_code in (401, 403):
            raise PodcastIndexError("Podcast Index rejected the key and secret; check them in .env.")
        if r.status_code != 200:
            raise PodcastIndexError(f"Podcast Index returned HTTP {r.status_code}")
        data = r.json()
        if str(data.get("status")).lower() != "true":
            raise PodcastIndexError(data.get("description") or "search failed")
        return data.get(key) or []
