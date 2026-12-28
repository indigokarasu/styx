#!/usr/bin/env python3
"""Styx as a connector: read transactions, merchants, totals and receipts from any agent, with or without Chronicle.

A record is one of these:

    transaction   one payment, under the merchant's real name
    merchant      one merchant, with what was spent there in all, by year and by month
    spending      what was spent in one month or one year, over all or in one category
    receipt       one receipt with its products, also when no payment is linked to it

It only reads: both databases are opened read-only. The table with the bank sign-ins is never
read, and neither are account numbers or balances. Standard library only.

From a shell (or any agent that can run a command):

    python3 scripts/styx_connector.py search '{"query": "pottery"}' --options '{"transactions": "/path/to/transactions.db"}'

From Chronicle, name this file as a connector. The methods are its connector interface,
version 1: https://github.com/indigokarasu/chronicle-agent-context-and-memory/blob/main/docs/connectors.md

Options (any other is refused):
    transactions    transactions.db; default $STYX_TRANSACTIONS_DB, else $HERMES_HOME/data/transactions.db
    merchants       styx.db; default $STYX_DB, else beside transactions.db. Without it, a
                    transaction keeps the name the bank gave it, and there are no receipts
    skip_accounts   names of accounts to leave out of everything

What counts as spent: payments to a merchant, less refunds. Card bills, transfers between the
accounts in the store, loan payments, and money sent by transfer, cash or check without a merchant
are left out, and each total names them. references/query-api.md has the rules.
"""
import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
from datetime import date
from pathlib import Path

OPTIONS = {"transactions", "merchants", "skip_accounts"}
MONTHS = ("January February March April May June July August September October November December").split()
DAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()

# The bank's categories that move money instead of spending it.
MOVES = {"LOAN_PAYMENTS", "LOAN_DISBURSEMENTS", "TRANSFER_IN", "TRANSFER_OUT"}
# Merchant categories that say nothing about what was bought.
NO_SHOP = {"", "transfer", "transfer_in", "transfer_out", "income", "finance", "bank_fees",
           "loan_payments", "loan_disbursements"}
# A payment without a merchant category gets one from the bank's: the first of these found in it.
FROM_BANK = (("supermarket", "supermarket"), ("grocer", "supermarket"), ("coffee", "cafe"),
             ("food and drink", "food"), ("general merchandise", "retail"), ("transportation", "transport"),
             ("general services", "service"), ("entertainment", "entertainment"), ("medical", "medical"),
             ("home improvement", "home"), ("personal care", "personal_care"), ("bank fees", "bank_fees"),
             ("government", "government"), ("rent", "housing"), ("travel", "travel"), ("shops", "retail"),
             ("recreation", "entertainment"), ("healthcare", "medical"), ("service", "service"))
SAME = {"rent_and_utilities": "housing", "takeaway": "meal_takeaway"}
LABEL = {"supermarket": "groceries (supermarket)", "restaurant": "restaurants", "cafe": "coffee and cafes",
         "bakery": "bakeries", "bar": "bars", "food": "other food and drink", "meal_takeaway": "takeaway food",
         "retail": "shopping (retail)", "service": "services", "home": "home improvement",
         "housing": "housing, rent and utilities", "convenience": "convenience stores"}
LEFT_OUT = (("bill", "card bills"), ("own", "transfers between own accounts"), ("loan", "loan payments"),
            ("escrow", "paid out of a loan account"),
            ("sent", "sent by transfer, cash or check with no merchant named"),
            ("came", "came in by transfer, sender not known"))
NOTE = {"refund": "a refund", "bill": "a card bill, not counted as spending",
        "own": "a transfer between own accounts, not counted as spending",
        "loan": "a loan payment, not counted as spending",
        "escrow": "paid out of a loan account, not counted as spending",
        "sent": "sent by transfer, cash or check, not counted as spending",
        "came": "came in by transfer"}
