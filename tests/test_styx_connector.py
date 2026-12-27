"""The connector: what it returns, what it never touches, and that it keeps to Chronicle's interface.

The databases are made up. The last test needs a copy of the Chronicle repository, named in
CHRONICLE_REPO, and is skipped without one.
"""
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import styx_connector  # noqa: E402

BANK = """
CREATE TABLE plaid_items(id INTEGER PRIMARY KEY, access_token TEXT);
INSERT INTO plaid_items VALUES(1, 'made-up-bank-key');
CREATE TABLE accounts(id INTEGER PRIMARY KEY, account_id TEXT, name TEXT, mask TEXT, current_balance REAL);
INSERT INTO accounts VALUES(1, 'a1', 'Everyday', '9876', 1234.56), (2, 'a2', 'Private card', '5432', 1);
CREATE TABLE transactions(id INTEGER PRIMARY KEY, account_id TEXT, transaction_id TEXT UNIQUE, amount REAL, currency TEXT, date TEXT,
  name TEXT, merchant_name TEXT, category TEXT, personal_finance_category TEXT, pending INTEGER, created_at TEXT, loc_city TEXT, loc_region TEXT);
INSERT INTO transactions VALUES
 (1, 'a1', 't1', 24.5, 'USD', '2031-01-05', 'SQ *PTTRY 0042', NULL, 'null', 'GENERAL_MERCHANDISE', 0, '2031-01-06 08:00:00', 'Fakeville', 'CA'),
 (2, 'a1', 't2', 30, 'USD', '2031-02-05', 'SQ *PTTRY 0042', NULL, '["Shops", "Arts"]', NULL, 0, '2031-02-06 08:00:00', NULL, NULL),
 (3, 'a1', 't3', -12, 'USD', '2031-02-07', 'REFUND TEAHOUSE', 'Oolong House', NULL, 'FOOD_AND_DRINK', 1, '2031-02-07 08:00:00', NULL, NULL),
 (4, 'a2', 't4', 99, 'USD', '2031-02-08', 'SECRET GIFT', NULL, NULL, NULL, 0, '2031-02-08 08:00:00', NULL, NULL);
"""
STYX = """
CREATE TABLE merchants(id INTEGER PRIMARY KEY, name TEXT, category TEXT, subcategory TEXT, address TEXT, city TEXT, state TEXT, website TEXT, updated_at TEXT);
INSERT INTO merchants VALUES(7, 'Example Pottery', 'art_supply', NULL, '1 Kiln Lane, Fakeville', 'Fakeville', 'CA', 'pottery.example', '2031-01-07 00:00:00'),
 (8, 'Nobody Paid Here', 'x', NULL, NULL, NULL, NULL, NULL, NULL);
CREATE TABLE transaction_merchants(id INTEGER PRIMARY KEY, transaction_id TEXT, merchant_id INTEGER, is_primary INTEGER);
INSERT INTO transaction_merchants VALUES(1, 't1', 7, 1), (2, 't2', 7, 1), (3, 'gone', 7, 1);
CREATE TABLE receipt_line_items(id INTEGER PRIMARY KEY, transaction_id TEXT, product_name TEXT, price REAL);
INSERT INTO receipt_line_items VALUES(1, 't1', 'Blue glaze', 9.5), (2, 't1', 'Sponge', NULL);
"""


class TestStyxConnector(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.options = {"transactions": os.path.join(tmp.name, "transactions.db"), "merchants": os.path.join(tmp.name, "styx.db")}
        for path, sql in ((self.options["transactions"], BANK), (self.options["merchants"], STYX)):
            c = sqlite3.connect(path)
            c.executescript(sql)
            c.close()
        self.styx = styx_connector.connector(self.options)

    def test_a_transaction(self):
        r = self.styx.get("transaction:t1")
        self.assertEqual((r["title"], r["when"], r["group"]), ("Example Pottery", "2031-01-05", "merchant:7"))
        for part in ("paid 24.50 USD on 2031-01-05", "category: art supply", "place: Fakeville, CA", "on the statement: SQ *PTTRY 0042",
                     "bought: Blue glaze (9.50), Sponge"):
            self.assertIn(part, r["text"])
        r = self.styx.get("transaction:t3")
        self.assertEqual(r["title"], "Oolong House")
        self.assertIn("received 12.00 USD on 2031-02-07 (pending)\ncategory: FOOD AND DRINK", r["text"])

    def test_a_merchant(self):
        r = self.styx.get("merchant:7")
        self.assertIn("2 transactions, 2031-01-05 to 2031-02-05, 54.50 USD in all", r["text"])
        self.assertIn("address: 1 Kiln Lane, Fakeville", r["text"])
        self.assertIsNone(self.styx.get("merchant:8"))

    def test_search(self):
        self.assertEqual([r["id"] for r in self.styx.search("blue glaze")], ["transaction:t1"])
        self.assertEqual({r["id"] for r in self.styx.search("pottery")}, {"transaction:t1", "transaction:t2", "merchant:7"})
        self.assertEqual([r["id"] for r in self.styx.search("pottery", type="merchant")], ["merchant:7"])
        self.assertEqual(self.styx.search("?!"), [])

    def test_nothing_of_the_bank_sign_in_or_the_account(self):
        everything = json.dumps([self.styx.changes(None, 500), self.styx.describe(), self.styx.health()])
        for secret in ("made-up-bank-key", "9876", "1234.56", "Everyday"):
            self.assertNotIn(secret, everything)

    def test_an_account_left_out_is_nowhere(self):
        self.assertTrue(self.styx.search("secret gift"))
        s = styx_connector.connector({**self.options, "skip_accounts": ["private card"]})
        self.assertEqual((s.search("secret gift"), s.get("transaction:t4")), ([], None))
        self.assertEqual(s.health(), {"ok": True, "records": 4, "as_of": "2031-02-07"})

    def test_without_styx_db_the_bank_names_stay(self):
        s = styx_connector.connector({**self.options, "merchants": "/nowhere/styx.db"})
        self.assertEqual(s.get("transaction:t1")["title"], "SQ *PTTRY 0042")
        self.assertEqual(s.health()["records"], 4)

    def test_from_a_shell(self):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(styx_connector.main(["search", '{"query": "oolong"}', "--options", json.dumps(self.options)]), 0)
        self.assertEqual(json.loads(out.getvalue())[0]["title"], "Oolong House")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(styx_connector.main(["health", "--options", '{"transactions": "/nowhere"}']), 1)

    def test_it_conforms(self):
        repo = os.environ.get("CHRONICLE_REPO", "")
        if not os.path.isfile(os.path.join(repo, "engine", "conformance.py")):
            self.skipTest("set CHRONICLE_REPO to a copy of the Chronicle repository to run this")
        sys.path.insert(0, repo)
        self.addCleanup(sys.path.remove, repo)
        from engine.conformance import check
        self.assertEqual(check(styx_connector.connector, self.options), [])


if __name__ == "__main__":
    unittest.main()
