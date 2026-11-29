# podgraph
Wherein we (hope to someday) map the connections between podcasts.

## Running it (milestone 1)

Milestone 1 imports your subscriptions, downloads episodes, and finds the hosts and guests of each episode. It uses the feed's own `<podcast:person>` tags when they exist, and asks Claude to read the title and show notes when they don't.

1. Export your subscriptions from Overcast as an OPML file and save it as `data/overcast.opml`.
2. Put your Anthropic API key in `.env`: run `cp .env.example .env`, then fill in `ANTHROPIC_API_KEY`. `.env` is ignored by git, so your keys stay out of the repo.
3. Run the steps:

```sh
docker compose build
docker compose run --rm podgraph import /data/overcast.opml
docker compose run --rm podgraph fetch
docker compose run --rm podgraph extract --dry-run   # how much would be sent to the AI
docker compose run --rm podgraph extract             # newest 25 episodes per show; --all for everything
```

4. Ask questions:

```sh
docker compose run --rm podgraph shows
docker compose run --rm podgraph guests "The Talk Show"
docker compose run --rm podgraph person "Will Larson"
docker compose run --rm podgraph connectors          # people on more than one of your shows
```

Everything is stored in `data/podgraph.db` (SQLite). Running `fetch` and `extract` again only handles new episodes.

### Merging duplicate people (milestone 2)

Show notes name the same person in different ways: "Ben Evans" and "Benedict Evans", "Dr. Cat Hicks", or just "Brian" on a show Brian McCullough hosts. `dupes` suggests likely pairs and asks about each one:

```sh
docker compose run --rm podgraph dupes --list    # see the suggestions without changing anything
docker compose run --rm podgraph dupes           # y = merge, r = merge the other way, n = not the same, s = skip, q = quit
docker compose run --rm podgraph merge "Michael Lopp" "Rands"   # merge a pair the suggestions can't find
```

* Suggestions come from simple rules: the same surname with a matching first name ("Jess" and "Jessica", "Dave" and "David"), the same name apart from a title, suffix or middle initial, or a lone first name or surname on a show the two share. No AI is used.
* Answers are saved as you go. A pair you call "not the same" isn't suggested again.
* A merge moves every appearance of the merged name, on every show, so check the show list before merging a lone first name like "John".
* The merged name is kept as an alias. `person "Ben Evans"` still works, and a later `extract` that finds "Ben Evans" adds to Benedict Evans.

### Finding new shows through your people (milestone 2)

