"""Exercise exchange discovery independently of IPO inclusion, status and delivery."""
from datetime import date,timedelta
from dataclasses import replace
import copy
import json
from pathlib import Path
from unittest.mock import Mock
import unittest
from urllib.parse import parse_qs,urlparse

from ipo_monitor import listings as l
from ipo_monitor.models import Filing, IssuerHistory
from ipo_monitor.sec import SecError
from test_sec import client, page, hit, response

DAY=date(2026,12,18)
CIK="0001234567"
BASE='Our transfer agent and registrar for our common stock is VStock Transfer, LLC.'
DIRECT='We have applied to list our common stock on the Nasdaq Capital Market under the symbol "DEMO" in connection with our direct listing.'
UP='Our common stock was quoted on OTCQB under the symbol "OLD". We have been approved to list our common stock on NYSE American under the symbol "DEMO".'
TRADE="Title of each class to be registered Common stock, par value 0.01 The Nasdaq Stock Market LLC"
PAIR={(CIK,'DEMO','NASDAQ')}
DIR={'DEMO':('NASDAQ','D','Demo Inc. Common Stock')}


def filing(n,kind,age=0):
    return Filing(CIK,f"0001234567-26-{n:06d}",kind,(DAY-timedelta(days=age)).isoformat(),
                  "cert.pdf" if kind=="CERT" else f"filing{n}.htm",company="Example @everyone")


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.sec=Mock()
        self.signal=filing(1,'CERT')
        self.proof=filing(2,'POS AM',23)
        self.documents={self.proof: DIRECT+' '+BASE}
        self.named=[self.proof]
        self.signals=[self.signal]
        self.other=[filing(3,'10-K',200)]
        self.sec.document.side_effect=lambda f:self.documents[f]
        self.sec.listing_hits.side_effect=self.search

    def search(self,start,day,*,name="",form="",ciks=()):
        if form:
            return [f for f in self.signals if f.filed>=start.isoformat() and f.form in {form,form+"/A"}] + (
                [Filing("0001233333","0001233333-26-000333","CERT",DAY.isoformat())] if form=='CERT' else [])
        if name!='VStock' or (ciks and CIK not in ciks):
            return []
        return [f for f in self.named if f.filed>=start.isoformat()]

    def collect(self,prior=None,ipos=()):
        self.sec.history.return_value=IssuerHistory(CIK,'Our Bond, Inc.',self.signals+self.named+self.other)
        data=l.collect(self.sec,DAY-timedelta(days=7),DAY,{"listing_book":prior or {}},{},ipos)
        l.validate(data,DAY)
        return data

    def test_direct_with_prior_reports_and_historical_agent(self):
        result=self.collect()
        self.assertTrue(any(c.kwargs.get('ciks') and CIK in c.kwargs['ciks']
                            for c in self.sec.listing_hits.call_args_list))
        rows,cards=l.match(result,PAIR,DIR)
        self.assertEqual(('Direct listing','DEMO','NASDAQ'),tuple(rows[0][k] for k in ('route','ticker','exchange')))
        self.assertEqual(1,len(cards))
        doc=l.card(cards[0][1])
        self.assertEqual([],doc['allowed_mentions']['parse'])
        self.assertIn("Listing matched",str(doc))
        self.assertIn(self.signal.index_url,str(doc))
        self.assertIn(self.proof.url,str(doc))
        self.assertIn("tradingview.com",str(doc))

    def test_sec_fee_exhibit_instead_of_registration_at_certificate(self):
        original = filing(7, "S-1/A", 27)
        self.named = [replace(original, primary_document="ea027327001ex-fee_biolabs.htm")]
        self.sec.text.return_value = (
            f'<tr><td>1</td><td>Amendment</td><td><a href="{original.url}">statement</a></td><td>S-1/A</td></tr>'
            f'<tr><td>3</td><td>Fee</td><td><a href="{self.named[0].url}">fee</a></td><td>EX-FILING FEES</td></tr>')
        self.documents[original] = DIRECT + " " + BASE
        rows, cards = l.match(self.collect(), PAIR, DIR)
        self.assertEqual("Direct listing", rows[0]["route"])
        self.assertIn(original.url, str(l.card(cards[0][1])))
        self.assertNotIn("ex-fee", str(l.card(cards[0][1])))
        self.sec.text.assert_called_once_with(original.index_url)

    def test_existing_registration_amendment_carries_context(self):
        self.signals = [filing(1, "8-A12B/A", 2)]
        self.documents[self.signals[0]] = TRADE
        rows, cards = l.match(self.collect(), PAIR, DIR)
        self.assertIn("amendment can update an existing listing", str(l.card(cards[0][1])))

    def test_late_indexing_inside_exchange_overlap(self):
        self.signals = [filing(1, "CERT", 19)]
        rows, cards = l.match(self.collect(), PAIR, DIR)
        self.assertEqual("DEMO", rows[0]["ticker"])
        self.assertEqual(1, len(cards))

    def test_proposal_then_certificate_same_cycle(self):
        self.signals=[]
        self.named=[filing(11,'S-1/A')]
        self.documents[self.named[0]]=DIRECT+' '+BASE
        first=self.collect()
        rows,cards=l.match(first,PAIR,DIR)
        self.assertFalse(rows)
        self.assertTrue(cards[0][0].endswith(':watch'))
        self.assertNotIn('tradingview.com',str(l.card(cards[0][1])))
        self.signals=[self.signal]
        second=self.collect(first['book'])
        _,ready=l.match(second,PAIR,DIR)
        self.assertEqual(cards[0][0].rsplit(':',1)[0]+':listed',ready[0][0])

    def test_transhare_uplist_separates_otc_symbol(self):
        self.documents[self.proof]=UP+' The transfer agent for our shares is Transhare Corporation.'
        data=self.collect()
        rows,cards=l.match(data,{(CIK,'DEMO','NYSE')},{'DEMO':('AMEX','','Demo Inc. common stock')})
        self.assertEqual(('Uplisting','AMEX','DEMO','Transhare Corporation'),
                         tuple(rows[0][k] for k in ('route','exchange','ticker','agent')))
        self.assertNotIn('OLD',cards[0][0])

    def test_late_disclosure_does_not_imply_day_one_role(self):
        self.signals=[filing(1,'CERT',180)]
        self.named=[filing(2,'424B5')]
        self.documents[self.named[0]]=BASE
        self.other=[filing(6,'8-A12B',182)]
        self.documents[self.other[0]]=TRADE+' Proposed uplisting from OTCQB.'
        data=self.collect()
        rows,cards=l.match(data,PAIR,DIR)
        self.assertEqual("Uplisting",rows[0]["route"])
        self.assertIn("later than",str(l.card(cards[0][1])))

    def test_warrant_name_alone_is_review_only(self):
        self.documents[self.proof]=UP+' VStock Transfer, LLC will serve as warrant agent.'
        r=self.collect()
        rows,cards=l.match(r,PAIR,DIR)
        self.assertFalse(rows)
        self.assertIn('Role to verify',str(l.card(cards[0][1])))
        self.assertFalse(cards[0][1]['verified'])

    def test_prior_agent_termination_and_changed_agent(self):
        self.documents[self.proof]=UP+' We replaced VStock Transfer with another agent.'
        self.assertEqual({},self.collect()["book"])
        self.documents[self.proof]=UP+' '+BASE
        self.other=[filing(4,'424B4',1)]
        self.documents[self.other[0]]="The transfer agent for our shares is Odyssey Transfer."
        self.assertEqual({},self.collect()["book"])

    def test_no_duplicate_of_ordinary_ipo_and_no_permanent_issuer_suppression(self):
        self.assertFalse(self.collect(ipos=[(CIK,DAY.isoformat())])['book'])
        self.assertTrue(self.collect(ipos=[(CIK,'2025-01-01')])['book'])

    def test_issuer_history_failure_cannot_be_a_quiet_day(self):
        self.sec.history.side_effect=SecError('Document unavailable')
        with self.assertRaises(SecError):self.collect()
        self.sec.history.side_effect=None
        self.sec.listing_hits.side_effect=None
        self.sec.listing_hits.return_value=[]
        with self.assertRaisesRegex(SecError,'empty'):self.collect()

    def test_unrelated_resale_without_event_is_not_a_new_listing(self):
        self.signals=[]
        self.named=[filing(1,"424B3")]
        self.documents[self.named[0]]="Existing Nasdaq listed shares for resale. "+BASE
        self.assertFalse(self.collect()["book"])

    def test_registration_without_agent_or_cancelled(self):
        self.documents[self.proof]=UP
        self.assertEqual({},self.collect()['book'])
        self.documents[self.proof]=UP+' '+BASE
        self.other=[filing(5,'RW')]
        self.assertEqual({},self.collect()['book'])

    def test_verified_directory_and_ordinary_shares_required(self):
        for pairs, directory in [(set(),DIR),({('0000000033','DEMO','NASDAQ')},DIR),
                                (PAIR,{'DEMO':('AMEX','','Common stock')}),
                                (PAIR,{'DEMO':('NASDAQ','','Warrants')})]:
            rows,cards=l.match(self.collect(),pairs,directory)
            self.assertFalse(rows)
            self.assertNotIn('Listing matched',str(l.card(cards[0][1])))
        rows,_=l.match(self.collect(),PAIR,{'DEMO':('NASDAQ','D','Our Bond, Inc. - Common Stock')})
        self.assertTrue(rows)

    def test_same_issuer_evidence_and_document_path(self):
        for key,value in [('cik','0001234568'),('primary_document','../../other.htm'),('filed','2027-01-02')]:
            data=self.collect()
            data['book'][CIK]['proof'][key]=value
            with self.assertRaises(ValueError):l.validate(data,DAY)

    def test_seed_historical_only_never_queues(self):
        book=json.loads(l.SEED.read_text())
        data=dict(book=book,counts={k:1 for k in (*l.AGENTS,*l.SIGNALS)})
        l.validate(data,date(2026,12,20))
        directory={v["ticker"]:(v["exchange"],"D","Example Common Stock") for v in book.values()}
        pairs={(k,v['ticker'],v['exchange']) for k,v in book.items()}
        rows,cards=l.match(data,pairs,directory)
        self.assertEqual(13,len(rows))
        self.assertFalse(cards)
        self.assertEqual(set("AIDX ADBT VHUB FBDT OBAI".split()),{r['ticker'] for r in rows if r['route']=='Direct listing'})
        self.assertEqual(set("ATCX BESS GOAI GUER BSEM COPR".split()),{r['ticker'] for r in rows if r['route']=='Uplisting'})


