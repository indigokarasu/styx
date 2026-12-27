# Changelog

## [1.7.1] - 2026-12-27

### Added
- `STYX_HOME_CITY` sets the city that `enrich.py` and `styx_places_enrich.py` add to a search when a merchant has none. It is empty by default.
- `plaid_repull.py` takes `--start-date` and `--end-date` (the last 90 days by default) and reads every page.
- `SKILL.md` and the README say what each step sends, and where.

### Changed
- `styx_places_enrich.py` writes to Taste's files only with `--taste`.
- The list of names for the model is kept in your own data folder, readable only by you, instead of `/tmp`. `llm_resolve.py` refuses a list that another user owns or can change.
- The daily job is set up only when the user agrees to it.
- Shorter notes, with simpler examples.

### Fixed
- Several scripts did not expand `~` and could not find their databases.
- The recovery steps after a move no longer replace an existing database or secrets folder.

### Removed
- The notes on updating through git. Update Styx the way you installed it.

## [1.7.0] - 2026-12-27

### Added
- **`scripts/styx_connector.py`** reads transactions and merchants from any agent, with or without Hermes. It only reads, never touches the bank sign-ins, account numbers or balances, and can leave accounts out. It follows version 1 of the connector interface that Chronicle 5.13.0 reads.
- CI runs the unit tests, and Chronicle's shared connector test on made-up data.

### Removed
- One old run log.

## [1.5.0] - 2026-09-16

### Added
- **Taste consumption-signal contract** — documented that cron Steps 2–3 (Taste full enrichment + same-day signal dedup) emit consumption signals to Taste intake from enriched merchant records, per `spec-ocas-suite-cross-skill-updates.md` (Preference & Data layer).