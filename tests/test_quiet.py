import copy
import json
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import Mock

from ipo_monitor import quiet
from ipo_monitor.delivery import DiscordWebhook
from ipo_monitor.forward import observe
from ipo_monitor.market import Bar, sessions
from ipo_monitor.radar import deliver_once
from ipo_monitor.snapshot import validate
from test_delivery import URL, receipt
from test_market import NOW, FILING, RECORD
import test_snapshot

S = "2026-12-16"
DAYS = sessions(date(2026, 10, 1), date.fromisoformat(S))[-28:]


def tape(volume=100000, barsize=4, gap=4):
    bars = {day: Bar(day, 4, 4.04, 3.96, 4, 25000) for day in DAYS}
    bars[DAYS[-1]] = Bar(DAYS[-1], gap, max(4.15, gap), 3.95, barsize, volume)
    return bars


def example(status="matched"):
    demo = test_snapshot.Handoff()
    demo.setUp()
    packet = copy.deepcopy(demo.packet)
    demo.doCleanups()
    metric = dict(packet["metrics"][FILING.key], review=packet["quiet_reviews"][FILING.key])
    if status != "matched":
        metric["review"][0]["filing"] = dict(status=status, evidence=None)
    return dict(metric, screenable=True, key=FILING.key, ticker="DEMO", cik=FILING.cik)


class QuietThresholds(unittest.TestCase):
    def test_ratio_boundaries_ignore_rounding(self):
        for shares, good in [(74999,False),(75000,True),(249999,True),(250000,False)]:
            stats = quiet.statistics(tape(shares), DAYS[-26:], FILING.filed)
            self.assertEqual(not quiet.reasons(stats), good)

    def test_gap_and_close_boundaries(self):
        s = quiet.statistics(tape(gap=4.20),DAYS[-26:],FILING.filed)
        self.assertEqual(500, s["gap_bp"])
        self.assertFalse(quiet.reasons(s))
        self.assertTrue(quiet.reasons(quiet.statistics(tape(gap=4.200001),DAYS[-26:],FILING.filed)))
        for field, value in [("gap_bp",-501), ("change_bp",501), ("change_bp",-501),("range_bp",0),
                             ("range_bp",1001), ("high_bp",1001), ("low_bp",-1001),("volume_k",1000),
                             ("dollars",99999),("dollars",5000000),("prior_rv",30000), ("prior_k",1000),
                             ("drift_bp",1001),("swing_bp",4000)]:
            with self.subTest(field=field):
                self.assertTrue(quiet.reasons({**s, field:value}))

    def test_unexplained_step_or_missing_print(self):
        b = tape()
        b[DAYS[-17]] = Bar(DAYS[-17],8,8,8,8,10000)
        self.assertIn("baseline discontinuity", quiet.reasons(quiet.statistics(b,DAYS[-26:],FILING.filed)))
        del b[DAYS[-17]]
        self.assertFalse(quiet.windows(b,DAYS,FILING.filed))
        self.assertFalse(quiet.windows(tape(),DAYS,DAYS[-25].isoformat()))

    def test_december_counterexamples_both_excluded(self):
        for shares,prior,op,high,low,close,average in [
            (30475920,2.47,3.91,4.33,3.23,3.64,1041545),
            (8433629,2.64,2.64,2.74,2.55,2.72,2135817)]:
            data = {day: Bar(day,prior,prior,prior,prior,average) for day in DAYS}
            data[DAYS[-1]] = Bar(DAYS[-1],op,high,low,close,shares)
            self.assertIn("at least 1M shares",quiet.reasons(quiet.statistics(data,DAYS[-26:],FILING.filed)))

    def test_high_day_closing_flat_has_no_exemption(self):
        b = tape()
        b[DAYS[-1]] = Bar(DAYS[-1],4,5.6,3.99,4,100000)
        s = quiet.statistics(b,DAYS[-26:],FILING.filed)
        self.assertEqual(s["change_bp"],0)
        self.assertIn("intraday excursion over 10%",quiet.reasons(s))


