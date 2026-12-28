# Changelog

## [1.8.0] - 2026-12-28

### Added
- `styx_connector.py` answers "how much did I spend at the garden shop in 2031?" with a number. Every merchant has a line for each year and for the last twelve months with a payment. A new record type, `spending`, has one record for each month and each year, over all and in each category.
- A new record type, `receipt`, has one record for each receipt with its products, even when no payment is linked to it. Lines that hold several products are taken apart, and a receipt that was mailed twice is listed once.
- A payment names the account that paid it, without the digits a bank puts into the name, and gives its day in words. When it is a refund, a card bill, a loan payment or a transfer, and so not spending, it says that too.
- `health` says how far back the payments go, how many have no merchant, and whether a name in `skip_accounts` matched nothing.

### Changed
- Payments to a merchant count as spent, less refunds. Card bills, transfers between your own accounts, loan payments, and money sent by transfer, cash or check without a merchant are left out, and each total names them with their sums. Two currencies are never added up. `references/query-api.md` has the rules.
- A pending payment counts once it is posted. A pending row that stayed behind after its payment was posted no longer counts twice.
- Totals from before all accounts have payments say that they may be incomplete.
- A payment without a currency takes the one of its account.
- The connector refuses an option it does not know, so a misspelt `skip_accounts` no longer lets the account in. The options and the ids of payments and merchants are the same as before.
- A merchant is no longer in one group with its payments, so a search can show both.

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