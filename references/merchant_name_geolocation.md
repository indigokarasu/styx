# Merchant-name locale hints for geolocation

When Plaid `location` is null (the common case: only a small share of
card-present transactions carry it, and online ones effectively never do), the
best geolocation signal is often **already inside Plaid's `merchant_name` / raw
`name`**.

## Why bare-name geocoding fails

Google Places text search returns the most prominent match when the query has no
location context. `Example General Store` can resolve to a better-known store of
the same name two states away.

## The fix: extract the locale token

Payment processors append location tokens to transaction names. Parse them from
`merchant_name` / `name` and use them as the Google query bias:

| Raw / merchant_name | Token | Resolves to |
|---|---|---|
| `EXAMPLE STORE FAKEVILLE` | Fakeville | Fakeville |
| `TST*SAMPLE DINER - LAX` | LAX | Los Angeles airport |
| `MS* HOTELFAKEVILLE` | Fakeville | Fakeville |

Query form: `f"{display_name} {city} {state}"`.

## Hierarchy (in priority order)

1. **Plaid `location`** when non-null: authoritative.
2. **Locale hint in the Plaid name**: Google with a locale-aware query.
3. **Google bare-name** fallback, only for merchants with no Plaid signal and no
   locale token. Expect occasional wrong-branch matches for businesses with
   several locations.
4. **National or online** merchants (marketplaces, streaming, banks): skip
   geocoding.

Record which tier won in `geo_source`, so a wrong match can be traced.

> `styx_places_enrich.py` and `enrich.py` add the city in `STYX_HOME_CITY` to a
> search when the merchant has none. Leave it unset for trips and for merchants
> outside that city, or use `styx_universal_enrich.py`, which adds no city.

## Known residual mis-geocodes (bare-name tier)

For brands with several locations Google can return the wrong branch. Correct
those by hand if exactness matters.

The merchant master is the `merchants` table in `~/.hermes/data/styx.db`. An
older separate `merchants.db`, if one is left over, is not current.
