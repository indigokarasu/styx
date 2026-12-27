# Backfill & Enrichment Linkage (Styx)

## Gotcha 1: a backfill doesn't link

When the bank feed stalls (`MAX(date)` in `transactions.db` stops moving), a
manual `/transactions/get` backfill recovers the missing rows, but it writes only
raw `transactions.db` rows. No `merchants` or `transaction_merchants` rows exist
for them yet, so `styx_universal_enrich.py` reports `Enriched: 0`: it only
resolves merchants already present in `styx.db`.

After any manual backfill, run `scripts/seed.py` first, then the enricher.

## Gotcha 2: asterisks in `name` can be masking, not redaction

`******** GRILL HOUSE` is a name whose first word was masked. `merchant_name`
(`Grill House`) is usually clean: use it, and never drop a partly masked row as
"redacted". A fully redacted `***************` with a NULL `merchant_name` is the
only true redaction case.

## Gotcha 3: Google Places geography is unreliable for small venues

- An unbiased text search returns the best-known place with that name, which can
  be in another state.
- Biasing every search to one city fixes the small venues there and breaks the
  brands from somewhere else.
- Don't trust an automatic `state`. Check distinctive venues against where the
  user was, and ask when it matters.

## Approach that works

- Bias to a trip's location ONLY for merchants whose raw name carries a location
  cue (a town name, `HOTEL`) or that are known to be local.
- Search without a bias for well-known brands.
- Correct by hand the few that still mismatch, then persist.

## Verify after a backfill

```sql
-- raw side
SELECT MAX(date), COUNT(*) FROM transactions;
-- linked + enriched side
SELECT m.name, m.state, COUNT(*) FROM merchants m
  JOIN transaction_merchants tm ON tm.merchant_id=m.id
  GROUP BY m.id ORDER BY m.state;
```
