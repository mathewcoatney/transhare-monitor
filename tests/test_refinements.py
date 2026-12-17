import json
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from ipo_monitor.analysis import analyze_filing
from ipo_monitor.engine import Monitor
from ipo_monitor.models import Filing, IssuerHistory
from ipo_monitor.sec import SecError
from ipo_monitor.state import StateStore
from test_engine import FakeSec, TODAY, FILING, assess
from test_sec import client, hit, page, response

class RefinementTests(unittest.TestCase):
    def review(self, extra):
        f = Filing('0000001234','0000001234-26-000002','424B4','2026-12-16','primary.htm',company='Demo Ltd')
        doc = ('This is an initial public offering of our ordinary shares. '
               'The transfer agent is VStock Transfer, LLC. ' + extra)
        return analyze_filing(f,doc,IssuerHistory(f.cik,'Demo Ltd',[f]),as_of=date(2026,12,17))

    def test_provider_boilerplate_not_a_name(self):
        a=self.review('Our auditor is not subject to the PCAOB determinations. The underwriter is offering the units for sale on a firm commitment basis.')
        self.assertNotIn("auditor",a.facts)
        self.assertNotIn("underwriter",a.facts)

    def test_valid_role_after_negative_disclosure(self):
        a=self.review('Our auditor is not subject to the PCAOB determinations. Our auditor is Example Assurance PAC.')
        self.assertEqual("Example Assurance PAC",a.facts["auditor"].value)

    def test_nyse_spaced_units(self):
        a=self.review('We are a blank check company. Each unit has an offering price of $10.00 and consists of one share. Our units have been approved for listing on the New York Stock Exchange ("NYSE"), under the symbol "DEMO U."')
        self.assertEqual("DEMO.U",a.ticker)
        self.assertIn("per unit",a.facts["offer_price"].value)
        self.assertTrue(a.is_spac)

    def test_approval_letter_and_venue_variants(self):
        for phrase in [
            'We have received the approval letter from the Nasdaq Capital Market ("Nasdaq") to list our ordinary shares on Nasdaq under the symbol "DEMO."',
            'Our ordinary shares have been approved to list on the Nasdaq Capital Market under the symbol "DEMO."',
            'Our ordinary shares have been approved for trading on The Nasdaq Capital Market under the symbol "DEMO".',
            'We have been approved to have our ordinary shares listed on the Nasdaq Capital Market under the symbol "DEMO".',
            'Our common stock has been approved for listing under the symbol "DEMO" on Nasdaq.',
            'The Nasdaq Stock Market ("Nasdaq") has approved the listing of our ordinary shares on the Nasdaq Capital Market under the symbol "DEMO".'
        ]:
            with self.subTest(phrase=phrase):
                a=self.review(phrase)
                self.assertEqual(("DEMO","NASDAQ"),(a.ticker,a.exchange))

    def test_conflicting_agents_not_resolved_by_first_mention(self):
        a=self.review("Our transfer agent is Transhare Corporation. We have applied to list our shares on Nasdaq.")
        self.assertFalse(a.eligible)

    def test_explicit_selling_shareholder_supply_held(self):
        a=self.review("Shares offered by the selling shareholders. Our common stock has been approved for listing on Nasdaq.")
        self.assertEqual("review",a.disposition)

    def test_partial_page_overlap_blocks_dispatch(self):
        replies=iter([response(page([hit(1),hit(2)],4)),response(page([hit(2),hit(4)],4)),response(page([])),response(page([]))])
        with self.assertRaises(SecError):
            client(lambda *_:next(replies)).search(TODAY,TODAY)

    def test_changed_issuer_count_blocks_dispatch(self):
        replies=iter([response(page([hit(1)],2)),response(page([hit(2)],3)),response(page([hit(3)],3))])
        with self.assertRaises(SecError):
            client(lambda *_:next(replies)).search(TODAY,TODAY)

    def test_narrow_search_must_not_mix_forms(self):
        with self.assertRaises(SecError):
            client(lambda *_:response(page([hit(1)]))).search(TODAY,TODAY,forms={'424B4'})

    def test_preview_matches_queue_without_suppressed_cards(self):
        with TemporaryDirectory() as tmp, patch('ipo_monitor.engine.analyze_filing',side_effect=assess):
            out=Path(tmp)
            store=StateStore(out/'unused.json')
            store.data["legacy"]["tickers"]=["EXAM"]
            summary=Monitor(FakeSec([FILING]),store,as_of=TODAY).run(out_dir=out)
            self.assertEqual(0,summary["queued"])
            self.assertEqual([],json.loads((out/'discord-preview.json').read_text()))
            self.assertTrue(json.loads((out/'candidates.json').read_text()))