NOT_COUNTED = ("twice", "pending", "awaited")
STOP = set("how much many did does the and for was what when where which with from have has had our you all any "
           "money total altogether".split())
SAY = {"spend": "spen", "spent": "spen", "spending": "spen", "buy": "bought", "purchase": "bought", "purchased": "bought",
       "pay": "paid", "refunded": "refund", "refunds": "refund"}
# Words that say when, or that every total has: the name of a shop or a category counts more.
CONTEXT = {"spen", "bought", "paid"} | {m.lower() for m in MONTHS}


def default_db():
    home = Path(os.environ.get("HERMES_HOME") or "~/.hermes").expanduser()
    root = home.parent.parent if home.parent.name == "profiles" else home
    return os.environ.get("STYX_TRANSACTIONS_DB") or str(root / "data" / "transactions.db")


def words_of(value) -> str:
    """A category as words: some rows hold a JSON list, some a plain name."""
    text = str(value or "")
    return " ".join(re.findall(r"\w+", text.replace("_", " "))) if text not in ("null", "[]") else ""


def day_of(value):
    """The day as a date, or None if it isn't one."""
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def month_in_words(key) -> str:
    """'2031-02' as 'February 2031'; a year stays as it is."""
    return "%s %s" % (MONTHS[int(key[5:7]) - 1], key[:4]) if len(key) > 4 else key


def day_in_words(value, month=True) -> str:
    d = day_of(value)
    if not d:
        return str(value or "")
    return "%s %s" % (DAYS[d.weekday()], d) + (" (%s)" % month_in_words(str(d)) if month else "")


def account_in_words(name) -> str:
    """An account's own name without the digits that banks put into it."""
    return " ".join(w for w in str(name or "").split() if not re.search(r"\d\d|[*\u2022]|\.\.", w)).strip(" -,()")


def money(cents, currency) -> str:
    return ("%s %s" % (format(cents / 100, ",.2f"), currency)).strip()


def times(n, one, many=None) -> str:
    return "%d %s" % (n, one if n == 1 else many or one + "s")


def bank_words(r) -> list:
    """The bank's category from general to detailed; some rows hold a JSON list, some a plain name."""
    text = str(r["category"] or "")
    try:
        found = json.loads(text) if text[:1] == "[" else [text]
    except ValueError:
        found = [text]
    return [str(x).lower() for x in found if x and x != "null"]


def products_of(name, price) -> list:
    """[(product, price)] of one receipt line.

    Receipts that arrive as one long line leave several products in one name, each with its price, tax
    letter and code: 'OAT BAR $1.99 E012345678905 GREEN TEA'. The line's own price is the last one's.
    What the line before left at the start (its deposit, its '2 @ $1.50') is dropped.
    """
    parts, at, text = [], 0, str(name or "")
    for m in re.finditer(r"\$(\d+\.\d\d)\s+[ET]{1,2}(?=[\s\d])", text):
        parts.append((text[at:m.start()], float(m.group(1))))
        at = m.end()
    parts.append((text[at:], price))
    out = []
    for part, cost in parts:
        part = re.sub(r"^\s*(?:[ET]{1,2}\s+)?(?:[A-Z]+\s+)?DEPOS\w*\s+\d*\.\d\d\s*", "", part)
        part = re.sub(r"^\s*(?:\d+|[\d.]*\s*lb)?\s*@\s*\$\d+\.\d\d(?:/lb)?\s*", "", part)
        part = re.sub(r"^\s*(?:[ET]{1,2}|[A-Z]{3,})?\s?\d{4,15}\s+", "", part)
        part = " ".join(part.split())
        out.append((part if re.search(r"[^\W\d_]{2}", part) else "(name missing)", cost))
    return out


