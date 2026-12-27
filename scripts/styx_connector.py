#!/usr/bin/env python3
"""Styx as a connector: read transactions and merchants from any agent, with or without Chronicle.

A record is one transaction, under the merchant's real name, or one merchant with what was
spent there. It only reads: both databases are opened read-only. The table with the bank
sign-ins is never read, and neither are account numbers or balances. Standard library only.

From a shell (or any agent that can run a command):

    python3 scripts/styx_connector.py search '{"query": "pottery"}' --options '{"transactions": "/path/to/transactions.db"}'

From Chronicle, name this file as a connector. The methods are its connector interface,
version 1: https://github.com/indigokarasu/chronicle-agent-context-and-memory/blob/main/docs/connectors.md

Options:
    transactions    transactions.db; default $STYX_TRANSACTIONS_DB, else $HERMES_HOME/data/transactions.db
    merchants       styx.db; default $STYX_DB, else beside transactions.db. Without it, a
                    transaction keeps the name the bank gave it
    skip_accounts   names of accounts to leave out of everything
"""
import argparse
import json
import math
import os
import re
import sqlite3
import sys
from pathlib import Path


def default_db():
    home = Path(os.environ.get("HERMES_HOME") or "~/.hermes").expanduser()
    root = home.parent.parent if home.parent.name == "profiles" else home
    return os.environ.get("STYX_TRANSACTIONS_DB") or str(root / "data" / "transactions.db")


def words_of(value) -> str:
    """A category as words: some rows hold a JSON list, some a plain name."""
    text = str(value or "")
    return " ".join(re.findall(r"\w+", text.replace("_", " "))) if text not in ("null", "[]") else ""


