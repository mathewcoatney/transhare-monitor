import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from ipo_monitor.delivery import DeliveryResult
from ipo_monitor.market import (
    Bar, DataError, MarketClient, DIRECTORY, HALTS, STATUS, parse_bars, parse_directory,
    parse_halts, sec_pairs, sessions, measure
)
from ipo_monitor.models import Filing, IssuerHistory
from ipo_monitor.radar import (
    deliver_once, digest, final_record, inventory, listed_text, new_halts, run, screen, universe
)
from ipo_monitor.state import StateError, StateStore

NOW = datetime(2026, 12, 17, 13, 17, tzinfo=timezone.utc)
DAYS = sessions(date(2026, 11, 1), date(2026, 12, 16))[-22:]
FILING = Filing("0000001234", "0000001234-26-000001", "424B4", "2026-01-12", "ipo.htm", company="Demo")
RECORD = dict(disposition="eligible", issuer="Demo", ticker="DEMO", exchange="NASDAQ",
              spac=False, agent="Transhare Corporation", filed=FILING.filed, url=FILING.url)
PAIRS = {(FILING.cik, "DEMO", "NASDAQ")}
LISTING = {"DEMO": ("NASDAQ", "N", "Demo Corp Ordinary Shares")}
TICKERS = {"fields": ["cik", "name", "ticker", "exchange"], "data": [[1234, "Demo Corp", "DEMO", "Nasdaq"]]}
DIRECTORY_DATA = (b"Nasdaq Traded|Symbol|Security Name|Listing Exchange|ETF|Test Issue|Financial Status\n"
                  b"Y|DEMO|Demo Corp Ordinary Shares|Q|N|N|N\nFile Creation Time: 1217202607:00||||||\n")


def halts(code="LUDP", symbol="DEMO", count=1):
    return f"""<rss xmlns:n="http://www.nasdaqtrader.com/"><channel>
    <pubDate>Thu, 17 Dec 2026 13:16:30 GMT</pubDate><n:numItems>{count}</n:numItems>
    <item><n:IssueSymbol>{symbol}</n:IssueSymbol><n:HaltDate>12/16/2026</n:HaltDate>
    <n:HaltTime>14:20:00</n:HaltTime><n:ReasonCode>{code}</n:ReasonCode>
    <n:ResumptionTradeTime>14:25:00</n:ResumptionTradeTime></item></channel></rss>""".encode()


def tape(volumes=None):
    return {d: Bar(d, 4.0, 5.0, 3.0, 4.8 if i == 21 else 4.0, v)
            for i, (d, v) in enumerate(zip(DAYS, volumes or [100]*21+[300]))}


def mock_sources():
    sec = Mock()
    sec.search.return_value = [FILING]
    sec.json.return_value = TICKERS
    market = Mock()
    market.fetch.side_effect = {DIRECTORY: DIRECTORY_DATA, HALTS: halts(symbol="OTHER")}.__getitem__
    market.history.return_value = tape()
    return sec, market