class QueryTests(unittest.TestCase):
    def test_actual_scoping_and_no_combined_agent_gate(self):
        def get(url,*args):
            params=parse_qs(urlparse(url).query,keep_blank_values=True)
            if params["forms"]==['CERT']:
                self.assertNotIn("ciks",params)
                self.assertEqual(['""'],params['q'])
                item=hit()
                item['_source']['form']='CERT'
            else:
                self.assertEqual([''],params['forms'])
                self.assertEqual([CIK],params['ciks'])
                self.assertEqual(['"VStock"'],params["q"])
                item=hit()
            return response(page([item]))
        s=client(get)
        self.assertEqual('CERT',s.listing_hits(date(2026,11,30),DAY,form='CERT')[0].form)
        self.assertEqual('F-1/A',s.listing_hits(date(2026,11,30),DAY,name='VStock',ciks=[CIK])[0].form)
        with self.assertRaises(SecError):
            client(lambda *_:response(page([hit()]))).listing_hits(
                date(2026,11,30),DAY,name='VStock',ciks=['0001234568'])

    def test_duplicate_pages_must_resolve_in_independent_windows(self):
        h=hit()
        replies=iter([response(page([h],2)),response(page([h],2)),response(page([h])),response(page([]))])
        self.assertEqual(1,len(client(lambda *_: next(replies)).listing_hits(
            date(2026,11,30),date(2026,12,1),name='VStock')))


