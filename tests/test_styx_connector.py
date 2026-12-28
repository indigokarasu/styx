"""The connector: what it returns, what it never touches, and that it keeps to Chronicle's interface.

The databases are made up. The last test needs a copy of the Chronicle repository, named in
CHRONICLE_REPO, and is skipped without one.
"""
import io
import json
import os
import re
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
        for part in ("paid 24.50 USD on Sunday 2031-01-05 (January 2031)", "paid with: Everyday", "category: art supply", "place: Fakeville, CA", "on the statement: SQ *PTTRY 0042",
                     "bought: Blue glaze (9.50), Sponge"):
            self.assertIn(part, r["text"])
        r = self.styx.get("transaction:t3")
        self.assertEqual(r["title"], "Oolong House")
        self.assertIn("received 12.00 USD on Friday 2031-02-07 (February 2031) (pending)\nreceived on: Everyday\ncategory: FOOD AND DRINK", r["text"])

    def test_a_merchant(self):
        r = self.styx.get("merchant:7")
        for part in ("Example Pottery, in all: spent 54.50 USD in 2 payments\nfirst on Sunday 2031-01-05, last on Wednesday 2031-02-05\n2031: spent 54.50 USD",
                     "\nFebruary 2031: spent 30.00 USD in 1 payment\nJanuary 2031: spent 24.50 USD in 1 payment\n"):
            self.assertIn(part, r["text"])
        self.assertIn("address: 1 Kiln Lane, Fakeville", r["text"])
        self.assertIsNone(self.styx.get("merchant:8"))

    def test_search(self):
        self.assertEqual([r["id"] for r in self.styx.search("blue glaze", type="transaction")], ["transaction:t1"])
        self.assertEqual({r["type"] for r in self.styx.search("blue glaze")}, {"transaction", "receipt"})
        self.assertLessEqual({"transaction:t1", "transaction:t2", "merchant:7"}, {r["id"] for r in self.styx.search("pottery")})
        self.assertEqual([r["id"] for r in self.styx.search("pottery", type="merchant")], ["merchant:7"])
        self.assertEqual(self.styx.search("?!"), [])

    def test_nothing_of_the_bank_sign_in_or_the_account(self):
        everything = json.dumps([self.styx.changes(None, 500), self.styx.describe(), self.styx.health()])
        for secret in ("made-up-bank-key", "9876", "1234.56", "5432"):
            self.assertNotIn(secret, everything)

    def test_an_account_left_out_is_nowhere(self):
        self.assertTrue(self.styx.search("secret gift"))
        s = styx_connector.connector({**self.options, "skip_accounts": ["private card"]})
        self.assertEqual((s.search("secret gift"), s.get("transaction:t4")), ([], None))
        self.assertNotIn("99.00", json.dumps(s.changes(None, 500)))
        self.assertEqual(s.health(), {"ok": True, "records": 11, "as_of": "2031-02-07",
                                      "coverage": {"unnamed": 1, "from": "2031-01-05", "left_out": 1}})
        s = styx_connector.connector({**self.options, "skip_accounts": "Private card"})  # one name without the list
        self.assertEqual(s.search("secret gift"), [])
        s = styx_connector.connector({**self.options, "skip_accounts": ["privat card"]})
        self.assertIn("1 name in skip_accounts matched no payment", s.health()["detail"])

    def test_a_broken_store_is_an_error_and_not_an_empty_one(self):
        c = sqlite3.connect(self.options["transactions"])
        c.execute("DROP TABLE accounts")
        with self.assertRaises(ValueError):  # nothing would be left out
            styx_connector.connector({**self.options, "skip_accounts": ["Private card"]}).search("gift")
        c.execute("DROP TABLE transactions")
        c.close()
        with self.assertRaises(sqlite3.Error):
            self.styx.changes()

    def test_an_unknown_option_is_refused(self):
        with self.assertRaisesRegex(ValueError, "skip_acounts"):
            styx_connector.connector({**self.options, "skip_acounts": ["Private card"]})

    def test_without_styx_db_the_bank_names_stay(self):
        s = styx_connector.connector({**self.options, "merchants": "/nowhere/styx.db"})
        self.assertEqual(s.get("transaction:t1")["title"], "SQ *PTTRY 0042")
        self.assertEqual({r["type"] for r in s.changes(None, 500)["records"]}, {"transaction", "spending"})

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