class Tally:
    """Money added up in whole cents, each currency and each kind apart."""

    def __init__(self, rows):
        self.sums, self.counts = {}, {}
        for r in rows:
            key = (r["currency"], r["as"])
            self.sums[key] = self.sums.get(key, 0) + abs(r["cents"])
            self.counts[key] = self.counts.get(key, 0) + 1

    def _each(self, kind, say) -> str:
        return " and ".join(say(self.sums[c, k], c, self.counts[c, k]) for c, k in sorted(self.sums) if k == kind)

    def net(self) -> dict:
        """What was spent, less refunds, by currency."""
        out = {}
        for (c, k), v in self.sums.items():
            if k in ("spend", "refund"):
                out[c] = out.get(c, 0) + (v if k == "spend" else -v)
        return out

    def spent(self) -> str:
        said = []
        for c, net in sorted(self.net().items()):
            paid, back = self.sums.get((c, "spend"), 0), self.sums.get((c, "refund"), 0)
            n, m = self.counts.get((c, "spend"), 0), self.counts.get((c, "refund"), 0)
            text = "spent %s in %s" % (money(net, c), times(n, "payment"))
            if m and net >= 0:
                text += " (paid %s, %s came back in %s)" % (money(paid, c), money(back, c), times(m, "refund"))
            elif m:
                text = "nothing spent: paid %s in %s, and %s came back in %s" % (
                    money(paid, c), times(n, "payment"), money(back, c), times(m, "refund"))
            said.append(text)
        return " and ".join(said)

    def short(self) -> str:
        """'612.40 USD (9)': the net sum and the number of payments."""
        return " and ".join("%s (%d)" % (money(v, c), self.counts.get((c, "spend"), 0)) for c, v in sorted(self.net().items()))

    def received(self) -> str:
        return self._each("received", lambda v, c, n: "received %s in %s" % (money(v, c), times(n, "payment")))

    def left_out(self) -> str:
        said = [(name, self._each(kind, lambda v, c, n: "%s (%d)" % (money(v, c), n))) for kind, name in LEFT_OUT]
        return "; ".join("%s %s" % x for x in said if x[1])

    def pending(self) -> str:
        said = [self._each(kind, lambda v, c, n: "%s %s (%d)" % (name, money(v, c), n))
                for kind, name in (("pending", "paid"), ("awaited", "coming in"))]
        return "; ".join(x for x in said if x)

    def parts(self) -> str:
        """Everything in one line, for a merchant."""
        left = self.left_out()
        return "; ".join(x for x in (self.spent(), self.received(), left and "not counted as spending: " + left) if x)


