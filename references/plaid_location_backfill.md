# Plaid Location Backfill + Merchant-Geo Reconciliation

Fixes the case where the `transactions.loc_*` columns exist but are empty because
older rows were ingested before provenance capture, and reconciles `merchants`
geography to Plaid without degrading clean Google cities. Copy both databases
before you start.

## Why this exists

A transaction's point-of-sale geography from Plaid (`location.city`/`region`) is
**authoritative when present**. Google name-geocoding is the fallback only when
Plaid `location` is null. Backfilling Plaid `location` corrects wrong-state
matches at the source.

## What coverage to expect

Location is a card-present signal: roughly one in ten `in store` transactions has
one, and `online` almost never does. `online` rows staying NULL is correct, not a
miss.

## Step 1: backfill `transactions.loc_*` month by month

For every month from `MIN(date)` to today, call `/transactions/get` per Plaid
item, and `UPDATE` `loc_*` on existing rows (keyed by `transaction_id`) only when
Plaid returns a location. Insert nothing.

- Load secrets at runtime from `<hermes-home>/secrets/plaid.env`, never from the
  code.
- Do a dry run first that prints the counts per month and writes nothing.

## Step 2: reconcile `merchants` geography (guarded)

**Critical guard:** override `merchants.city`/`state` only when BOTH `plaid_city`
and `plaid_region` are present. Plaid sometimes returns a truncated name or a
neighborhood (`Angeles` for Los Angeles). Record those in the `plaid_*` columns
only, never in `city`, so that a clean Google city is not degraded.

### Cross-DB join

`transaction_merchants` lives in `styx.db` and `transactions` in
`transactions.db`. They share `transaction_id` but are separate files, so run
`ATTACH DATABASE ? AS txn` on the `styx` connection and join
`transaction_merchants tm JOIN txn.transactions t ON ...`.

## Verification

```sql
-- transactions with a Plaid location
SELECT COUNT(*) FROM transactions WHERE loc_city IS NOT NULL OR loc_region IS NOT NULL;
-- merchants reconciled to Plaid
SELECT COUNT(*) FROM merchants WHERE geo_source='plaid';
-- guard check: nothing without a region was used
SELECT name, city FROM merchants WHERE geo_source='plaid' AND plaid_region IS NULL;
```

## Caveats

- **Some merchants have NO Plaid location.** Other transactions from the same
  days show where the user was. Google geocoding is then the only direct signal:
  check distinctive venues against that area.
- The **Taste model** (`ocas-taste`) keeps its own venue geography. If its
  recommendations use the wrong city, fix it there too.