class Styx:
    def __init__(self, options):
        self.transactions = Path(options.get("transactions") or default_db()).expanduser()
        self.merchants = Path(options.get("merchants") or os.environ.get("STYX_DB") or
                              self.transactions.with_name("styx.db")).expanduser()
        self.skip = [str(a).lower() for a in options.get("skip_accounts") or []]

    def _db(self):
        if not self.transactions.is_file():
            raise FileNotFoundError("transactions.db is not there")
        c = sqlite3.connect(self.transactions.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA query_only=1")
        if self.merchants.is_file():
            c.execute("ATTACH DATABASE ? AS s", (self.merchants.resolve().as_uri() + "?mode=ro",))
        else:
            c.execute("ATTACH DATABASE ':memory:' AS s")
        return c

    @staticmethod
    def _has(c, table) -> bool:
        return c.execute("SELECT 1 FROM s.sqlite_master WHERE name=?", (table,)).fetchone() is not None

    def _rows(self, c) -> list:
        """Every transaction with its merchant, as plain dictionaries."""
        linked = self._has(c, "transaction_merchants") and self._has(c, "merchants")
        have = {r[1] for r in c.execute("PRAGMA table_info(transactions)")}
        cols = ["t." + k if k in have else "NULL AS " + k for k in (
            "transaction_id", "amount", "currency", "date", "name", "merchant_name", "category",
            "personal_finance_category", "pending", "created_at", "loc_city", "loc_region")]
        skip, args = "", []
        if self.skip:
            skip = " WHERE t.account_id NOT IN (SELECT account_id FROM accounts WHERE lower(name) IN (%s))" % ",".join("?" * len(self.skip))
            args = self.skip
        out = [dict(r) for r in c.execute("SELECT %s FROM transactions t%s" % (", ".join(cols), skip), args)]
        merchant = {}
        if linked:
            merchant = {r["transaction_id"]: dict(r) for r in c.execute(
                "SELECT x.transaction_id, m.id, m.name, m.category, m.subcategory, m.address, m.city, m.state, m.website, m.updated_at "
                "FROM s.transaction_merchants x JOIN s.merchants m ON m.id = x.merchant_id ORDER BY coalesce(x.is_primary, 0)")}
        items = {}
        if self._has(c, "receipt_line_items"):
            for r in c.execute("SELECT transaction_id, product_name, price FROM s.receipt_line_items WHERE product_name > '' ORDER BY id"):
                items.setdefault(r[0], []).append(r[1] + (" (%.2f)" % r[2] if r[2] is not None else ""))
        for r in out:
            r["m"], r["items"] = merchant.get(r["transaction_id"]), items.get(r["transaction_id"], [])
        return out

    @staticmethod
    def _transaction(r) -> dict:
        m = r["m"] or {}
        title = m.get("name") or r["merchant_name"] or r["name"] or "(no name)"
        amount = float(r["amount"] or 0)
        lines = ["%s %.2f %s on %s%s" % ("paid" if amount >= 0 else "received", abs(amount), r["currency"] or "", r["date"],
                                         " (pending)" if r["pending"] else "")]
        kind = words_of(m.get("category")) or words_of(r["category"]) or words_of(r["personal_finance_category"])
        place = ", ".join(x for x in (m.get("city") or r["loc_city"], m.get("state") or r["loc_region"]) if x)
        for k, v in (("category", kind), ("place", place), ("on the statement", r["name"] if r["name"] != title else ""),
                     ("bought", ", ".join(r["items"][:60]))):
            if v:
                lines.append("%s: %s" % (k, v))
        out = {"id": "transaction:%s" % r["transaction_id"], "type": "transaction", "title": title, "text": "\n".join(lines),
               "when": r["date"], "group": "merchant:%s" % (m.get("id") or title.lower())}
        if r["created_at"]:
            out["updated"] = str(r["created_at"])
        return out

    @staticmethod
    def _merchants(rows) -> list:
        """One record per known merchant that has a transaction."""
        by = {}
        for r in rows:
            if r["m"]:
                by.setdefault(r["m"]["id"], []).append(r)
        out = []
        for mid, rs in by.items():
            m, days = rs[0]["m"], sorted(r["date"] for r in rs)
            spent = {}
            for r in rs:
                spent[r["currency"] or ""] = spent.get(r["currency"] or "", 0) + float(r["amount"] or 0)
            lines = ["%d transactions, %s to %s, %s in all" % (len(rs), days[0], days[-1], " and ".join(
                "%.2f %s" % (v, k) for k, v in sorted(spent.items())))]
            for k, v in (("category", " ".join(filter(None, (words_of(m["category"]), words_of(m["subcategory"]))))),
                         ("address", m["address"] or ", ".join(x for x in (m["city"], m["state"]) if x)), ("website", m["website"])):
                if v:
                    lines.append("%s: %s" % (k, v))
            rec = {"id": "merchant:%d" % mid, "type": "merchant", "title": m["name"], "text": "\n".join(lines), "when": days[-1],
                   "group": "merchant:%d" % mid}
            if re.match(r"\d{4}-\d{2}-\d{2}", str(m["updated_at"] or "")):
                rec["updated"] = str(m["updated_at"])
            out.append(rec)
        return out

    def _all(self) -> list:
        c = self._db()
        try:
            rows = self._rows(c)
        finally:
            c.close()
        return [self._transaction(r) for r in rows] + self._merchants(rows)

    def describe(self):
        return {"interface": 1, "name": "styx", "version": "1.0", "title": "Spending",
                "about": "Bank and card transactions under the merchant's real name, and the merchants themselves.",
                "record_types": ["transaction", "merchant"], "supports": ["describe", "health", "get", "search", "changes"]}

    def health(self):
        rows = self._all()
        return {"ok": True, "records": len(rows), "as_of": max((r["when"] for r in rows), default="")}

    def get(self, id):
        return next((r for r in self._all() if r["id"] == str(id)), None)

    def search(self, query, limit=20, type=None):
        """Records with the words of the query, rare words counting more, then the latest first."""
        words = list(dict.fromkeys(re.findall(r"\w+", str(query).lower())))
        words = [w for w in words if len(w) > 2] or words
        rows = [r for r in self._all() if not type or r["type"] == type]
        hay = [(r["title"].lower(), r["text"].lower()) for r in rows]
        worth = {w: math.log(1 + len(rows) / (1 + sum(w in t or w in b for t, b in hay))) for w in words}
        scored = [(sum(worth[w] * (3 * (w in t) + (w in b)) for w in words), r) for (t, b), r in zip(hay, rows)]
        hits = sorted((x for x in scored if x[0]), key=lambda x: (x[0], x[1]["when"], x[1]["id"]), reverse=True)
        return [r for _s, r in hits[:int(limit)]]

    def changes(self, since=None, limit=100):
        """The full list, by id: a pending transaction is replaced under another id, with no trace of the first."""
        rows = sorted((r for r in self._all() if not since or r["id"] > since), key=lambda r: r["id"])
        page, more = rows[:int(limit)], len(rows) > int(limit)
        return {"records": page, "next": page[-1]["id"] if more else None, "more": more, "full": True}


def connector(options):
    return Styx(options)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Read transactions and merchants as JSON. It never changes one.")
    ap.add_argument("method", choices=["describe", "health", "get", "search", "changes"])
    ap.add_argument("arguments", nargs="?", default="{}", help='a JSON object, such as {"query": "..."} or {"id": "..."}')
    ap.add_argument("--options", default=os.environ.get("STYX_CONNECTOR_OPTIONS", "{}"),
                    help='a JSON object, such as {"transactions": "/path/to/transactions.db"}; default $STYX_CONNECTOR_OPTIONS')
    a = ap.parse_args(argv)
    try:
        out = getattr(connector(json.loads(a.options)), a.method)(**json.loads(a.arguments))
    except (OSError, ValueError, TypeError, sqlite3.Error) as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