class FilingLanguage(unittest.TestCase):
    def test_foreign_transfer_agent_and_late_direct_listing(self):
        doc=('Our ordinary shares began trading on Nasdaq in a direct listing. '
             'Our transfer agent and registrar in the United States is VStock Transfer, LLC.')
        d=l.read_document(filing(7,'F-3'),doc)
        self.assertTrue(d["verified"])
        self.assertEqual('Direct listing',d['route'])

    def test_unspecified_exchange_and_otc_options_are_not_an_uplist(self):
        doc=('We intend to seek quotation of our common stock on the OTCQB or OTCQX '
             'or the listing of our shares on the Nasdaq Stock Market, NYSE or NYSE American. '+BASE)
        d=l.read_document(filing(5,'S-1/A'),doc)
        self.assertEqual(("Exchange filing",""),(d['route'],d['exchange']))

    def test_general_risk_factor_is_not_an_otc_quote(self):
        doc=('Our shares are listed on Nasdaq. The proposed legislation may affect securities '
             'traded on a U.S. national securities exchange, such as NYSE and Nasdaq, '
             'or in U.S. over-the-counter markets. '+BASE)
        d=l.read_document(filing(5,'424B3'),doc)
        self.assertEqual("",d["route"])

    def test_possible_trading_ban_is_not_an_uplisting(self):
        doc = ("Our Class A Ordinary Shares are listed on Nasdaq. Our Class A Ordinary Shares "
               "may be prohibited from trading on a national exchange or in the over-the-counter "
               "trading market under the Holding Foreign Companies Accountable Act. " + BASE)
        result = l.read_document(filing(4, "F-1"), doc)
        self.assertTrue(result["verified"])
        self.assertEqual("", result["route"])
        self.assertEqual("", l.read_document(filing(5, "F-1"), doc.replace(
            "a national exchange or in", ""))["route"])

    def test_move_from_existing_otc_quotation(self):
        doc = ("Our common stock was approved for listing on the Nasdaq Capital Market. "
               "Trading in the company's common stock transitioned from the OTCID to Nasdaq. " + BASE)
        self.assertEqual("Uplisting", l.read_document(filing(6, "8-K"), doc)["route"])