class MarketTests(unittest.TestCase):
    def test_excludes_day_scored_and_uses_exact_threshold(self):
        z = measure(tape(), DAYS, FILING.filed)
        self.assertEqual((3, 1, "NEW 3×"), (z["rvol"], z["previous_rvol"], z["status"]))
        self.assertAlmostEqual(.9, z["close_location"])
        self.assertEqual(20, z["change_pct"])

    def test_continuation_is_not_another_ignition(self):
        z = measure(tape([100]*20+[350, 600]), DAYS, FILING.filed)
        self.assertEqual("CONTINUATION", z["status"])

    def test_rounded_threshold_cannot_create_event(self):
        z = measure(tape([100000]*21+[299999]), DAYS, FILING.filed)
        self.assertEqual("BELOW 3×", z["status"])

    def test_ignores_future_data(self):
        data = tape()
        data[NOW.date()] = Bar(NOW.date(), 4, 4, 4, 4, 900000)
        self.assertEqual(measure(tape(), DAYS, FILING.filed), measure(data, DAYS, FILING.filed))

    def test_missed_sessions_are_not_compressed(self):
        data = tape()
        del data[DAYS[5]]
        self.assertIn("HOLD", measure(data, DAYS, FILING.filed)["status"])
        self.assertIn("HOLD", measure(tape([0]+[100]*20+[300]), DAYS, FILING.filed)["status"])

    def test_no_preipo_history_or_guess_for_new_names(self):
        self.assertIn("under 22", measure(tape(), DAYS, str(DAYS[1]))["status"])
        self.assertIn("under 22", measure(tape(), DAYS[1:], FILING.filed)["status"])

    def test_flat_range_has_no_location(self):
        data = tape()
        data[DAYS[-1]] = Bar(DAYS[-1], 4, 4, 4, 4, 300)
        z = measure(data, DAYS, FILING.filed)
        self.assertIsNone(z["close_location"])
        self.assertEqual("FLAT", z["direction"])

    def test_calendar_holidays_and_early_closes(self):
        self.assertNotIn(date(2026, 11, 26), DAYS)
        self.assertIn(date(2026, 11, 27), DAYS)
        self.assertEqual([date(2026, 12, 24)], sessions(date(2026, 12, 24), date(2026, 12, 27)))
        with self.assertRaises(DataError):
            sessions(date(2029, 1, 1), date(2029, 1, 4))

    def test_numeric_schema(self):
        row = dict(date="12/16/2026", open="$1.00", close="$1.50", low="$0.63", high="$2", volume="1,340")
        def parse(rows, symbol="DEMO", count=1):
            return parse_bars(json.dumps({"status": {"rCode": 200}, "data": {"symbol": symbol,
                "totalRecords": count, "tradesTable": {"rows": rows}}}).encode(), "DEMO", DAYS[0], DAYS[-1])
        self.assertEqual(1340, parse([row])[DAYS[-1]].volume)
        self.assertEqual(0, parse([dict(row, volume="N/A")])[DAYS[-1]].volume)
        for bad in (dict(high="$0.01"), dict(low="$2"), dict(close="NaN"), dict(volume="-1"),
                    dict(date="12/17/2026"), dict(volume="1.5")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse([dict(row, **bad)])
        for args in [([row], "OTHER"), ([row, row], "DEMO", 2), ([row], "DEMO", 2), ([],)]:
            with self.assertRaises(DataError):
                parse(*args)

    def test_never_fetches_untrusted_symbol(self):
        with self.assertRaises(DataError):
            MarketClient(fetch=lambda _: self.fail()).history("../../other", DAYS[0], DAYS[-1])

    def test_precise_halt_codes_and_timestamp(self):
        for code, reason in [("T12","information requested"), ("H10","SEC suspension"),
                             ("H4","listing noncompliance"), ("H9","filings not current"),
                             ("H11","regulatory concern"), ("LUDP","volatility pause"),
                             ("TEST","verify code")]:
            stamp, result = parse_halts(halts(code), NOW)
            self.assertEqual(reason, result["DEMO"][0]["reason"])
            self.assertIn("13:16", stamp)

    def test_stale_malformed_or_truncated_halts_block_signals(self):
        for raw, now in ((halts(), NOW+timedelta(minutes=12)), (halts(), NOW-timedelta(minutes=12)),
                         (b"<html/>", NOW), (halts(count=3), NOW), (b"not xml", NOW)):
            with self.assertRaises(ValueError):
                parse_halts(raw, now)

    def test_dual_directory_identity(self):
        self.assertEqual(PAIRS, sec_pairs(TICKERS))
        self.assertEqual(LISTING, parse_directory(DIRECTORY_DATA, NOW.date()))
        for raw in [b"", DIRECTORY_DATA.replace(b"1217", b"1201"),
                    DIRECTORY_DATA.replace(b"|Q|N|N|", b"|Q|N|Y|")]:
            with self.assertRaises(ValueError):
                parse_directory(raw, NOW.date())

    def test_wrong_cik_changed_symbol_or_venue_do_not_match(self):
        for change in ({"ticker":"NEW"}, {"exchange":"NYSE"}, {"ticker":""}):
            self.assertEqual("", listed_text(universe({FILING.key: dict(RECORD, **change)}, PAIRS, LISTING)))
        self.assertFalse(universe({FILING.key:RECORD}, {("0000001235","DEMO","NASDAQ")}, LISTING)[0]["listed"])

    def test_financial_flags_and_unit_exclusion(self):
        for flag in list(STATUS) + ["", "X"]:
            row = universe({FILING.key:RECORD}, PAIRS, {"DEMO":("NASDAQ",flag,"Demo")})[0]
            self.assertFalse(row["screenable"])
        for security in ("Units", "Rights", "Warrants", "Preferred Stock"):
            rows = universe({FILING.key: RECORD}, PAIRS, {"DEMO":("NASDAQ","N","Demo "+security)})
            self.assertFalse(rows[0]["screenable"])
            self.assertEqual("", listed_text(rows))
        self.assertFalse(universe({FILING.key: dict(RECORD, spac=True)}, PAIRS, LISTING)[0]["screenable"])

    def test_duplicated_final_has_one_instrument(self):
        rows = universe({FILING.key:RECORD,FILING.key+"2":RECORD},PAIRS,LISTING)
        self.assertEqual("NASDAQ:DEMO\n",listed_text(rows))
        self.assertEqual(1,sum(r["screenable"] for r in rows))

    def test_halt_even_with_scheduled_restart_blocks_volume_cross(self):
        rows = universe({FILING.key:RECORD},PAIRS,LISTING)
        market = Mock()
        market.fetch.return_value = halts()
        market.history.return_value = tape()
        session, stamp = screen(rows,market,NOW.date(),[],lambda:NOW)
        self.assertFalse(rows[0]["screenable"])
        embed = digest(rows,session,stamp)["embeds"][0]
        self.assertIn("0 new", embed["description"])
        self.assertIn("LUDP",embed["fields"][0]["value"])

    def test_no_halt_source_never_assumes_clear(self):
        rows = universe({FILING.key:RECORD},PAIRS,LISTING)
        market = Mock()
        market.fetch.return_value = b"bad"
        market.history.return_value = tape()
        errors = []
        session, stamp = screen(rows,market,NOW.date(),errors,lambda:NOW)
        self.assertTrue(errors)
        self.assertFalse(rows[0]["screenable"])
        self.assertIsNone(digest(rows,session,stamp))

    def test_history_at_final_ignores_later_annual_report(self):
        sec = Mock()
        later = Filing(FILING.cik, "0000001234-26-000002", "10-K", "2026-06-30")
        sec.history.return_value = IssuerHistory(FILING.cik, "Demo", [FILING,later])
        sec.resolve.return_value = FILING
        sec.document.return_value = ('This is our initial public offering. Our common stock has been '
            'approved for listing on Nasdaq under the symbol "DEMO". Our transfer agent is Transhare Corporation.')
        self.assertEqual("eligible", final_record(sec,FILING)["disposition"])

    def test_immutable_final_cache_and_corruption(self):
        sec, _ = mock_sources()
        errors = []
        self.assertEqual({FILING.key:RECORD}, inventory(sec,NOW.date(),{FILING.key:RECORD},errors))
        sec.history.assert_not_called()
        self.assertFalse(inventory(sec,NOW.date(),{FILING.key:dict(RECORD,url="https://example.org")},errors))
        self.assertTrue(errors)


class VolumeDeliveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.out = Path(folder.name)
        self.store = StateStore(self.out/"state.json")
        self.webhook = Mock()
        self.webhook.send.return_value = DeliveryResult("sent","1024")

    def scan(self, post=True):
        sec, market = mock_sources()
        days = sessions(NOW.date()-timedelta(days=60), NOW.date()-timedelta(days=1))[-28:]
        bars = {d: Bar(d, 4, 4.05, 3.95, 4, 25_000) for d in days}
        bars[days[-1]] = Bar(days[-1], 4, 4.08, 3.95, 4.02, 100_000)
        market.history.return_value = bars
        evidence = dict(ticker="DEMO", transaction_date="2026-12-16", filed="2026-12-16",
                        shares=250, price=4.0, url=FILING.index_url)
        with patch("ipo_monitor.disclosures.search", return_value=dict(status="matched", evidence=evidence)):
            return run(sec,market,self.store,{FILING.key:RECORD},self.out,
                       webhook=self.webhook if post else None,now=lambda:NOW)

    def test_nonmutating_volume_preview(self):
        self.assertEqual("preview", self.scan(False)["delivery"])
        self.assertFalse(self.store.path.exists())
        self.assertIn("DEMO",(self.out/"volume.md").read_text())
        self.webhook.send.assert_not_called()

    def test_one_digest_and_observation_per_session(self):
        self.assertEqual("sent",self.scan()["delivery"])
        self.assertEqual("already sent",self.scan()["delivery"])
        self.assertEqual(1,len(self.store.data["observations"]))
        self.webhook.send.assert_called_once()
        self.assertEqual({"parse":[]},self.webhook.send.call_args.args[0]["allowed_mentions"])

    def test_uncertain_receipt_suspends_replay(self):
        self.webhook.send.return_value = DeliveryResult("uncertain")
        self.assertFalse(self.scan()["healthy"])
        self.assertFalse(self.scan()["healthy"])
        self.webhook.send.assert_called_once()

    def test_no_post_after_remote_checkpoint_error(self):
        self.store.checkpoint = Mock(side_effect=RuntimeError)
        with self.assertRaises(StateError):
            deliver_once(self.store,self.webhook,"session",{"content":"example"},lambda:NOW)
        self.webhook.send.assert_not_called()

    def test_long_cooldown_cannot_be_bypassed_by_rerun(self):
        self.webhook.send.return_value = DeliveryResult("failed",retry_after=86400)
        self.assertEqual("failed",self.scan()["delivery"])
        self.assertEqual("cooldown",self.scan()["delivery"])
        self.webhook.send.assert_called_once()

    def test_unchanged_halt_not_repeated(self):
        row = dict(cik="123",ticker="DEMO",halts=parse_halts(halts("T12"),NOW)[1]["DEMO"])
        keys = new_halts([row],self.store.data)[0]["halt_keys"]
        deliver_once(self.store,self.webhook,"session",{"content":"example"},lambda:NOW,keys)
        self.assertEqual([],new_halts([row],self.store.data))
        row["halts"][0]["code"]="H10"
        self.assertTrue(new_halts([row],self.store.data))


if __name__ == "__main__":
    unittest.main()
