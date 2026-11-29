"""Use Claude to find hosts and guests in episode titles and show notes.

Only used for episodes whose feed doesn't already name people with
<podcast:person> tags. Episodes are sent in batches to keep the number of
requests (and the repeated instructions) down.
"""

import json
import os
from dataclasses import dataclass
from typing import Literal

import anthropic
from pydantic import BaseModel, ValidationError

DEFAULT_MODEL = "claude-sonnet-5-5"
DEFAULT_EFFORT = "low"
# Show notes past this length are mostly sponsor reads and link lists.
MAX_DESCRIPTION_CHARS = 6000

SYSTEM_PROMPT = """You read podcast episode titles and show notes and list the people who take part in each episode.

Include:
- Hosts: people who host or co-host the episode.
- Guests: people who are interviewed or join the conversation.

Do not include people who are only mentioned or discussed (for example, a CEO whose company is in the news, an author whose book is recommended, or a sponsor's spokesperson), and do not include producers or editors unless the notes say they are on the episode.

Use each person's full name as written. If only a handle like @jsnell is given, use the handle. Use role "unknown" when someone is clearly on the episode but you can't tell whether they host or guest.

Confidence:
- high: the notes say outright that this person is on the episode ("with special guest X", "X joins us").
- medium: strongly implied, such as a name in the title of an interview show.
- low: a reasonable guess.

Return an entry for every episode id you were given, with an empty list when no participants are named."""


class ExtractedPerson(BaseModel):
    name: str
    role: Literal["host", "guest", "unknown"]
    confidence: Literal["high", "medium", "low"]


class ExtractedEpisode(BaseModel):
    episode_id: int
    people: list[ExtractedPerson]


class ExtractionResult(BaseModel):
    episodes: list[ExtractedEpisode]


OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "episodes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "episode_id": {"type": "integer"},
                    "people": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "role": {"type": "string", "enum": ["host", "guest", "unknown"]},
                                "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                            },
                            "required": ["name", "role", "confidence"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["episode_id", "people"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["episodes"],
    "additionalProperties": False,
}


@dataclass
class EpisodeInput:
    id: int
    title: str
    published: str | None
    description: str


class ExtractionError(Exception):
    pass


def build_prompt(show_title: str, known_hosts: list[str], episodes: list[EpisodeInput]) -> str:
    lines = [f"Podcast: {show_title}"]
    if known_hosts:
        lines.append(f"Hosts listed in the feed: {', '.join(known_hosts)}")
    lines.append("")
    for ep in episodes:
        notes = ep.description[:MAX_DESCRIPTION_CHARS]
        lines.append(f"<episode id=\"{ep.id}\" date=\"{ep.published or 'unknown'}\">")
        lines.append(f"Title: {ep.title}")
        lines.append(f"Notes: {notes}")
        lines.append("</episode>")
    return "\n".join(lines)


class Extractor:
    def __init__(self, client: anthropic.Anthropic | None = None, model: str | None = None, effort: str | None = None):
        self.client = client or anthropic.Anthropic()
        # Read settings here, not at import, so values loaded from .env count. An empty value means unset.
        self.model = model or os.environ.get("PODGRAPH_MODEL") or DEFAULT_MODEL
        self.effort = effort or os.environ.get("PODGRAPH_EFFORT") or DEFAULT_EFFORT
        self.input_tokens = 0
        self.output_tokens = 0

    def extract(self, show_title: str, known_hosts: list[str], episodes: list[EpisodeInput]) -> ExtractionResult:
        response = self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": build_prompt(show_title, known_hosts, episodes)}],
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
            # If the model declines a request, let the API retry it on a fallback model.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        usage = getattr(response, "usage", None)
        if usage is not None:
            self.input_tokens += (usage.input_tokens or 0) + (getattr(usage, "cache_read_input_tokens", 0) or 0)
            self.output_tokens += usage.output_tokens or 0

        if response.stop_reason == "refusal":
            raise ExtractionError("the model declined this batch")
        if response.stop_reason == "max_tokens":
            raise ExtractionError("response was cut off; try a smaller batch")
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise ExtractionError("no text in response")
        try:
            result = ExtractionResult.model_validate(json.loads(text))
        except (json.JSONDecodeError, ValidationError) as e:
            raise ExtractionError(f"could not read response: {e}") from e

        # Ignore ids we didn't send.
        wanted = {ep.id for ep in episodes}
        result.episodes = [e for e in result.episodes if e.episode_id in wanted]
        return result
