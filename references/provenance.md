# Styx Data Provenance

## Rule

Plaid is the **source of truth** for Styx transaction data. Google enrichment is
**additive only**: it adds cuisine, rating, price and a display address, and must
never discard or override Plaid data. A transaction's Plaid `location` is the
authoritative geolocation when present; Google geocoding is the fallback only
when it is null.

## Why this matters

An ingest path that keeps only a subset of fields drops `location` and
`merchant_id` for good. Merchants from a trip then get geocoded by name alone and
land in the wrong state, although the correct point-of-sale location was in the
Plaid response.

## Plaid `location` facts

- The field key for longitude is **`lon`**, not `lng`. Code reading
  `loc.get('lng')` stores NULL longitude.
- `location` is **sparse**: only a few percent of transactions carry a city. Do
  NOT assume that Plaid geolocates a purchase. Google remains the usual geocoder;
  Plaid wins for the rows that have it.
- Each transaction also exposes `merchant_entity_id` (the modern stable merchant
  ID, better than the legacy `merchant_id`), `counterparties` (may carry
  addresses), `logo_url` and `website`. Capture these before falling back to
  Google.

## Schema (optional provenance columns)

- `transactions`: `merchant_id`, `merchant_entity_id`, `loc_address`, `loc_city`,
  `loc_region`, `loc_postal`, `loc_country`, `loc_lat`, `loc_lng`
- `merchants`: `merchant_entity_id`, `plaid_city`, `plaid_region`, `geo_source`
  (`'plaid'` or `'google_places'`)

The shipped `store_transaction` writes the basic columns only, so that it works on
a database without these. `plaid_ingest_provenance.md` has the statement that
captures all of them.

## Backfilling location onto existing transactions

A regular backfill skips rows that are already there, so transactions ingested
before the columns existed have NULL `loc_*`. `plaid_location_backfill.md` has
the procedure.

## Verification

- Count transactions with a non-null `loc_city` against the total in a window.
- Join `transactions.db` to `styx.db` with ATTACH, list food merchants with
  `city`, `state`, `plaid_city` and `geo_source`, and look for venues in the wrong
  place.
