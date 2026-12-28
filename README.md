# ⚙️ Styx

  <img src="./assets/readme/hero.jpg" width="100%" alt="Styx">

Transaction data store with merchant enrichment. It turns garbled bank names into real merchants and answers what you spent, and where.

**Skill name:** `ocas-styx`
**Version:** 1.8.0
**Layer:** data-science
**Author:** Indigo Karasu

---

## 📖 Overview

Transaction data store with merchant enrichment. It turns garbled bank names into real merchants and answers what you spent, and where.

---

## 🔧 Commands

- `<hermes-home>/data/transactions.db` — raw Plaid transaction data
- `<hermes-home>/data/styx.db` — enriched merchant data
- `m.category IN ('restaurant', 'cafe', 'bar', 'food')` for dining
- `m.category IN ('grocery', 'supermarket', 'food_store')` for food shopping
- **`query.py --health-check` does not exist** — Use inline Python to verify DB integrity instead.
- **`llm_resolve.py` does NOT work in cron/background context** — The script calls `hermes ask --no-stream` via subprocess, which returns no output when there is no interactive session.
- `STYX_HOME_CITY` names your city, for merchants that have none. It is empty by default.
- `taste_full_enrich.py` may report "Failed: N" for items that need LLM resolution. This is a known cron limitation (`llm_resolve.py` calls `hermes ask` which returns no output without an interactive session). Items will be retried on the next non-cron enrichment run.

---

## 🔒 What it sends, and where

The bank sync talks to Plaid. Enrichment sends merchant names to Google Places, to the SearXNG search server you choose, and to the model your agent uses, which also gets the amount. `SKILL.md` lists it step by step. You can run any step alone, and searching or querying sends nothing.

---

## 🔌 Use it from any agent

Styx needs its own setup to fetch and enrich transactions, but anything can read them. This prints matching payments, merchants, totals and receipts as JSON and changes nothing:

```bash
python3 scripts/styx_connector.py search '{"query": "pottery"}' --options '{"transactions": "/path/to/transactions.db"}'
```

It uses the enriched names from `styx.db` in the same folder; name another place with `"merchants"`. To keep an account out of it, add `"skip_accounts": ["Name of the account"]`. It never reads the bank sign-ins, account numbers or balances.

You can ask for a sum: `"how much did I spend on pottery in 2031"`, `"groceries in March 2031"`, or `"what did I buy at the garden shop in March"` when Styx has the receipt. A total is what you paid to merchants, less refunds. It leaves out card bills, transfers between your own accounts and loan payments, and says how much that was. Here are [the rules](references/query-api.md#totals-from-the-connector).

The other methods are `get`, `changes`, `health` and `describe`. They are the connector interface of [Chronicle](https://github.com/indigokarasu/chronicle-agent-context-and-memory/blob/main/docs/connectors.md), so Chronicle can search your spending together with everything else it knows, from Hermes, Claude or any other agent. Styx works without Chronicle.

---

## 📊 Outputs

See `SKILL.md` for outputs, journals, and persistence rules.

---

## 📄 Files

| File | Purpose |
|---|---|
| `SKILL.md` | Skill definition |
| `references/` | Supporting documentation |
| `scripts/` | Helper scripts |


## 📚 Documentation

Read `SKILL.md` for operational details, schemas, and validation rules.

Read `references/` for detailed specifications and examples.


---

## 📄 License

MIT License.
