#!/usr/bin/env python3
"""Unit tests for Styx's pure helpers and DB primitives.

WHY these exist: every one of these functions decides whether an obfuscated
bank string becomes a usable merchant, so a silent regression here is
invisible in the pipeline output — `Enriched: N` still prints. These tests
pin the exact behaviours the enrichment pipeline depends on.

Scope: pure functions plus DB primitives against a temp DB. No network, no
real database, no Plaid, no Google Places. Runs in well under a second so it
is safe to run inside a cron audit.

Usage:
    python3 -m unittest discover -s tests        # from the skill root
    python3 tests/test_styx_common.py            # direct
    python3 tests/test_styx_common.py --help     # usage, exits 0, writes nothing
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

_HELP_ARGS = {"--help", "-h"}
if set(sys.argv[1:]) & _HELP_ARGS:
    print((__doc__ or "").strip())
    sys.exit(0)

# scripts/ is a sibling of tests/, not on sys.path under `unittest discover -s tests`.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import styx_common as sc  # noqa: E402
import styx_universal_enrich as sue  # noqa: E402


class TestNormalize(unittest.TestCase):
    def test_strips_punctuation_and_case(self):
        self.assertEqual(sc.normalize("DD *DOORDASH EXAMPLEDI"), "dd doordash exampledi")
        self.assertEqual(sc.normalize("SQ *Sample Cafe 1234"), "sq sample cafe 1234")

    def test_collapses_whitespace(self):
        self.assertEqual(sc.normalize("EXAMPLE   FOOD\tMARKET "), "example food market")

    def test_empty_is_empty_not_none(self):
        # A None return would break the UNIQUE(normalized_name) lookup path.
        self.assertEqual(sc.normalize(""), "")
        self.assertEqual(sc.normalize(None), "")


class TestIsRedacted(unittest.TestCase):
    def test_fully_asterisked_is_redacted(self):
        self.assertTrue(sc.is_redacted("***********"))
        self.assertTrue(sc.is_redacted("  ***  "))

    def test_dense_asterisks_are_redacted(self):
        # >30% asterisks: a real name never looks like this.
        self.assertTrue(sc.is_redacted("AB***CD***EF"))

    def test_sparse_asterisk_keeps_name(self):
        # The Plaid prefix form: enough signal to match on.
        self.assertFalse(sc.is_redacted("DD *DOORDASH EXAMPLEDI"))

    def test_empty_is_redacted(self):
        self.assertTrue(sc.is_redacted(""))
        self.assertTrue(sc.is_redacted(None))


class TestCategoryMap(unittest.TestCase):
    def test_finance_and_food(self):
        self.assertEqual(sc.CATEGORY_MAP["FOOD_AND_DRINK"], "restaurant")
        self.assertEqual(sc.CATEGORY_MAP["LOAN_PAYMENTS"], "finance")

    def test_skip_categories_use_the_stored_lowercase_namespace(self):
        # Two namespaces, deliberately: CATEGORY_MAP is keyed on Plaid's
        # UPPERCASE personal_finance_category, while merchants.category stores
        # the lowercased value that enrichment actually writes. SKIP_CATEGORIES
        # filters on the stored column, so it must be lowercase — if someone
        # 'fixes' it to uppercase to match CATEGORY_MAP, every skipped row stops
        # being skipped and the pipeline spends Places quota on transfers.
        upper = {k for k in sc.CATEGORY_MAP}
        for cat in sue.SKIP_CATEGORIES:
            self.assertNotIn(cat, upper, f"{cat} is uppercase; SKIP_CATEGORIES filters the stored column")
        for cat in sue.SKIP_CATEGORIES:
            self.assertIn(cat.lower(), sue.SKIP_CATEGORIES, "SKIP_CATEGORIES must already be lowercase")


class TestParseFormattedAddress(unittest.TestCase):
    def test_us_street_with_zip(self):
        self.assertEqual(
            sue.parse_formatted_address("100 Main St, Springfield, IL 62701, USA"),
            ("Springfield", "IL", "62701"),
        )

    def test_us_city_only(self):
        self.assertEqual(
            sue.parse_formatted_address("Springfield, IL, USA"), ("Springfield", "IL", None)
        )

    def test_uk_postcode(self):
        # Stated as 'UK' in the state slot on purpose: the script collapses
        # the region out of UK addresses and keeps the postcode.
        self.assertEqual(
            sue.parse_formatted_address("10 High St., Exampleton, ELY CB1 2AB, UK"),
            ("Exampleton", "UK", "CB1 2AB"),
        )

    def test_unparseable_returns_nones(self):
        self.assertEqual(sue.parse_formatted_address(""), (None, None, None))
        self.assertEqual(sue.parse_formatted_address("Nowhere"), (None, None, None))


class TestCleanName(unittest.TestCase):
    def test_strips_plaid_prefixes(self):
        self.assertEqual(sue.clean_name("ABM-350 EXAMPLE GARAGE"), "350 EXAMPLE GARAGE")
        self.assertEqual(sue.clean_name("SQ *Sample Cafe 1234"), "Sample Cafe 1234")

    def test_greedy_delivery_prefix_eats_the_brand(self):
        # KNOWN DEFECT, pinned so it cannot change silently. The regex
        # alternative `DD\s+\*DOORDASH\s+` is greedy, so it consumes the brand
        # token it was meant to preserve: "DD *DOORDASH EXAMPLEDI" -> "EXAMPLEDI".
        # That is a worse query than the original string, and the merchant can
        # then never reach source='google_places'. Fixing this changes what is
        # sent to Places, so it is documented in
        # references/enrichment-known-issues.md rather than silently patched here.
        self.assertEqual(sue.clean_name("DD *DOORDASH EXAMPLEDI"), "EXAMPLEDI")

    def test_trailing_uppercase_suffix_truncation(self):
        # The "strip a short truncated tail" rule eats ALL-CAPS location
        # markers: "SP SAMPLE SHOP" -> "SAMPLE". Also pinned, same reason.
        self.assertEqual(sue.clean_name("SP SAMPLE SHOP"), "SAMPLE")

    def test_never_returns_empty(self):
        # Returning '' would send an empty textQuery to Places and waste quota.
        self.assertTrue(sue.clean_name("DD *"))


class TestDbPrimitives(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="styx-test-")
        self.db = os.path.join(self.tmp, "styx.db")
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        # Confine to what this test created: the invariant is 'this module made
        # it', not 'it is under /tmp'.
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_init_creates_all_three_core_tables(self):
        conn = sc.init_styx_db(self.db)
        self.addCleanup(conn.close)
        names = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"merchants", "transaction_merchants", "enrichment_runs"} <= names)

    def test_init_is_idempotent(self):
        # seed.py re-runs against a live DB; a second init must not raise.
        sc.init_styx_db(self.db).close()
        sc.init_styx_db(self.db).close()

    def test_get_or_create_is_idempotent_on_normalized_name(self):
        conn = sc.init_styx_db(self.db)
        self.addCleanup(conn.close)
        a, created_a = sc.get_or_create_merchant(conn, "Sample Tea House")
        b, created_b = sc.get_or_create_merchant(conn, "sample tea house!")
        self.assertTrue(created_a)
        self.assertFalse(created_b, "punctuation variant must resolve to the same row")
        self.assertEqual(a, b)

    def test_link_transaction_upserts_instead_of_failing(self):
        # re-seeding the same day must not blow up on the UNIQUE constraint.
        conn = sc.init_styx_db(self.db)
        self.addCleanup(conn.close)
        mid, _ = sc.get_or_create_merchant(conn, "Cafe X")
        sc.link_transaction(conn, "tx-1", mid, "CAFE*X", "exact", 0.9)
        sc.link_transaction(conn, "tx-1", mid, "CAFE*X", "exact", 0.9)
        n = conn.execute("SELECT COUNT(*) FROM transaction_merchants").fetchone()[0]
        self.assertEqual(n, 1)


class TestLoadEnv(unittest.TestCase):
    def test_parses_and_ignores_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "x.env")
            with open(p, "w") as f:
                f.write("# comment\n\nPLAID_CLIENT_ID=abc\nBAD LINE\n")
            env = sc.load_env(p)
        self.assertEqual(env["PLAID_CLIENT_ID"], "abc")
        self.assertNotIn("BAD LINE", env)


class TestHomeCity(unittest.TestCase):
    """STYX_HOME_CITY is added to a search when it is set, and leaves no trace when it is not."""

    def queries(self, city):
        import enrich
        import styx_places_enrich as places
        seen = []

        class Reply(io.BytesIO):
            pass

        def urlopen(req, timeout=0):
            seen.append(json.loads(req.data)["textQuery"])
            return Reply(b"{}")

        with mock.patch.object(enrich, "HOME_CITY", city), \
                mock.patch.object(enrich, "searxng_search", lambda q: seen.append(q) or []), \
                mock.patch.object(places, "load_api_key", lambda: "k"), \
                mock.patch.object(places.urllib.request, "urlopen", urlopen):
            enrich.stage_search(None, "Oolong House")
            enrich.stage_search(None, "Oolong House", "cafe")
            places.places_search("Oolong House", city)
            seen.append("this is in" in enrich.stage_llm_resolve("RAW", "Raw", 1, None, None))
        return seen

    def test_empty(self):
        self.assertEqual(self.queries(""), ["Oolong House business", "Oolong House cafe", "Oolong House", False])

    def test_set(self):
        self.assertEqual(self.queries("Fakeville"), [
            "Oolong House Fakeville business", "Oolong House cafe Fakeville", "Oolong House Fakeville", True])


class TestLlmQueue(unittest.TestCase):
    @unittest.skipUnless(hasattr(os, "getuid"), "needs file owners")
    def test_a_list_others_can_change_is_refused(self):
        import llm_resolve
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "q.jsonl")
            open(p, "w").close()
            os.chmod(p, 0o666)
            with mock.patch.object(llm_resolve, "STYX_DB", os.path.join(tmp, "styx.db")), \
                    contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit):
                    llm_resolve.process_queue(p)
                os.chmod(p, 0o600)
                llm_resolve.process_queue(p)


class TestRepullWindow(unittest.TestCase):
    def test_default_and_given(self):
        import plaid_repull
        a = plaid_repull.parse_args([])
        self.assertEqual((a.end_date - a.start_date).days, 90)
        a = plaid_repull.parse_args(["--start-date", "2031-01-01", "--end-date", "2031-02-01"])
        self.assertEqual((a.start_date.isoformat(), a.end_date.isoformat()), ("2031-01-01", "2031-02-01"))

    def test_reads_every_page(self):
        import plaid_repull
        a = plaid_repull.parse_args(["--start-date", "2031-01-01", "--end-date", "2031-02-01"])
        data = [{"transaction_id": str(i)} for i in range(5)]

        def post(endpoint, payload):
            at = payload["options"]["offset"]
            return {"transactions": data[at:at + 2], "total_transactions": 5}

        self.assertEqual(plaid_repull.pull(post, "t", a.start_date, a.end_date), data)


if __name__ == "__main__":
    unittest.main()
