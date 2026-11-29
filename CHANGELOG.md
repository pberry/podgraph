# Changelog

All notable changes to this project are documented here. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- `dupes` suggests people who look like duplicates and asks whether to merge each pair; answers are saved ([#2](https://github.com/pberry/podgraph/issues/2)).
- `dupes --list` shows the suggestions without asking.
- `merge "<keep>" "<merge>"` merges two people by name.
- Merged names are kept as aliases, so `person` and later extracts still find them.

### Changed
- Renamed the default branch from `master` to `main`.

## [0.1.0]

### Added
- Milestone 1: import Overcast subscriptions, fetch episodes, and find hosts and guests with `<podcast:person>` tags or Claude.
