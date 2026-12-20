"""Coverage failures must not look like a quiet day."""
from dataclasses import replace
from datetime import date
import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

from ipo_monitor.analysis import analyze_filing
from ipo_monitor.market import DataError
from ipo_monitor.models import IssuerHistory
from ipo_monitor.radar import inventory
from ipo_monitor.sec import AMENDMENTS, FINALS, REGISTRATIONS, SecError
from test_market import FILING, RECORD
from test_sec import client, hit, page, response


DAY = date(2026, 11, 30)


def example(i, form):
    row = hit(i)
    row["_source"]["form"] = form
    return row


class DiscoveryTests(unittest.TestCase):
    def test_full_pages_with_only_amendments_are_a_real_failure_mode(self):
        requested = set()

        def service(url, *_):
            params = parse_qs(urlparse(url).query)
            forms = frozenset(params["forms"][0].split(","))
            requested.add(forms)
            # A combined query can report an exact count for only the /A rows.
            if forms & AMENDMENTS:
                return response(page([example(1, "F-1/A"), example(2, "S-1/A")]))
            if forms == REGISTRATIONS:
                return response(page([example(1, "F-1/A"), example(3, "S-1"), example(4, "F-1")]))
            if forms == FINALS:
                return response(page([example(5, "424B1"), example(6, "424B3"), example(7, "424B4")]))
            self.fail(forms)

        sec = client(service)
        filings = sec.search(DAY, DAY)
        self.assertEqual({REGISTRATIONS, AMENDMENTS, FINALS}, requested)
        self.assertEqual(7, len(filings))
        self.assertEqual(7, len({f.form for f in filings}))
        self.assertEqual(9, len(sec.coverage))

    def test_root_can_return_amendments_without_polluting_a_narrow_request(self):
        sec = client(lambda *_: response(page([example(1, "S-1/A"), example(2, "S-1")])))
        self.assertEqual(["S-1"], [f.form for f in sec.search(DAY, DAY, forms={"S-1"})])

    def test_conflicting_identity_between_queries_blocks_completion(self):
        results = iter([response(page([example(1, "F-1")])), response(page([example(1, "S-1")]))])
        with self.assertRaisesRegex(SecError, "disagree"):
            client(lambda *_: next(results)).search(DAY, DAY)

    def test_form_only_search_can_find_a_keyword_index_miss(self):
        def service(url, *_):
            params = parse_qs(urlparse(url).query)
            return response(page([example(1, "424B4")]) if params["q"] == ['""'] else page([]))

        sec = client(service)
        sec.check_finals = True
        row = replace(FILING, cik="0001234567", accession="0001234567-26-000001", filed=DAY.isoformat())
        sec.history = Mock(return_value=IssuerHistory(row.cik, "Demo", [row]))
        sec.document = Mock(return_value="Our transfer agent is V-Stock <span>Transfer</span>, LLC.")
        self.assertEqual([row], sec.search(DAY, DAY))
        self.assertEqual([row], sec.search(DAY, DAY, forms=FINALS))
        sec.document.assert_called_once_with(row)
        self.assertEqual([], sec.coverage_errors)

    def test_block_page_and_truncated_200_are_not_valid_documents(self):
        for bad in [(200, {}, b"<title>Access denied</title>"), (200, {"Content-Length": "50"}, b"cut")]:
            with self.assertRaises(SecError):
                client(lambda *_: bad).text("https://www.sec.gov/example.htm")
        rows = iter([(200, {}, b""), (200, {}, b"complete")])
        self.assertEqual("complete", client(lambda *_: next(rows)).text("https://www.sec.gov/example.htm"))

    def test_nonempty_partial_search_cannot_replace_a_verified_watchlist(self):
        sec = Mock()
        sec.search.return_value = [replace(FILING, accession="0000001234-26-000002")]
        with self.assertRaisesRegex(DataError, "lost 1"):
            inventory(sec, DAY, {FILING.key: RECORD}, [])
        sec.history.assert_not_called()

    def test_form_only_query_cannot_drop_a_known_final(self):
        sec = client(lambda *_: response(page([])))
        sec.check_finals = True
        sec._search_window = Mock(side_effect=lambda agent, start, end, forms:
                                  [example(5, "424B4")] if agent and "424B4" in forms else [])
        self.assertEqual(1, len(sec.search(DAY, DAY)))
        self.assertIn("omitted", sec.coverage_errors[0])

    def test_unreadable_supplement_is_recorded(self):
        sec = client(lambda *_: response(page([])))
        sec.check_finals = True
        sec._search_window = Mock(side_effect=lambda agent, *_: [] if agent else [example(4, "424B4")])
        sec.history = Mock(side_effect=SecError("history unavailable"))
        self.assertFalse(sec.search(DAY, DAY))
        self.assertIn("history unavailable", sec.coverage_errors[0])


