# Styx Query API

Other skills read from Styx using these patterns. Connect with:
`sqlite3.connect('{agent_root}/data/styx.db')`

## Get enriched transactions for a category

Returns all transactions in a given category with resolved merchant names.

```python
import sqlite3
conn = sqlite3.connect('{agent_root}/data/styx.db')
rows = conn.execute('''
    SELECT t.name as raw_name, t.amount, t.date,
           m.name as merchant_name, m.category, m.city,
           tm.confidence, tm.match_method
    FROM transaction_merchants tm
    JOIN merchants m ON tm.merchant_id = m.id
    JOIN transactions t ON tm.transaction_id = t.transaction_id
    WHERE m.category = 'restaurant'
    ORDER BY t.date DESC
''').fetchall()
```

## Get spending by merchant

Aggregates total spend and visit count per merchant. This is a plain sum: a payment linked to two merchants
counts for both, and pending rows count too. For a total you can rely on, use the connector ([below](#totals-from-the-connector)).

```python
rows = conn.execute('''
    SELECT m.name, SUM(t.amount) as total, COUNT(*) as visits
    FROM transaction_merchants tm
    JOIN merchants m ON tm.merchant_id = m.id
    JOIN transactions t ON tm.transaction_id = t.transaction_id
    WHERE tm.is_primary = 1
    GROUP BY m.id
    ORDER BY total DESC
''').fetchall()
```

## Get unresolved transactions (for enrichment)

Returns transactions with no merchant link — candidates for enrichment.

```python
rows = conn.execute('''
    SELECT t.transaction_id, t.name, t.merchant_name, t.amount,
           t.date, t.personal_finance_category
    FROM transactions t
    LEFT JOIN transaction_merchants tm ON t.transaction_id = tm.transaction_id
    WHERE tm.id IS NULL
    ORDER BY t.date DESC
''').fetchall()
```

## Totals from the connector

`scripts/styx_connector.py` adds up spending by merchant, month, year and category:

```bash
python3 scripts/styx_connector.py search '{"query": "how much did I spend on groceries in 2031"}' --options '{"transactions": "/path/to/transactions.db"}'
python3 scripts/styx_connector.py get '{"id": "spending:2031-03"}' --options '{"transactions": "/path/to/transactions.db"}'
```

| Record | Id |
|---|---|
| A month, a year | `spending:2031-03`, `spending:2031` |
| A category in a month, in a year | `spending:2031-03:supermarket`, `spending:2031:supermarket` |
| A merchant, a payment, a receipt | `merchant:7`, `transaction:...`, `receipt:...` |

Every payment is one of these, and counts once:

| What it is | How it is told | In the total |
|---|---|---|
| spent | paid to a merchant, or in a category of the bank that is not a transfer or a loan | added |
| refund | money back in such a category, or from a merchant that was paid at least as much before | taken off |
| received | pay, interest, credits on a card | named apart |
| card bill | the bank says so, or the same amount arrives on a card account within five days | left out, named |
| transfer between own accounts | the same amount leaves one account and arrives in another within five days | left out, named |
| loan payment | the bank says so, or it arrives in a loan account | left out, named |
| sent by transfer, cash or check | the bank calls it a transfer, no account in the store received it, and it has no merchant with a category | left out, named |
| pending | not posted yet | left out, named |

- Payments out of a loan account, such as taxes that the lender pays for you, are left out and named too.
- A payment that belongs to a person or a shop but shows up as a transfer counts as spent once it has a merchant with a category.
- Months, years and categories come to the same sum. Merchants do too, together with the payments that have no merchant.
- Each currency has its own sum.
- `may be incomplete` stands in totals from before every account had its first payment.
- The products on a receipt seldom add up to what was paid. The receipt says so, and its sum is not used in any total.
- With `skip_accounts`, a receipt without a payment is left out if the account that you skip paid at that shop within three days. Styx cannot tell for the others which account paid.