class Styx:
    def __init__(self, options):
        options = options or {}
        unknown = set(options) - OPTIONS
        if unknown:  # a misspelt skip_accounts must not pass in silence
            raise ValueError("unknown option: " + ", ".join(sorted(unknown)))
        self.transactions = Path(options.get("transactions") or default_db()).expanduser()
        self.merchants = Path(options.get("merchants") or os.environ.get("STYX_DB") or
                              self.transactions.with_name("styx.db")).expanduser()
        skip = options.get("skip_accounts") or []
        self.skip = {str(a).strip().lower() for a in ([skip] if isinstance(skip, str) else skip)}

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
    def _table(c, where, table, columns, order="") -> list:
        """The named columns of a table as dictionaries; None for a column that isn't there, [] without the table."""
        have = {r[1] for r in c.execute("PRAGMA %s.table_info(%s)" % (where, table))}
        if not have:
            return []
        cols = [k if k in have else "NULL AS " + k for k in columns.split()]
        return [dict(r) for r in c.execute("SELECT %s FROM %s.%s%s" % (", ".join(cols), where, table, order))]

    def _read(self):
        """(transactions, those of skipped accounts, receipt lines), each transaction sorted into what it is."""
        c = self._db()
        try:
            rows = self._table(c, "main", "transactions", "transaction_id account_id amount currency date name merchant_name "
                               "category personal_finance_category pending created_at loc_city loc_region")
            if not rows:
                c.execute("SELECT 1 FROM transactions")  # an error, not an empty store, when the table isn't there
            accounts = {a["account_id"]: a for a in self._table(c, "main", "accounts", "account_id name type currency")}
            if self.skip and rows and not accounts:
                raise ValueError("skip_accounts is set, but the store names no accounts")
            merchants = {m["id"]: m for m in self._table(
                c, "s", "merchants", "id name category subcategory address city state website updated_at")}
            links = self._table(c, "s", "transaction_merchants", "id transaction_id merchant_id is_primary")
            lines = self._table(c, "s", "receipt_line_items", "id transaction_id message_id receipt_number merchant_name "
                                "source_receipt_date product_name price created_at", " ORDER BY id")
        finally:
            c.close()
        merchant = {x["transaction_id"]: merchants[x["merchant_id"]] for x in
                    sorted(links, key=lambda x: (x["is_primary"] or 0, x["id"] or 0)) if x["merchant_id"] in merchants}
        items = {}
        for x in lines:
            if x["product_name"]:
                items.setdefault(x["transaction_id"], []).extend(products_of(x["product_name"], x["price"]))
        for r in rows:
            account = accounts.get(r["account_id"]) or {"name": "", "type": "", "currency": ""}
            r["m"], r["items"] = merchant.get(r["transaction_id"]), items.get(r["transaction_id"], [])
            r["account"], r["type"] = str(account["name"] or ""), str(account["type"] or "").lower()
            r["currency"] = r["currency"] or account["currency"] or ""
            r["cents"], r["day"] = round(float(r["amount"] or 0) * 100), day_of(r["date"])
            r["bank"] = bank_words(r)
        self._sort(rows)
        skipped = [r for r in rows if r["account"].strip().lower() in self.skip] if self.skip else []
        gone = {r["transaction_id"] for r in skipped}
        return [r for r in rows if r["transaction_id"] not in gone], skipped, lines

    # What a transaction is ------------------------------------------------------------------

    @staticmethod
    def _sort(rows):
        """Give every transaction one word for what it is, in r["as"], so that each counts once.

        spend, refund, received; bill, own, loan, escrow, sent, came (left out of spending, and named);
        pending, awaited (not posted yet, paid or coming in); twice (the other half of a transfer, a pending
        one that has been posted since, one of no amount or no day), which is counted nowhere.
        """
        newest = max((r["day"] for r in rows if r["day"] and not r["pending"]), default=None)
        posted, out, into = {}, {}, {}
        for r in rows:
            r["as"] = ""
            first, pfc = (r["bank"] or [""])[0], str(r["personal_finance_category"] or "")
            r["moves"] = pfc in MOVES or (pfc in ("", "OTHER", "INCOME", "BANK_FEES") and first.startswith(("transfer", "payment")))
            if not r["cents"] or not r["day"]:
                r["as"] = "twice"
            elif not r["pending"]:
                posted.setdefault((r["account_id"], r["cents"]), []).append(r["day"])
                if r["moves"]:
                    (out if r["cents"] > 0 else into).setdefault((r["currency"], abs(r["cents"])), []).append(r)
        # A transfer shows up in both accounts: the same amount, within five days.
        near = [(abs((b["day"] - a["day"]).days), a, b) for key in out if key in into for a in out[key] for b in into[key]
                if a["account_id"] != b["account_id"]]
        near.sort(key=lambda x: (x[0], str(x[1]["transaction_id"]), str(x[2]["transaction_id"])))
        for days, a, b in near:
            if days <= 5 and not a["as"] and not b["as"]:
                a["as"], b["as"] = {"credit": "bill", "loan": "loan"}.get(b["type"], "own"), "twice"
                b["other"] = a["as"]
        for r in rows:
            if r["as"]:
                continue
            if r["pending"]:
                later = [(d - r["day"]).days for d in posted.get((r["account_id"], r["cents"]), [])]
                old = newest and (newest - r["day"]).days > 14
                r["as"] = "twice" if old or any(0 <= n <= 14 for n in later) else "pending" if r["cents"] > 0 else "awaited"
            else:
                r["as"] = Styx._kind(r)
        # Money back from a merchant that was paid at least as much before is a refund, whatever the bank calls it.
        paid = Styx._by((r for r in rows if r["as"] == "spend" and r["m"]), lambda r: r["m"]["id"])
        for r in rows:
            if r["as"] == "received" and r["m"] and any(
                    p["day"] <= r["day"] and p["cents"] >= -r["cents"] for p in paid.get(r["m"]["id"], [])):
                r["as"] = "refund"

    @staticmethod
    def _kind(r) -> str:
        paid, pfc, words = r["cents"] > 0, str(r["personal_finance_category"] or ""), " / ".join(r["bank"])
        shop = ((r["m"] or {}).get("category") or "other").lower() not in NO_SHOP | {"other"}
        if r["type"] == "loan":
            return "escrow" if paid else "loan"
        if r["type"] == "investment":
            return "own"
        if r["type"] == "credit" and not paid and (
                (pfc.startswith("LOAN_")) or re.search(r"payment.*(thank|received)|autopay", str(r["name"] or "").lower())):
            return "bill"
        if r["moves"]:
            if "credit card" in words:
                return "bill"
            named = r["bank"] and not r["bank"][0].startswith(("transfer", "payment")) and "financial" not in words
            if shop or named:
                return "spend" if paid else "refund"
            if paid:
                return "loan" if pfc == "LOAN_PAYMENTS" else "sent"
            return "came" if pfc == "TRANSFER_IN" and r["type"] != "credit" else "received"
        if paid:
            return "spend"
        if pfc in ("INCOME", "OTHER", "") and (r["type"] != "credit" or words.startswith(("interest", "tax")) or not words):
            return "refund" if shop else "received"
        return "refund"

    @staticmethod
    def _category(r) -> str:
        own = ((r["m"] or {}).get("category") or "").strip().lower()
        if own in NO_SHOP:
            text = " / ".join(r["bank"][::-1] + [words_of(r["personal_finance_category"]).lower()])
            bank = words_of(r["personal_finance_category"]).lower()
            hint = next((v for k, v in FROM_BANK[:3] if k in text), None)
            own = hint or next((v for k, v in FROM_BANK if k in bank), None) or next((v for k, v in FROM_BANK if k in text), "other")
        return SAME.get(own, own)

    # Records ----------------------------------------------------------------------------------

    @staticmethod
    def _title(r) -> str:
        return (r["m"] or {}).get("name") or r["merchant_name"] or r["name"] or "(no name)"

    @staticmethod
    def _group(r) -> str:
        return "merchant:%s" % ((r["m"] or {}).get("id") or Styx._title(r).lower())

    @staticmethod
    def _transaction(r) -> dict:
        m, title = r["m"] or {}, Styx._title(r)
        paid = r["cents"] >= 0
        lines = ["%s %.2f %s on %s%s" % ("paid" if paid else "received", abs(r["cents"]) / 100, r["currency"], day_in_words(r["date"]),
                                         " (pending)" if r["pending"] else "")]
        kind = words_of(m.get("category")) or words_of(r["category"]) or words_of(r["personal_finance_category"])
        place = ", ".join(x for x in (m.get("city") or r["loc_city"], m.get("state") or r["loc_region"]) if x)
        for k, v in (("this is", NOTE.get(r.get("other") or r["as"])), ("paid with" if paid else "received on", account_in_words(r["account"])),
                     ("category", kind), ("place", place), ("on the statement", r["name"] if r["name"] != title else ""),
                     ("bought", ", ".join(n + (" (%.2f)" % p if p is not None else "") for n, p in r["items"][:60]))):
            if v:
                lines.append("%s: %s" % (k, v))
        out = {"id": "transaction:%s" % r["transaction_id"], "type": "transaction", "title": title, "text": "\n".join(lines),
               "group": Styx._group(r)}
        if r["day"]:
            out["when"] = str(r["date"])
        if r["created_at"]:
            out["updated"] = str(r["created_at"])
        return out

    @staticmethod
    def _by(rows, key) -> dict:
        out = {}
        for r in rows:
            out.setdefault(key(r), []).append(r)
        return out

    @staticmethod
    def _begins(rows) -> tuple:
        """(note, day): from when on every account has payments. Totals from before that day may miss some."""
        first = {}
        for r in rows:
            if r["day"] and r["type"] not in ("loan", "investment"):
                first[r["account_id"]] = min(r["day"], first.get(r["account_id"], r["day"]))
        if not first:
            return "", ""
        a, b = str(min(first.values())), str(max(first.values()))
        return ("the accounts in the store start at different times, from %s to %s" % (a, b) if a != b else
                "the store starts on %s" % a), b

    @staticmethod
    def _merchants(rows, begins) -> list:
        """One record per known merchant that has a transaction.

        It is not in the group of its payments: a search shows one record of a group, and that could be
        a single payment when the question was about the sum.
        """
        out = []
        for mid, rs in Styx._by((r for r in rows if r["m"] and r["day"]), lambda r: r["m"]["id"]).items():
            m, days = rs[0]["m"], sorted(str(r["day"]) for r in rs)
            counted = [r for r in rs if r["as"] not in NOT_COUNTED]
            years = Styx._by(counted, lambda r: str(r["day"])[:4])
            months = Styx._by(counted, lambda r: str(r["day"])[:7])
            lines = ["%s, in all: %s" % (m["name"], Tally(counted).parts() or "nothing counted yet"),
                     "first on %s, last on %s" % (day_in_words(days[0], False), day_in_words(days[-1], False))
                     if days[0] != days[-1] else "on %s" % day_in_words(days[0], False)]
            lines += ["%s: %s" % (y, Tally(years[y]).parts()) for y in sorted(years, reverse=True)]
            if len(months) > 1:
                lines += ["%s: %s" % (month_in_words(k), Tally(months[k]).parts()) for k in sorted(months, reverse=True)[:12]]
            waiting = Tally(rs).pending()
            for k, v in (("pending, not counted yet", waiting),
                         ("category", " ".join(filter(None, (words_of(m["category"]), words_of(m["subcategory"]))))),
                         ("address", m["address"] or ", ".join(x for x in (m["city"], m["state"]) if x)), ("website", m["website"]),
                         ("may be incomplete", begins[0] if days[0][:4] + "-01-01" < begins[1] else "")):
                if v:
                    lines.append("%s: %s" % (k, v))
            rec = {"id": "merchant:%d" % mid, "type": "merchant", "title": m["name"], "text": "\n".join(lines), "when": days[-1]}
            if re.match(r"\d{4}-\d{2}-\d{2}", str(m["updated_at"] or "")):
                rec["updated"] = str(m["updated_at"])
            out.append(rec)
        return out

    @staticmethod
    def _spending(rows, begins) -> list:
        """What was spent in each month and each year, over all and in each category."""
        counted = [r for r in rows if r["as"] != "twice"]
        newest = max((str(r["day"]) for r in counted if r["as"] not in NOT_COUNTED), default="")
        shopped = ("spend", "refund")

        def most(rs, key, limit):
            """The largest first: 'groceries 612.40 USD (9), restaurants ...'"""
            sums = [(k, Tally(v)) for k, v in Styx._by((r for r in rs if r["as"] in shopped), key).items()]
            sums.sort(key=lambda x: (-max(x[1].net().values()), x[0]))
            return ", ".join("%s %s" % (k, t.short()) for k, t in sums[:limit])

        def label(category):
            return LABEL.get(category) or words_of(category)

        out = []
        for size in (4, 7):
            for period, rs in Styx._by(counted, lambda r: str(r["day"])[:size]).items():
                said, shops = month_in_words(period), [r for r in rs if r["as"] in shopped]
                open_ = "not over yet, counted up to the last payment in the store" if newest[:size] <= period else ""
                early = begins[0] if (period + "-01-01")[:10] < begins[1] else ""
                for category, cs in [(None, rs)] + sorted(Styx._by(shops, Styx._category).items()):
                    tally, name = Tally(cs), "all spending" if category is None else label(category)
                    lines = ["%s, %s: %s" % (name, said, tally.spent() or "nothing spent")]
                    if size == 4:
                        by = Styx._by((r for r in cs if r["as"] in shopped), lambda r: str(r["day"])[:7])
                        lines += ["%s: %s" % (month_in_words(k), Tally(by[k]).spent()) for k in sorted(by, reverse=True)]
                    lines += ["%s: %s" % (k, v) for k, v in (
                        ("by category", most(cs, lambda r: label(Styx._category(r)), 60) if category is None else ""),
                        ("most at", most(cs, Styx._title, 5) if category else ""),  # a shop's name belongs to its own record
                        ("money in", tally.received()),
                        ("not counted as spending", tally.left_out()),
                        ("pending, not counted yet", tally.pending()),
                        ("this %s" % ("year" if size == 4 else "month"), open_), ("may be incomplete", early)) if v]
                    out.append({"id": "spending:" + period + (":" + category if category else ""), "type": "spending",
                                "title": "%s, %s" % ("Spending" if category is None else name[:1].upper() + name[1:], said),
                                "text": "\n".join(lines), "when": (period + "-01-01")[:10]})
                    if size == 7:  # the months of one year count as one result, so that they don't hide the year
                        out[-1]["group"] = "spending:%s:months%s" % (period[:4], ":" + category if category else "")
        return out

    def _receipts(self, rows, skipped, lines) -> list:
        """One record per receipt. One that was mailed twice is listed once, with the fuller list of products."""
        payment, gone = {r["transaction_id"]: r for r in rows}, {r["transaction_id"] for r in skipped}
        best = {}
        for (mail, number, tid), xs in self._by(lines, lambda x: (x["message_id"], x["receipt_number"], x["transaction_id"] or "")).items():
            paid = payment.get(tid)
            shop = xs[0]["merchant_name"] or (paid and self._title(paid)) or "a shop"
            day = day_of(xs[0]["source_receipt_date"]) or (paid and paid["day"])
            if tid in gone or not (mail or number or tid) or self._maybe_skipped(shop, day, paid, skipped):
                continue
            key = (shop, number, day) if number else (shop, mail or tid, day)
            if key not in best or len(xs) > len(best[key][0]):
                best[key] = (xs, mail, tid, paid)
        out = []
        for (shop, number, day), (xs, mail, tid, paid) in best.items():
            goods = [g for x in xs for g in products_of(x["product_name"], x["price"])]
            text = ["bought at %s%s: %s" % (shop, " on " + day_in_words(day) if day else "", times(len(goods), "product"))]
            text += [n + (", %.2f" % p if p is not None else "") for n, p in goods]
            text.append("the products listed add up to %s, not the amount paid: tax, deposits, discounts and unread lines are not in it"
                        % format(sum(round(p * 100) for _n, p in goods if p is not None) / 100, ",.2f"))
            if paid:
                account = account_in_words(paid["account"])
                text.append("paid: %s%s" % (money(paid["cents"], paid["currency"]), " with " + account if account else ""))
            rec = {"id": "receipt:" + hashlib.sha256(("%s|%s" % (shop, number)).encode()).hexdigest()[:20], "type": "receipt",
                   "title": "Receipt from %s%s" % (shop, ", " + str(day) if day else ""), "text": "\n".join(text)}
            if day:
                rec["when"] = str(day)
            changed = max(str(x["created_at"] or "") for x in xs)
            if day_of(changed):
                rec["updated"] = changed
            out.append(rec)
        return out

    def _maybe_skipped(self, shop, day, paid, skipped) -> bool:
        """A receipt without a payment doesn't say which account paid: leave it out if a skipped one paid there that week."""
        word = next(iter(re.findall(r"\w{3,}", shop.lower())), "")
        return not paid and any(r["day"] and (not day or abs((r["day"] - day).days) <= 3) and
                                word in " ".join(str(x or "").lower() for x in (self._title(r), r["merchant_name"], r["name"]))
                                for r in skipped)

    def _all(self, read=None, only=None) -> list:
        """Every record, or those of one type."""
        rows, skipped, lines = read or self._read()
        begins = self._begins(rows)
        make = {"transaction": lambda: [self._transaction(r) for r in rows], "merchant": lambda: self._merchants(rows, begins),
                "spending": lambda: self._spending(rows, begins), "receipt": lambda: self._receipts(rows, skipped, lines)}
        return [r for kind, records in make.items() if only in (None, kind) for r in records()]

    # The interface ------------------------------------------------------------------------------

    def describe(self):
        return {"interface": 1, "name": "styx", "version": "1.1", "title": "Spending",
                "about": "Bank and card payments under the merchant's real name, what was spent at each merchant, by month, "
                         "year and category, and receipts with their products.",
                "record_types": ["transaction", "merchant", "spending", "receipt"], "suggest": {"by_date": True},
                "supports": ["describe", "health", "get", "search", "changes"]}

    def health(self):
        read = self._read()
        rows, skipped, _lines = read
        days = [str(r["day"]) for r in rows if r["day"]]
        out = {"ok": True, "records": len(self._all(read)), "as_of": max(days, default=""),
               "coverage": {"unnamed": sum(not r["m"] for r in rows)}}
        if days:
            out["coverage"]["from"] = min(days)
        if self.skip:
            out["coverage"]["left_out"] = len(skipped)
            missing = len(self.skip - {r["account"].strip().lower() for r in skipped})
            if missing:
                out["detail"] = "%s in skip_accounts matched no payment: check the spelling" % times(missing, "name")
        return out

    def get(self, id):
        return next((r for r in self._all(only=str(id).split(":")[0]) if r["id"] == str(id)), None)

    def search(self, query, limit=20, type=None):
        """Records with the words of the query, rare words counting more, then the latest first.

        Of two records with the same words, the one whose title says less that wasn't asked for comes
        first: the year for "groceries in 2031", and the month only when a month is named.
        """
        words = [SAY.get(w, w) for w in re.findall(r"\w+", str(query).lower())]
        words = list(dict.fromkeys(words))
        words = [w for w in words if len(w) > 2 and w not in STOP] or words
        rows = self._all(only=type or None)
        hay = [(r["title"].lower(), r["text"].lower()) for r in rows]
        worth = {w: math.log(1 + len(rows) / (1 + sum(w in t or w in b for t, b in hay))) for w in words}
        scored = []
        for (t, b), r in zip(hay, rows):
            in_title = re.findall(r"\w+", t)
            asked = sum(any(w in x for w in words) for x in in_title) / (len(in_title) or 1)
            points = sum(worth[w] * ((w in t or w in b) if w in CONTEXT or re.fullmatch(r"\d{4}", w) else 3 * (w in t) + (w in b))
                         for w in words)
            scored.append((points * (1 + asked), r))
        hits = sorted((x for x in scored if x[0]), key=lambda x: (x[0], x[1].get("when", ""), x[1]["id"]), reverse=True)
        return [r for _s, r in hits[:int(limit)]]

    def changes(self, since=None, limit=100):
        """The full list, by id: a pending transaction is replaced under another id, with no trace of the first."""
        rows = sorted((r for r in self._all() if not since or r["id"] > since), key=lambda r: r["id"])
        page, more = rows[:int(limit)], len(rows) > int(limit)
        return {"records": page, "next": page[-1]["id"] if more else None, "more": more, "full": True}


def connector(options):
    return Styx(options)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Read transactions, merchants, totals and receipts as JSON. It never changes one.")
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
