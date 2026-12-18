import copy
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock

from ipo_monitor.engine import Monitor
from ipo_monitor.models import Assessment, Evidence
from ipo_monitor.snapshot import validate
from ipo_monitor.radar import run
from ipo_monitor.state import StateStore, StateError
from test_market import FILING, RECORD, NOW, mock_sources, halts, DIRECTORY, DIRECTORY_DATA, HALTS
from test_engine import FakeWebhook


class Handoff(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)
        self.store = StateStore(self.out / "state.json")
        self.seed = {FILING.key: RECORD}
        self.f = type(FILING)(FILING.cik,"0000001234-26-000022","S-1","2026-12-15","s1.htm",company="Example")
        a = Assessment(self.f,"Example",disposition="eligible",ticker="DEMO",exchange="NASDAQ",transfer_agent=RECORD["agent"])
        a.facts = {k:Evidence(v,"Primary prospectus",self.f.url) for k,v in [
            ("ipo","IPO"), ("exchange","NASDAQ"), ("ticker","DEMO"), ("transfer_agent",RECORD["agent"])]}
        self.packet = dict(version="3.0.0",as_of="2026-12-17",collected_at=NOW.isoformat(),
                           start="2026-11-02",discovered=1,assessed=1,assessments=[a.to_dict()],
                           session="2026-12-16",seed_keys=[FILING.key],other_finals={},
                           matched=[[FILING.cik,"DEMO","NASDAQ"]],
                           metrics={FILING.key:dict(rvol=4,previous_rvol=1,change_pct=2,close_location=.9,
                                                    status="NEW 3×",direction="UP",close_times_volume=400000,
                                                    review=[dict(session="2026-12-16", stats=dict(rv=40000,
                                                        volume_k=100, dollars=400000, gap_bp=0, change_bp=200,
                                                        range_bp=400, high_bp=240, low_bp=-160, prior_rv=10000,
                                                        prior_k=25, drift_bp=0, swing_bp=240),
                                                        filing=dict(status="matched",evidence=dict(
                                                            ticker="DEMO", transaction_date="2026-12-16", shares=1000,
                                                            row=1,price=4,accession=FILING.accession, filed="2026-12-16",
                                                            accepted_at="2026-12-16T21:00:00Z",url=FILING.index_url)))])})

        self.packet["quiet_reviews"] = {FILING.key: self.packet["metrics"][FILING.key].pop("review")}

    def test_no_network_for_verified_filing_and_durable_dedupe(self):
        hook = FakeWebhook()
        sec = Mock(requests=0)
        m=Monitor(sec,self.store,webhook=hook,as_of=NOW.date())
        for count in (1,0):
            z=m.run(deliver=True,packet=validate(self.packet,self.seed,NOW))
            self.store = StateStore(self.out / "state.json")
            m = Monitor(sec,self.store,webhook=hook,as_of=NOW.date())
            self.assertEqual(count,z["sent"])
        sec.search.assert_not_called()
        self.assertEqual(1,len(hook.calls))

    def test_gap_larger_than_snapshot_fails_closed(self):
        self.packet["start"]="2026-12-01"
        with self.assertRaises(ValueError):
            Monitor(None,self.store,as_of=NOW.date()).run(packet=self.packet)

    def test_filing_change_requires_full_evidence(self):
        a=self.packet["assessments"][0]
        for edits in [dict(ticker="FAKE"),dict(transfer_agent="Other"),dict(facts={}),
                      dict(filing=dict(a["filing"],primary_document="../escape.htm"))]:
            with self.assertRaises(ValueError):
                validate(dict(self.packet,assessments=[dict(a,**edits)]),self.seed,NOW)

    def test_no_stale_forward_or_incomplete_snapshots(self):
        for key,value in [("version","old"),("collected_at",(NOW-timedelta(hours=7)).isoformat()),
                          ("collected_at",(NOW+timedelta(hours=1)).isoformat()),
                          ("assessed",2),("session","2026-12-15"),("seed_keys",["unknown"])]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate(dict(self.packet,**{key:value}),self.seed,NOW)

    def test_packet_cannot_override_issuer_or_sneak_a_secret(self):
        for change in [dict(url="https://other.example"),dict(previous_rvol=5),dict(rvol=2),dict(close_location=-1)]:
            packet = copy.deepcopy(self.packet)
            packet["metrics"][FILING.key].update(change)
            with self.assertRaises(ValueError):
                validate(packet,self.seed,NOW)
        with self.assertRaises(StateError):
            validate(dict(self.packet,password="example"),self.seed,NOW)

    def test_halts_refreshed_at_consumption(self):
        _, market = mock_sources()
        market.fetch.side_effect = {DIRECTORY:DIRECTORY_DATA,HALTS:halts("H10")}.__getitem__
        z=run(None,market,self.store,self.seed,self.out,now=lambda:NOW,packet=self.packet)
        self.assertEqual(0,z["crosses"])
        self.assertIn("H10",(self.out/"volume.md").read_text())
        market.history.assert_not_called()

    def test_forward_return_is_optional_but_never_one_sided(self):
        metrics = self.packet["metrics"][FILING.key]
        for edits in (dict(up_top=True),dict(open_close_pct=-20),dict(up_top=True,open_close_pct=-101),
                      dict(up_top=True,open_close_pct=0,direction="DOWN"),
                      dict(up_top=True,open_close_pct=0,close_location=.21)):
            data = dict(self.packet,metrics={FILING.key:dict(metrics,**edits)})
            with self.assertRaises(ValueError):
                validate(data,self.seed,NOW)
        metrics.update(up_top=True,open_close_pct=-1.25)
        validate(self.packet,self.seed,NOW)

    def test_absent_metric_cannot_become_volume_event(self):
        _, market = mock_sources()
        self.packet["metrics"]={}
        z=run(None,market,self.store,self.seed,self.out,now=lambda:NOW,packet=self.packet)
        self.assertEqual(0,z["crosses"])
        self.assertEqual(1,z["held"])
        self.assertEqual("quiet",z["delivery"])
