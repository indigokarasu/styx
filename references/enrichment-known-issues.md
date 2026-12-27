# Enrichment Known Issues

Open defects in the enrichment path, with evidence and the reasoning for why
each is documented rather than silently patched. Each is pinned by a test in
`tests/test_styx_common.py` so it cannot change without someone noticing.

## 1. `clean_name` destroys the brand token on delivery prefixes

**Severity:** high — these merchants can never be enriched.

`styx_universal_enrich.py` `_PREFIX_RE` contains the alternative
`DD\s+\*DOORDASH\s+`. It is greedy, so on the real Plaid string it consumes the
brand token it was meant to preserve:

| Input | Output | What happened |
|-------|--------|---------------|
| `DD *DOORDASH EXAMPLEDI` | `EXAMPLEDI` | brand "DOORDASH" eaten |
| `SQ *Sample Cafe 1234` | `Sample Cafe 1234` | correct (this alternative is fine) |
| `ABM-350 EXAMPLE GARAGE` | `350 EXAMPLE GARAGE` | correct |
| `TGT*-EXAMPLE 0912` | `-EXAMPLE 0912` | leading hyphen left in place |

`EXAMPLEDI` is a strictly worse Places query than the original string, and no
amount of retrying recovers it.

**How to see it:** no `DD*`-prefixed merchant ever carries
`source='google_places'`, however many others do.

**Why not patched here:** the narrow fix is to make the alternative lazy and
word-bounded, but the correct fix depends on a product decision — should
"Doordash Example Diner" resolve to the *restaurant* (which needs the brand kept)
or to a *delivery platform* (which needs the platform kept)? Changing this
changes what the pipeline sends to a paid API, so it is reported, not guessed.

Pinned by: `test_greedy_delivery_prefix_eats_the_brand`.

## 2. Short-tail truncation eats ALL-CAPS location markers

**Severity:** medium — narrows queries, sometimes still resolves.

The rule `re.sub(r"\s+[A-Z]{1,4}$", "", n)` exists to remove truncated Plaid
cutoffs (`CLOTHIN` → `Clothin`). It cannot tell a truncation from a location
marker, so `SP SAMPLE SHOP` → `SAMPLE`.

Pinned by: `test_trailing_uppercase_suffix_truncation`.

## 3. A scheduled job can name a script path that does not exist

**Severity:** high — the scheduled job is broken, not the skill.

Jobs set up before the scripts moved into the skill run
`~/.hermes/commons/data/ocas-styx/styx_universal_enrich.py`. That directory
contains only `config.json`. The real script is
`scripts/styx_universal_enrich.py` in this skill.

Tell the user, and with their agreement point the job at the wrapper that runs
all four steps in order (`cron-pipeline.md`).

## 4. `RENT_AND_UTILITIES` appears in two vocabularies

Not a bug — a trap for anyone "cleaning up" the code. `CATEGORY_MAP` keys on
Plaid's uppercase `personal_finance_category`; `SKIP_CATEGORIES` filters the
lowercased `merchants.category` column. Making them match by uppercasing the
skip list would un-skip every financial row and spend Places quota on bank
transfers. Pinned by
`test_skip_categories_use_the_stored_lowercase_namespace`.
