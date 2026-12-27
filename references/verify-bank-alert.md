# Verifying a bank/credit alert against local Styx data

When a bank or card email alert claims a charge (for example "charged twice for
$1,234.56 on Jan 5"), do NOT escalate to the user on the email alone. Cross-check
the local Styx ledger first. This catches stale or mistaken alerts and gathers
the evidence the user needs.

## Locate the active ledger

`~/.hermes/data/transactions.db` is the default. After a migration there can be
older copies, so confirm by freshness:

```bash
for db in ~/.hermes/data/transactions.db ~/.hermes.old/data/transactions.db; do
  [ -f "$db" ] && printf "%s  maxdate=" "$db" \
    && sqlite3 "$db" "SELECT MAX(date) FROM transactions;"
done
```

The active copy is the one with the latest `MAX(date)`.

## Schema (transactions.db)

- `accounts`: `account_id, name, official_name, mask, type, subtype`
- `transactions`: `account_id, transaction_id UNIQUE, amount, date, name,
  merchant_name, pending`
- `plaid_items` / `sync_cursor`: institution linkage and incremental-sync cursors

## Verification recipe

```sql
-- 1. Data freshness: does the ledger even cover the alert date?
SELECT MIN(date), MAX(date), COUNT(*) FROM transactions;

-- 2. Exact amount anywhere in history (within two cents)
SELECT transaction_id, account_id, amount, date, name, merchant_name
FROM transactions WHERE abs(amount - 1234.56) < 0.02;

-- 3. All transactions on the alleged date
SELECT account_id, amount, date, name, merchant_name, pending
FROM transactions WHERE date = '2031-01-05' ORDER BY abs(amount) DESC;

-- 4. Card-mask check: does the alert's mask match a linked account?
SELECT official_name, mask, subtype FROM accounts WHERE type='credit';
```

## How to read the result

- **The ledger lags the alert.** If `MAX(date)` is earlier than the date in the
  alert, the charge being absent is NOT proof that it didn't happen. Report it as
  "unverifiable from local data".
- **The card mask doesn't match.** If no linked account has the mask in the
  alert, the alert is about a card that isn't linked, or it is mistaken or fake.
- **Neither confirms nor denies.** Give the user both the local findings and any
  mismatch, so they can check in the bank's own app.

## What the agent cannot do

Disputes, sign-ins and financial decisions are the user's. Attach the
verification notes and leave the task open for them.