`discover` takes the people on your shows and looks them up in [Podcast Index](https://podcastindex.org), a free, open podcast directory. `suggest` then ranks the shows it found. You need a free API key and secret from [api.podcastindex.org](https://api.podcastindex.org) in `.env` (see `.env.example`).

```sh
docker compose run --rm podgraph discover --dry-run    # who would be searched: the people on the most of your shows
docker compose run --rm podgraph discover              # search 20 people (--limit to change)
docker compose run --rm podgraph suggest               # ranked suggestions, with why
docker compose run --rm podgraph suggest --min-people 2
```

Each person gets two searches. An episode search finds guest spots, and a show search finds shows they host. Running `discover` again searches the next 20 people, and `--refresh` repeats people already searched.

Suggestions are ranked by how many of your people appear on a show, then by how strong the match is (host, then named in an episode title, then only in the show notes), then by episode count. Each suggestion lists who matched and how.

Things to know:
* **A name isn't a person.** There's more than one John Siracusa podcasting. A show found through one name match is a weak suggestion, and shows found through several of your people are the safest bets.
* **The episode search is loose.** A search for "Jason Snell" mostly returns other Jasons, so a result is kept only if the full name appears in the feed author, episode title or show notes. That throws away some real appearances, and for some people nothing is left. The show search still finds the shows they host.
* **Podcast Index returns at most 100 episodes per person.** For prolific hosts, their own shows can fill all 100.
* Suggested shows are stored with `subscribed = 0`. `fetch` and `extract` never touch them, and `connectors` still counts only your shows. `person` now lists appearances on suggested shows too.
* No AI is used, so `discover` and `suggest` cost nothing beyond your Podcast Index quota.

Settings go in `.env` too (see `.env.example`): `PODGRAPH_MODEL` (default `claude-sonnet-5-5`) and `PODGRAPH_EFFORT` (default `low`). A variable exported in your shell takes priority over `.env`.

Without Docker: `pip install -e .`, then run `podgraph <command>` from the repo folder, which is where it looks for `.env`. Tests: `pip install -e '.[test]' && pytest`.

Notes:
* On Linux, the container runs as a non-root user, so the `data` folder must be writable by it.
* Show notes longer than 6,000 characters are cut short before being sent to the AI. The end of long show notes is usually sponsor reads and links.

## Roadmap

1. **Milestone 1 (done):** import, fetch, find people. `person` already lists every episode a person is on, across your own shows.
2. **Milestone 2 (done):** merge duplicate people with a review list ([#2](https://github.com/pberry/podgraph/issues/2)), then search beyond your subscriptions and rank suggested shows ([#3](https://github.com/pberry/podgraph/issues/3)).
3. **Milestone 3:** an interactive map of shows and people.
4. **Person tracking:** follow someone like Will Larson across *all* podcasts, not only yours. Search a podcast directory (such as Podcast Index) for their name, add the matching shows with `subscribed = 0`, and flag a "tour": a burst of guest spots close together in time.

## The Idea
You listen to podcasts. Podcasts have hosts and guests. Both hosts and guests appear on other podcasts you may not know about. Wouldn't it be great to a) visualize a graph of podcasts starting with one you know and love and b) be able to find other podcasts based on the connections of hosts and guests?

## Implementation Challenges

### Data
Data for this is currently unstructured, in that it only exists in episode descriptions or titles, if at all. There is no _current_ standard for including this information in a structured manner ([FOAF](http://www.foaf-project.org/) or maybe a [JSON Feed extension](https://jsonfeed.org/version/1#extensions) in the future?), so even if podcast producers wanted to incude this data, they couldn't.

Collecting the data today is completely manual. Automating this would be preferable, as would finding a way to incorporate the data into a standard format that would be widely used. Relay.fm has this data for their own shows, for example [Serenity Caldwell appearances](https://www.relay.fm/people/serenitycaldwell), but this doesn't include off-network appearances.

* Networks
	* [5by5](http://5by5.tv/)
	* [Panoply](http://panoply.fm/) 
	* [The Incomparable](https://www.theincomparable.com/) (show _and_ network)
	* [Relay.fm](https://www.relay.fm/)
* Podcasts
	* [The Talk Show](https://daringfireball.net/thetalkshow/) (one host)
	* [Unattended Consequences](https://unattendedconsequences.simplecast.fm/) (two hosts)
* Host(s)
	* [John Gruber](https://twitter.com/gruber) (hosts one show)
	* [Jason Snell](https://twitter.com/jsnell) (hosts many shows, guests on others)
* Guest(s)
	* [MG Siegler](https://twitter.com/mgsiegler)
	* [Serenity Caldwell](http://manyhats.tumblr.com/about)
	* [Manton Reece](http://micro.manton.org/) and [Brent Simmons](http://inessential.com/) (two guests, [one show/episode](https://daringfireball.net/thetalkshow/2017/05/31/ep-192))

Uniqueness across podcast titles and names of people will also be a challenge. Podcasts also aren't required to have episode numbers, nor does everyone refer to an individual pod as an episode, some use "show" for instance.

## Visualization
If one had a graph data set of the connections between podcasts, hosts, and guests you could create a visual representation of the podcast ecosystem. One should be able to query all the guests of a particular podcast and how many times they have been a guest.

"Who has been a guest on The Talk Show?"

* Adam Lisagor (2)
* Amy Jane Gruber (1)
* Ben Thompson (10)
* Brent Simmons (1)
* Casey Liss (1)
* Christa Mrgan (1)
* Craig Federighi (3)
* Craig Hockenberry (2)
* Dan Frommer (7)
* Dave Wiskus (2)
* David Sparks (1)
* Eddy Cue (1)
* Glenn Fleishman (3)
* Guy English (8)
* Horace Dediu (1)
* Jason Snell (7)
* Jim Dalrymple (4)
* Joanna Stern (5)
* John Moltz (12)
* John Siracusa (4)
* Lisa Jackson (1)
* MG Siegler (3)
* Manton Reece (1)
* Marco Arment (7)
* Mark Gurman (1)
* Matthew Panzarino (6)
* Merlin Mann (6)
* Nilay Patel (1)
* Paul Kafasis (2)
* Phil Schiller (2)
* Rene Ritchie (9)
* Scott Simpson (1)
* Serenity Caldwell (5)

From this list (current as of June 4, 2017) from just one podcast you could potentially see a very interesting graph pointing to other podcasts that these people host or have had guest appearances. The Jason Snell connection alone would produce a large number of connections.

## Recommendations
Ideally one would be able to start at a podcast or person, either as a host or guest, and then find other podcasts they would be interested in based on the connections of the people. For instance, say you like [Unattended Consequences](https://unattendedconsequences.simplecast.fm/) which is hosted by [Max Tempkin](https://twitter.com/MaxTemkin) and [Patrick Rothfuss](http://www.patrickrothfuss.com/). They don't have a lot of guests, but they do show up on other podcasts as guests. There are all kinds of reasons that you may not know about those connections and this system would allow you to discover these other shows.