# A year's end, with everything that must not be counted twice or at all. Every line is made up.
MORE_BANK = """
CREATE TABLE accounts(id INTEGER PRIMARY KEY, account_id TEXT, name TEXT, type TEXT, currency TEXT);
INSERT INTO accounts VALUES(1, 'bank', 'Everyday ...1234', 'depository', 'USD'), (2, 'card', 'Travel card', 'credit', 'USD'),
 (3, 'save', 'Savings', 'depository', 'USD'), (4, 'house', 'House loan', 'loan', 'USD'), (5, 'gift', 'Private card', 'credit', 'USD');
CREATE TABLE transactions(id INTEGER PRIMARY KEY, account_id TEXT, transaction_id TEXT UNIQUE, amount REAL, currency TEXT, date TEXT,
  name TEXT, merchant_name TEXT, category TEXT, personal_finance_category TEXT, pending INTEGER);
INSERT INTO transactions(account_id, transaction_id, amount, currency, date, name, category, personal_finance_category, pending) VALUES
 ('bank', 'first1', 1, 'USD', '2030-11-01', 'KIOSK', NULL, 'GENERAL_MERCHANDISE', 0),
 ('card', 'first2', 1, 'USD', '2030-11-01', 'KIOSK', NULL, 'GENERAL_MERCHANDISE', 0),
 ('save', 'first3', 1, 'USD', '2030-11-01', 'KIOSK', NULL, 'GENERAL_MERCHANDISE', 0),
 ('gift', 'first4', 1, 'USD', '2030-11-02', 'KIOSK', NULL, 'GENERAL_MERCHANDISE', 0),
 ('card', 'p1', 100.10, 'USD', '2030-12-31', 'GRDN 1', NULL, 'GENERAL_MERCHANDISE', 0),
 ('card', 'p2', 1200.20, 'USD', '2031-01-01', 'GRDN 1', NULL, 'GENERAL_MERCHANDISE', 0),
 ('card', 'p3', 40, 'EUR', '2031-01-02', 'GRDN 1', NULL, 'GENERAL_MERCHANDISE', 0),
 ('card', 'back', -20.05, 'USD', '2031-01-09', 'GRDN 1 CREDIT', '["Transfer", "Credit"]', 'OTHER', 0),
 ('card', 'food', 30, 'USD', '2031-01-10', 'MKT', NULL, 'FOOD_AND_DRINK', 0),
 ('bank', 'bill-out', 500, 'USD', '2031-01-11', 'CARD PAYMENT', '["Payment", "Credit Card"]', 'LOAN_PAYMENTS', 0),
 ('card', 'bill-in', -500, 'USD', '2031-01-13', 'PAYMENT THANK YOU', '["Payment", "Credit Card"]', 'LOAN_DISBURSEMENTS', 0),
 ('bank', 'own-out', 300, 'USD', '2031-01-14', 'TO SAVINGS', '["Transfer", "Debit"]', 'TRANSFER_OUT', 0),
 ('save', 'own-in', -300, 'USD', '2031-01-14', 'FROM EVERYDAY', '["Transfer", "Deposit"]', 'TRANSFER_IN', 0),
 ('bank', 'house-out', 900, 'USD', '2031-01-15', 'HOUSE', '["Transfer", "Debit"]', 'TRANSFER_OUT', 0),
 ('house', 'house-in', -900, 'USD', '2031-01-16', 'HOUSE', '["Transfer", "Credit"]', 'LOAN_PAYMENTS', 0),
 ('bank', 'friend', 25, 'USD', '2031-01-17', 'APP TO PAT', '["Transfer", "Third Party"]', 'TRANSFER_OUT', 0),
 ('bank', 'wage', -2000, 'USD', '2031-01-18', 'WAGES', '["Transfer", "Payroll"]', 'INCOME', 0),
 ('card', 'early', 7, NULL, '2031-01-19', 'MKT', NULL, 'FOOD_AND_DRINK', 1),
 ('card', 'late', 7, 'USD', '2031-01-21', 'MKT', NULL, 'FOOD_AND_DRINK', 0),
 ('gift', 'hush', 77, 'USD', '2031-01-22', 'MKT', NULL, 'FOOD_AND_DRINK', 0),
 ('card', 'next', 5, 'USD', '2031-02-02', 'KIOSK', NULL, 'GENERAL_MERCHANDISE', 0),
 ('card', 'wait', 9, NULL, '2031-02-03', 'KIOSK', NULL, 'GENERAL_MERCHANDISE', 1);
"""
MORE_STYX = """
CREATE TABLE merchants(id INTEGER PRIMARY KEY, name TEXT, category TEXT);
INSERT INTO merchants VALUES(1, 'Example Garden Shop', 'garden_centre'), (2, 'Example Market', 'supermarket');
CREATE TABLE transaction_merchants(id INTEGER PRIMARY KEY, transaction_id TEXT, merchant_id INTEGER, is_primary INTEGER);
INSERT INTO transaction_merchants(transaction_id, merchant_id, is_primary) VALUES('p1', 1, 1), ('p2', 2, 1), ('p2', 1, 1), ('p3', 1, 1),
 ('back', 1, 1), ('food', 2, 1), ('early', 2, 1), ('late', 2, 1), ('hush', 2, 1);
CREATE TABLE receipt_line_items(id INTEGER PRIMARY KEY, transaction_id TEXT, message_id TEXT, receipt_number TEXT, product_name TEXT,
  price REAL, source_receipt_date TEXT, merchant_name TEXT, created_at TEXT);
INSERT INTO receipt_line_items(transaction_id, message_id, receipt_number, product_name, price, source_receipt_date, merchant_name) VALUES
 (NULL, 'm1', '501', 'OAT BAR $1.99 E012345678905 GREEN TEA $3.50 TE BAKERY012345678912 SEED ROLL', 0.75, '2031-03-04', 'Example Garden Shop'),
 (NULL, 'm1', '501', 'TE DEPOSIT 0.10 2 @ $1.50012345678929 PEAR JUICE', 3, '2031-03-04', 'Example Garden Shop'),
 (NULL, 'm1', '501', 'lb @ $2.00/lb', 1.2, '2031-03-04', 'Example Garden Shop'),
 (NULL, 'm2', '501', 'SEED ROLL', 0.75, '2031-03-04', 'Example Garden Shop'),
 (NULL, 'm3', '502', 'HUSH CAKE', 77, '2031-01-21', 'Example Market');
"""