class CoverTests(unittest.TestCase):
    def review(self, text, *, periodic=False, form="424B4", day=DAY):
        final = replace(FILING, filed=DAY.isoformat(), form=form)
        filings = [final]
        if periodic:
            filings.append(replace(FILING, form="10-Q", accession="0000001234-26-000002"))
        return analyze_filing(final, text, IssuerHistory(final.cik, "Demo", filings), as_of=day)

    def test_dual_market_approval_and_agent_in_table(self):
        text = """This is an initial public offering of our class A ordinary shares.
        We have received the approval to list our Class A Ordinary Shares from the
        New York Stock Exchange American (“NYSE American”) and the New York Stock
        Exchange Texas (“NYSE Texas”) under the symbol “SUNX.”
        <table><tr><td>Transfer agent</td><td>Transhare Corporation</td></tr></table>"""
        a = self.review(text)
        self.assertTrue(a.eligible, a.reasons)
        self.assertEqual(("NYSE AMERICAN", "SUNX"), (a.exchange, a.ticker))

    def test_first_listed_debut_requires_no_prior_market(self):
        text = ("This is our first listed public offering. We have been approved to list "
                'our common stock on Nasdaq under the symbol "DEMO". Our transfer agent is V-Stock Transfer, LLC.')
        self.assertFalse(self.review(text, periodic=True).eligible)
        no_market = "There is not currently, and there has never been, any established public trading market for our common stock. "
        self.assertTrue(self.review(no_market + text, periodic=True).eligible)
        self.assertFalse(self.review(no_market + text + " Our common stock was previously quoted on OTCQB.", periodic=True).eligible)
        self.assertFalse(self.review(no_market + text + " This prospectus relates to the resale of shares.", periodic=True).eligible)

    def test_sponsor_fee_is_conditional_even_with_reporting_history(self):
        doc = ('This is an initial public offering of our securities. There is presently no public market '
               'for our units. Our units have been approved for listing on Nasdaq under the symbol “DEMOU.” '
               'Commencing on the first date on which our securities are listed on Nasdaq, we will pay fees. '
               'The transfer agent for our shares is VStock Transfer LLC.')
        self.assertTrue(self.review(doc, periodic=True).eligible)
        self.assertFalse(self.review(doc + " Our shares are listed on Nasdaq.", periodic=True).eligible)

    def test_other_final_forms_still_require_fresh_primary_ipo_evidence(self):
        cover = ('This is our initial public offering. We have applied to list our common stock on Nasdaq '
                 'under the symbol “DEMO”. Our transfer agent is VStock Transfer LLC.')
        for form in FINALS:
            self.assertEqual("FINAL PROSPECTUS", self.review(cover, form=form).stage)
            self.assertFalse(self.review(cover, form=form, day=date(2026, 12, 4)).eligible)
            self.assertFalse(self.review("This prospectus covers the resale of shares. " + cover, form=form).eligible)
