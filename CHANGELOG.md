# Changelog

All notable changes to this project are documented here. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- `dupes` suggests people who look like duplicates and asks whether to merge each pair; answers are saved ([#2](https://github.com/pberry/podgraph/issues/2)).
- `dupes --list` shows the suggestions without asking.
- `merge "<keep>" "<merge>"` merges two people by name.
- Merged names are kept as aliases, so `person` and later extracts still find them.
- API keys and settings can live in a `.env` file, which git ignores. `.env.example` lists them. Docker Compose and `podgraph` both read it, and variables exported in the shell take priority.

### Changed
- `PODGRAPH_MODEL`, `PODGRAPH_EFFORT` and `PODGRAPH_DB` are read when they're used, so values from `.env` apply, and a blank value means the default.
- Renamed the default branch from `master` to `main`.

## [0.1.0]

### Added
- Milestone 1: import Overcast subscriptions, fetch episodes, and find hosts and guests with `<podcast:person>` tags or Claude.
