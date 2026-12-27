# Cron Pipeline Notes

Detail behind the four-step daily run in SKILL.md. Read this before scheduling
the pipeline or debugging a cron result that looks wrong.

## Canonical runner

Put the four steps in one wrapper script (`~/.hermes/scripts/rr_styx_enrich.sh`
on a Hermes install that has it) and schedule that, once the user has agreed to
a daily run. **Prefer running it** over invoking the steps by hand — the ordering
is load-bearing (see Step 0 below). Steps 2 and 3 write to Taste's own files and
apply only where the user has Taste.

## Steps

| # | Script | Skill | Does |
|---|--------|-------|------|
| 0 | `seed.py` | styx | Links new Plaid transactions to merchants |
| 1 | `styx_universal_enrich.py` | styx | Google Places enrichment, all categories |
| 2 | `taste_full_enrich.py` | taste | Ingests enriched merchants into Taste |
| 3 | `safe_taste_dedup.py` | taste | Dedups same-day Taste signals |

## Why Step 0 must run first

Without seeding, enrichment only sees merchants that were *already* linked, so
it reports "Enriched: N" against stale rows and the Styx→Taste pipe silently
dries up. This is easy to miss precisely because the run looks successful.

Verification, independent of the enrichment tally:

```sql
SELECT COUNT(*) FROM transaction_merchants;
```

Compare against the transaction count in `transactions.db`. Most
unlinked transactions fall in financial categories Styx intentionally skips, or
are non-merchants (cash rewards, fully redacted `***********` names, paper checks)
that Google Places cannot resolve. **A non-zero unlinked count is normal.**

## Script paths

- Styx scripts: `~/.hermes/profiles/indigo/skills/ocas-styx/scripts/`
- Taste scripts: `~/.hermes/profiles/indigo/skills/ocas-taste/scripts/`
- **Not** `~/.hermes/commons/data/ocas-styx/` — that directory holds only
  `config.json`.
- **Not** `~/.hermes/commons/data/ocas-taste/scripts/` — that holds only
  `styx_recent_delta.py`.

## Dedup: use `safe_taste_dedup.py`

`taste_signals_dedup.py` does not exist. Do not substitute
`dispatch_taste_dedup.py`: it keys on `event_date[:10]` while Styx signals carry
`date`, so it collapses every Styx signal to one per venue and deletes the rest.

`safe_taste_dedup.py` backs up `signals.jsonl` before writing and refuses to
write if the Styx count would drop.

## Expected behaviours that are NOT errors

- **5–15 merchants re-enriched with no new transactions.** These are
  already-enriched merchants being re-queried against Places. `no_result` is
  expected for heavily obfuscated names such as `DD *DOORDASH *********` or
  `SP SAMPLE SHOP`.
- **`taste_full_enrich.py` reporting "Failed: N"** for items needing LLM
  resolution. Known cron limitation — `llm_resolve.py` calls `hermes ask`,
  which returns nothing without an interactive session. Retried on the next
  non-cron run.
- **HTTP 429 from Google Places is NOT that limitation.** A 429 means quota was
  genuinely exhausted. It can hit `taste_full_enrich.py` while
  `styx_universal_enrich.py` in the same run has none. Those merchants stay
  pending. Slow the request rate or split the batch;
  do not retry harder.

## Report format

After a cron run, report: merchants enriched by category, new Taste items
created, signals deduped, and any errors. State the linkage count separately
from the enrichment count — they measure different things and a run can enrich
plenty while linking nothing.

## Jobs that name an old path

A scheduled job that runs
`~/.hermes/commons/data/ocas-styx/styx_universal_enrich.py` fails: no script
lives there. See `enrichment-known-issues.md` §3.