class TestTotals(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.options = {"transactions": os.path.join(tmp.name, "transactions.db"), "merchants": os.path.join(tmp.name, "styx.db")}
        for path, sql in ((self.options["transactions"], MORE_BANK), (self.options["merchants"], MORE_STYX)):
            c = sqlite3.connect(path)
            c.executescript(sql)
            c.close()
        self.styx = styx_connector.connector(self.options)

    def text(self, id, styx=None):
        return (styx or self.styx).get(id)["text"]

    def add(self, sql):
        c = sqlite3.connect(self.options["transactions"])
        c.executescript(sql)
        c.close()

    def test_a_month_names_what_it_leaves_out(self):
        lines = self.text("spending:2031-01").splitlines()
        self.assertEqual(lines[0], "all spending, January 2031: spent 40.00 EUR in 1 payment and "
                                   "spent 1,294.15 USD in 4 payments (paid 1,314.20 USD, 20.05 USD came back in 1 refund)")
        self.assertIn("money in: received 2,000.00 USD in 1 payment", lines)
        self.assertIn("not counted as spending: card bills 500.00 USD (1); transfers between own accounts 300.00 USD (1); "
                      "loan payments 900.00 USD (1); sent by transfer, cash or check with no merchant named 25.00 USD (1)", lines)
        self.assertFalse([x for x in lines if x.startswith(("pending", "this month", "may be"))])

    def test_years_and_their_end(self):
        self.assertIn("all spending, 2030: spent 104.10 USD in 5 payments", self.text("spending:2030"))
        year = self.text("spending:2031")
        self.assertIn("spent 1,299.15 USD in 5 payments", year)
        self.assertIn("February 2031: spent 5.00 USD in 1 payment\nJanuary 2031: ", year)
        self.assertIn("pending, not counted yet: paid 9.00 USD (1)", year)
        self.assertIn("this year: not over yet", year)

    def test_a_merchant_by_year_and_month(self):
        text = self.text("merchant:1")
        for part in ("Example Garden Shop, in all: spent 40.00 EUR in 1 payment and spent 1,280.25 USD in 2 payments (paid 1,300.30 USD",
                     "\n2031: spent 40.00 EUR in 1 payment and spent 1,180.15 USD in 1 payment", "\n2030: spent 100.10 USD in 1 payment\n",
                     "\nDecember 2030: spent 100.10 USD in 1 payment"):
            self.assertIn(part, text)

    def test_the_sums_agree(self):
        """Months, years and categories come to the same: the shop payments less the refund."""
        def cents(pattern):
            out = {}
            for r in self.styx.changes(None, 500)["records"]:
                if re.fullmatch(pattern, r["id"]):
                    for amount, currency in re.findall(r"spent ([\d,.]+) (\w+) in", r["text"].splitlines()[0]):
                        out[currency] = out.get(currency, 0) + round(float(amount.replace(",", "")) * 100)
            return out
        want = {"USD": 140325, "EUR": 4000}
        for pattern in (r"spending:\d{4}", r"spending:\d{4}-\d\d", r"spending:\d{4}:.+", r"spending:\d{4}-\d\d:.+"):
            self.assertEqual(cents(pattern), want, pattern)

    def test_what_each_payment_is(self):
        for id, note in (("back", "this is: a refund"), ("bill-out", "this is: a card bill, not counted"), ("bill-in", "this is: a card bill"),
                          ("own-out", "between own accounts"),
                         ("house-out", "a loan payment, not counted"), ("friend", "sent by transfer, cash or check, not counted")):
            self.assertIn(note, self.text("transaction:" + id))
        self.assertIn("paid with: Everyday\n", self.text("transaction:friend") + "\n")

    def test_an_account_left_out_of_every_total(self):
        s = styx_connector.connector({**self.options, "skip_accounts": ["Private card"]})
        self.assertIn("77.00", json.dumps(self.styx.changes(None, 500)))
        everything = json.dumps(s.changes(None, 500))
        for hidden in ("77.00", "HUSH CAKE", "Private"):
            self.assertNotIn(hidden, everything)
        self.assertIn("spent 1,217.15 USD in 3 payments", self.text("spending:2031-01", s))
        everyday = styx_connector.connector({**self.options, "skip_accounts": ["Savings"]})
        self.assertIn("transfers between own accounts 300.00 USD (1)", self.text("spending:2031-01", everyday))

    def test_a_month_that_is_over_stays_as_it_is(self):
        before = self.styx.get("spending:2031-01"), self.styx.get("spending:2030:garden_centre")
        self.add("INSERT INTO transactions(account_id, transaction_id, amount, currency, date, name, personal_finance_category, pending) "
                 "VALUES('card', 'more', 12, 'USD', '2031-03-01', 'KIOSK', 'GENERAL_MERCHANDISE', 0)")
        self.assertEqual((self.styx.get("spending:2031-01"), self.styx.get("spending:2030:garden_centre")), before)

    def test_groups_leave_room_for_the_sum(self):
        """One record of a group is shown: a payment must not hide its merchant, nor a month the year."""
        self.assertEqual(self.styx.get("transaction:p1")["group"], "merchant:1")
        self.assertNotIn("group", self.styx.get("merchant:1"))
        self.assertNotIn("group", self.styx.get("spending:2031"))
        self.assertEqual(self.styx.get("spending:2031-01")["group"], self.styx.get("spending:2031-02")["group"])

    def test_accounts_that_start_later_are_named(self):
        self.assertIn("may be incomplete: the accounts in the store start at different times, from 2030-11-01 to 2030-11-02",
                      self.text("spending:2030"))
        self.assertNotIn("may be incomplete", self.text("spending:2031"))

    def test_a_receipt_without_a_payment(self):
        (r,) = [r for r in self.styx.changes(None, 500)["records"] if r["type"] == "receipt" and r["when"] == "2031-03-04"]
        self.assertEqual(r["title"], "Receipt from Example Garden Shop, 2031-03-04")
        self.assertEqual(r["text"].splitlines(), [
            "bought at Example Garden Shop on Tuesday 2031-03-04 (March 2031): 5 products", "OAT BAR, 1.99", "GREEN TEA, 3.50", "SEED ROLL, 0.75",
            "PEAR JUICE, 3.00", "(name missing), 1.20",
            "the products listed add up to 10.44, not the amount paid: tax, deposits, discounts and unread lines are not in it"])

    def test_questions(self):
        """Contract, point 7: made-up questions, and the record that must come first."""
        receipt = next(r["id"] for r in self.styx.changes(None, 500)["records"] if r["type"] == "receipt" and r["when"] == "2031-03-04")
        for question, first in (("how much did I spend at the garden shop in 2031", "merchant:1"),
                                ("what did I buy at the garden shop in March", receipt),
                                ("how much did I spend on groceries in 2031", "spending:2031:supermarket"),
                                ("how much did I spend on groceries in January 2031", "spending:2031-01:supermarket"),
                                ("how much did I spend in January 2031", "spending:2031-01"),
                                ("what did I spend in 2031", "spending:2031")):
            self.assertEqual(self.styx.search(question, 3)[0]["id"], first, question)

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