class QuietRouting(unittest.TestCase):
    def test_purchase_required_by_default_and_cannot_be_faked_by_missing_data(self):
        self.assertEqual("matched",quiet.decide(example(),S,NOW,set())["route"])
        for status in ("none","unavailable","amendment"):
            self.assertEqual("research",quiet.decide(example(status),S,NOW,set(),send_unconfirmed=False)["route"])
        self.assertEqual("watch",quiet.decide(example("none"),S,NOW,set(),send_unconfirmed=True)["route"])
        self.assertEqual("research",quiet.decide(example("unavailable"),S,NOW,set(),send_unconfirmed=True)["route"])
        self.assertEqual("excluded",quiet.decide(dict(example(),review=[]),S,NOW,set())["route"])
        self.assertEqual("held",quiet.decide(dict(example(),halts=[{}]),S,NOW,set())["route"])

    def test_prior_session_disclosure_and_deduplication(self):
        row = example()
        item = row["review"][0]
        follow = dict(item["stats"], rv=10000, prior_rv=40000, prior_k=100)
        row["review"].append(dict(session="2026-12-17",stats=follow))
        today = "2026-12-17"
        d = quiet.decide(row,today,NOW+timedelta(days=1),set())
        self.assertEqual(d["session"], S)
        self.assertEqual("matched",d["route"])
        self.assertEqual("duplicate",quiet.decide(row,today,NOW+timedelta(days=1),{d["receipt_key"]})["route"])
        follow["gap_bp"]=501
        self.assertEqual("expanded",quiet.decide(row,today,NOW+timedelta(days=1),set())["route"])

    def test_two_small_moves_cannot_mask_continued_expansion(self):
        stats = dict(example()["review"][0]["stats"], rv=15000, change_bp=300)
        self.assertFalse(quiet.later_move([dict(stats=stats)]))
        self.assertTrue(quiet.later_move([dict(stats=stats)]*2))

    def test_opening_bell_holiday_and_dst(self):
        for event,stamp in ((S,"2026-12-17T14:30:00+00:00"),
                            ("2026-07-02","2026-07-06T13:30:00+00:00"),
                            ("2026-12-24","2026-12-28T14:30:00+00:00")):
            self.assertEqual(quiet.deadline(event),datetime.fromisoformat(stamp))
        opening=quiet.deadline(S)
        self.assertEqual("late",quiet.decide(example(),S,opening,set())["route"])
        self.assertEqual("matched",quiet.decide(example(),S,opening-timedelta(seconds=1),set())["route"])

    def test_rejection_of_tampered_packet(self):
        fixture=test_snapshot.Handoff()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        for changes in [dict(rv=True),dict(prior_rv=0),dict(gap_bp=777),dict(dollars=5),
                        dict(change_bp=-10),dict(extra=5),dict(range_bp=-1),dict(volume_k=1.1)]:
            packet=copy.deepcopy(fixture.packet)
            packet["quiet_reviews"][FILING.key][0]["stats"].update(changes)
            with self.assertRaises(ValueError):
                validate(packet,fixture.seed,NOW)
        packet=copy.deepcopy(fixture.packet)
        packet["quiet_reviews"][FILING.key][0]["filing"]["evidence"]["transaction_date"]="2026-12-15"
        with self.assertRaises(ValueError):
            validate(packet,fixture.seed,NOW)

    def test_retry_straddling_open_sends_only_halts(self):
        clock=[quiet.deadline(S)-timedelta(seconds=1)]
        calls=[]
        def post(url, body):
            calls.append(body["content"])
            return (429, {"Retry-After":"2"}, b"") if len(calls)==1 else receipt()
        def sleep(seconds):
            clock[0]+=timedelta(seconds=seconds)
        hook=DiscordWebhook(URL,request=post,sleep=sleep)
        store=Mock(data={"outbox":{}})
        status=deliver_once(store,hook,S,dict(content="early"),lambda:clock[0],
                            ["stop"],["event"],dict(content="halt"))
        self.assertEqual(["early","halt"],calls)
        self.assertEqual("sent", status)
        self.assertEqual([],store.data["outbox"]["volume:"+S]["quiet_keys"])

    def test_match_known_before_open_is_counted_once_even_if_card_capped(self):
        book = {}
        row = example()
        row["quiet"] = quiet.decide(row, S, NOW, set())
        self.assertEqual(row["quiet"]["route"], "matched")
        observe(book, [row], S, NOW)
        first = book[f"{S}:{row['cik']}"]
        self.assertEqual(first["lane"], "Form 4 by next open")
        # An omitted card has no Discord receipt, even though the filing
        # was known when the original observation was recorded.
        row.update(status="BELOW 3×", open_close_pct=1.5)
        observe(book, [row], "2026-12-17", NOW + timedelta(days=1))
        observe(book, [row], "2026-12-18", NOW + timedelta(days=2))
        self.assertEqual(len(book), 1)
        self.assertEqual(first["outcome"], "observed")
        self.assertEqual(first["gross_pct"], 1.5)

    def test_followup_after_late_original_starts_its_own_clock(self):
        book = {}
        row = example()
        opening = quiet.deadline(S)
        row["quiet"] = quiet.decide(row, S, opening, set())
        observe(book, [row], S, opening)
        row.update(status="BELOW 3×", open_close_pct=1.5, quiet=dict(route="matched", session=S))
        observe(book, [row], "2026-12-17", NOW + timedelta(days=1))
        self.assertEqual(book[f"{S}:{row['cik']}"]["outcome"], "late")
        follow = book[f"filing:{row['cik']}:{S}"]
        self.assertEqual((follow["outcome"], follow["target"]), ("pending", "2026-12-18"))

    def test_disclosure_cannot_be_backdated_or_counted_twice(self):
        book={}
        row=example("none")
        row["quiet"]=quiet.decide(row,S,NOW,set(),send_unconfirmed=False)
        observe(book,[row],S,NOW)
        first=next(iter(book.values()))
        self.assertEqual("quiet, unconfirmed",first["lane"])
        row.update(status="BELOW 3×",open_close_pct=-1,quiet=dict(route="matched",session=S))
        observe(book,[row],"2026-12-17",NOW+timedelta(days=1))
        observe(book,[row],"2026-12-18",NOW+timedelta(days=2))
        self.assertEqual(2,len(book))
        delayed=next(v for v in book.values() if v["lane"]=="delayed Form 4")
        self.assertEqual("2026-12-18",delayed["target"])
        self.assertEqual("quiet, unconfirmed",first["lane"])
