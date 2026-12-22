"""Exercise both jobs with real Git checkpoints and simulated SEC/Nasdaq/Discord."""
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ipo_monitor import daily, weekday as wd
from ipo_monitor.delivery import DeliveryResult, WebhookCheck
from ipo_monitor.models import Filing, IssuerHistory
from ipo_monitor.sec import SecError
from ipo_monitor.state import StateStore
from test_analysis import BASE
from test_market import FILING, RECORD, NOW, mock_sources, HALTS, DIRECTORY, DIRECTORY_DATA, halts
from test_persistence import git


class Weekdays(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        root = Path(temp.name)
        self.remote = root / "origin.git"
        git(root, "init", "--bare", str(self.remote))
        git(root, "clone", str(self.remote), "run")
        os.chdir(root / "run")
        git(".", "switch", "-c", "main")
        git(".", "config", "user.name", "Test")
        git(".", "config", "user.email", "test@example.org")
        wd.SEED.parent.mkdir()
        live = StateStore(wd.filing_receipts.LEDGER)
        live.data["launch"] = dict(date="2026-12-10", baseline=[])
        live.save()
        wd.SEED.write_text(json.dumps({FILING.key: RECORD}))
        wd.listings.SEED.write_text("{}")
        self.previous = dict(as_of="2026-12-16", status="quiet", ipo_receipts=0, volume_receipts=0)
        daily.RECEIPT.write_text(json.dumps(self.previous))
        wd.REQUEST.write_text('{"date":"2026-12-16"}')
        for file in [daily.IPO, daily.MARKET]:
            s = StateStore(file)
            s.data["last_complete_scan_utc"] = "2026-12-16T13:00:00+00:00"
            s.save()
        git(".", "add", ".")
        git(".", "commit", "-m", "Existing production history")
        git(".", "push", "-u", "origin", "main")
        self.env = dict(GITHUB_EVENT_NAME="schedule", GITHUB_RUN_ID="421", GITHUB_RUN_ATTEMPT="1",
                        GITHUB_REF="refs/heads/main", GITHUB_REPOSITORY=daily.REPOSITORY,
                        SEC_USER_AGENT="Monitor test@example.org", GITHUB_OUTPUT=str(root / "outputs"))
        self.sec, self.market = mock_sources()
        self.sec.requests = 0
        self.sec.listing_hits.side_effect = lambda start,end,**kw: [FILING] if kw.get("form") else []
        self.new = Filing("0000002222","0000002222-26-000011","S-1","2026-12-16","new.htm",company="Harbor")
        self.sec.search.side_effect = lambda start,end,**kw: [FILING] if kw else [self.new]
        self.sec.history.return_value = IssuerHistory(self.new.cik, "Harbor", [self.new])
        self.sec.resolve.side_effect = lambda f,h:f
        self.sec.document.return_value = BASE
        self.clock = self.enterContext(patch.object(wd, "now", return_value=NOW))
        self.enterContext(patch("ipo_monitor.engine.utc_now", return_value=NOW.isoformat()))
        self.enterContext(patch.object(wd, "SecClient", return_value=self.sec))
        self.enterContext(patch.object(wd, "MarketClient", return_value=self.market))
        self.enterContext(patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": ""}))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.hooks = self.enterContext(patch.object(wd, "DiscordWebhook"))
        self.hook = self.hooks.return_value
        self.hook.check.return_value = WebhookCheck(True)
        self.hook.send.side_effect = [DeliveryResult("sent", "3001"), DeliveryResult("sent", "3002")]

    def request(self, data):
        before = wd.head()
        wd.REQUEST.write_text(json.dumps(data))
        git(".", "add", str(wd.REQUEST))
        git(".", "commit", "-m", "Dated wake-up")
        git(".", "push", "origin", "main")
        self.env.update(GITHUB_EVENT_NAME="push", GITHUB_ACTOR=daily.OWNER, PUSH_FORCED="false",
                        BEFORE_SHA=before, GITHUB_SHA=wd.head())

    def prepare(self):
        wd.prepare(self.env)
        output = Path(self.env["GITHUB_OUTPUT"])
        if output.exists():
            fields = dict(x.split("=",1) for x in output.read_text().splitlines())
            self.env["EXPECTED_SHA256"] = fields["sha256"]
            self.assertEqual("true", fields["ready"])

    def test_dated_request_then_native_schedule_does_not_duplicate(self):
        self.request({"date":"2026-12-17"})
        self.prepare()
        self.hooks.assert_not_called()
        self.market.history.assert_not_called()
        wd.deliver(self.env)
        self.env.update(GITHUB_EVENT_NAME="schedule")
        self.prepare()
        wd.deliver(self.env)
        self.assertEqual(1, self.hook.send.call_count)
        self.assertEqual(2, self.sec.search.call_count)
        self.market.history.assert_not_called()
        receipt = json.loads(git(self.remote,"show","main:research/delivery.json"))
        self.assertEqual(("confirmed",1,0,1),(receipt["status"],receipt["ipo_receipts"],
                                               receipt["halt_receipts"],receipt["listed_companies"]))
        self.assertEqual("NASDAQ:DEMO",git(self.remote,"show","main:research/tradingview-listed.txt"))

    def test_weekend_stops_even_a_delayed_run_or_checked_dispatch(self):
        for days in (2,3):
            self.clock.return_value = NOW + timedelta(days=days)
            for kind in ["schedule", "workflow_dispatch", "push"]:
                self.env.update(GITHUB_EVENT_NAME=kind, DELIVER_INPUT="true")
                self.prepare()
                wd.deliver(self.env)
        self.sec.search.assert_not_called()
        self.hooks.assert_not_called()
        self.assertFalse(wd.PACKET.exists())

    def test_preview_cannot_post_or_change_the_ledger(self):
        self.env["GITHUB_EVENT_NAME"] = "workflow_dispatch"
        self.prepare()
        wd.deliver(self.env)
        self.hooks.assert_not_called()
        self.assertFalse(wd.PACKET.exists())
        self.assertEqual("", git(".", "diff", "--name-only"))

    def test_stale_or_extended_request_rejected(self):
        for body in [{"date":"2026-12-14"}, {"date":"2026-12-17","deliver":True}]:
            self.request(body)
            with self.assertRaisesRegex(ValueError,"expired"):
                self.prepare()
        self.sec.search.assert_not_called()

    def test_non_owner_cannot_request(self):
        self.request({"date":"2026-12-17"})
        for edits in (dict(GITHUB_ACTOR="other"), dict(PUSH_FORCED="true")):
            wd.prepare({**self.env,**edits})
        self.sec.search.assert_not_called()

    def test_initial_discovery_reports_safe_error_without_exposing_credentials(self):
        self.sec.search.side_effect = SecError("SEC returned invalid JSON at offset 100.")
        with self.assertRaisesRegex(ValueError, "invalid JSON at offset 100"):
            self.prepare()
        self.sec.search.side_effect = SecError("SEC contact is private@example.com")
        with self.assertRaisesRegex(ValueError, "Inspect health.json") as failure:
            self.prepare()
        self.assertNotIn("private@", str(failure.exception))
        self.hooks.assert_not_called()

    def test_sec_failure_never_advances_or_reports_quiet(self):
        self.sec.search.side_effect = SecError("SEC HTTP 403")
        with self.assertRaisesRegex(ValueError,"403"):
            self.prepare()
        self.hooks.assert_not_called()
        self.assertFalse(wd.PACKET.exists())
        self.assertEqual("",git(".", "diff", "--name-only"))

    def test_wrong_attempt_altered_artifact_or_expired_collection_blocked(self):
        self.prepare()
        with self.assertRaisesRegex(ValueError,"Wrong run"):
            wd.deliver({**self.env,"GITHUB_RUN_ATTEMPT":"2"})
        self.clock.return_value = NOW + timedelta(hours=7)
        with self.assertRaisesRegex(ValueError,"stale"):
            wd.deliver(self.env)
        wd.PACKET.write_bytes(wd.PACKET.read_bytes()+b" ")
        with self.assertRaisesRegex(ValueError,"checksum"):
            wd.deliver(self.env)
        self.hooks.assert_not_called()

    def test_incomplete_inventory_delivers_ipo_and_recovers_without_repeat(self):
        self.sec.json.side_effect = SecError("No directory available")
        self.prepare()
        with self.assertRaisesRegex(ValueError,"inventory incomplete"):
            wd.deliver(self.env)
        self.assertEqual((1,0),daily.confirmed("2026-12-17"))
        self.assertEqual(self.previous, json.loads(daily.RECEIPT.read_text()))
        self.sec.json.side_effect = None
        self.prepare()
        wd.deliver(self.env)
        self.assertEqual(1,self.hook.send.call_count)
        self.assertTrue(daily.already_finished("2026-12-17",(1,0)))

    def test_nasdaq_halt_feed_outage_then_new_halt_and_no_duplicate(self):
        self.market.fetch.side_effect = OSError("outage")
        self.prepare()
        with self.assertRaises(OSError):
            wd.deliver(self.env)
        self.assertEqual(1,self.hook.send.call_count)
        self.market.fetch.side_effect = {DIRECTORY:DIRECTORY_DATA, HALTS:halts("H10")}.__getitem__
        self.prepare()
        wd.deliver(self.env)
        self.assertEqual((1,1),daily.confirmed("2026-12-17"))
        self.assertIn("H10", str(self.hook.send.call_args))
        self.assertNotIn("volume", str(self.hook.send.call_args).lower())
        self.prepare()
        self.assertEqual(2,self.hook.send.call_count)

    def test_ambiguous_discord_result_stops_later_attempts(self):
        self.hook.send.side_effect = [DeliveryResult("uncertain",error="timeout")]
        self.prepare()
        with self.assertRaisesRegex(ValueError,"IPO delivery incomplete"):
            wd.deliver(self.env)
        with self.assertRaisesRegex(ValueError,"unconfirmed"):
            self.prepare()
        self.assertEqual(1,self.hook.send.call_count)

    def test_incomplete_secondary_check_cannot_mark_day_quiet(self):
        self.sec.search.side_effect = lambda start,end,**kw: [FILING] if kw else []
        self.sec.coverage_errors = ["An independent primary document could not be checked."]
        self.prepare()
        with self.assertRaisesRegex(ValueError, "inventory incomplete"):
            wd.deliver(self.env)
        self.assertEqual(self.previous, json.loads(daily.RECEIPT.read_text()))
        self.hook.send.assert_not_called()

    def test_quiet_day_requires_checked_sources(self):
        self.sec.search.side_effect = lambda start,end,**kw: [FILING] if kw else []
        self.prepare()
        wd.deliver(self.env)
        self.assertEqual("quiet", json.loads(daily.RECEIPT.read_text())["status"])
        self.hook.send.assert_not_called()
        self.hook.check.assert_called_once()
        self.market.history.assert_not_called()

    def test_safe_rejection_can_retry(self):
        self.hook.send.side_effect = [DeliveryResult("failed",error="rejected"), DeliveryResult("sent","671")]
        self.prepare()
        with self.assertRaisesRegex(ValueError,"IPO delivery incomplete"):
            wd.deliver(self.env)
        self.prepare()
        wd.deliver(self.env)
        self.assertEqual((1,0),daily.confirmed("2026-12-17"))
        self.assertEqual(2,self.hook.send.call_count)

    def test_monday_snapshot_accepts_verified_friday_final(self):
        monday = NOW + timedelta(days=4)
        self.clock.return_value = monday
        notices = halts(symbol="OTHER").replace(b"Thu, 17 Dec", b"Mon, 21 Dec")
        self.market.fetch.side_effect = {DIRECTORY:DIRECTORY_DATA, HALTS:notices}.__getitem__
        self.new = replace(self.new, form="424B4", filed="2026-12-18")
        self.sec.history.return_value = IssuerHistory(self.new.cik, "Harbor", [self.new])
        with patch("ipo_monitor.engine.utc_now",return_value=monday.isoformat()):
            self.prepare()
            wd.deliver(self.env)
        self.assertEqual((1,0),daily.confirmed("2026-12-21"))
        self.assertLessEqual(json.loads(wd.PACKET.read_text())["start"],"2026-12-18")

    def test_missing_file_stops_before_network(self):
        daily.MARKET.unlink()
        with self.assertRaisesRegex(ValueError,"Missing production"):
            self.prepare()
        self.sec.search.assert_not_called()

    def test_post_guard_rechecks_clock_on_retry(self):
        hook = wd.WeekdayHook(NOW.date())
        hook.send({})
        guard = self.hook.send.call_args.kwargs["before_post"]
        self.assertTrue(guard())
        self.clock.return_value = NOW + timedelta(days=2)
        self.assertFalse(guard())

    def test_central_and_eastern_must_agree_across_midnight(self):
        self.assertIsNone(wd.open_day(datetime(2026,12,21,5,30,tzinfo=timezone.utc)))
        self.assertEqual(date(2026,12,21),wd.open_day(datetime(2026,12,21,6,0,tzinfo=timezone.utc)))
        self.assertIsNone(wd.open_day(datetime(2026,12,19,5,30,tzinfo=timezone.utc)))

    def exchange_sources(self, alongside_ipo=False):
        f = Filing("0000001245", "0000001245-26-000001", "S-1/A", "2026-10-01", "stock.htm")
        cert = replace(f, form="CERT", accession="0000001245-26-000002",
                       filed="2026-12-16", primary_document="cert.pdf")
        if not alongside_ipo:
            self.sec.search.side_effect = lambda start,end,**kw: [FILING] if kw else []
        self.sec.history.side_effect = lambda cik, **kw: (IssuerHistory(cik,"Example", [cert,f]) if cik == f.cik
                                                         else IssuerHistory(cik,"Harbor",[self.new]))
        self.sec.listing_hits.side_effect = lambda start,end,**kw: (
            [cert] if kw.get('form')=='CERT' else
            [f] if kw.get("name")=="Transhare" and kw.get("ciks") else [])
        self.sec.document.side_effect = lambda key: (BASE if key==self.new else
            'We have applied to list our common stock on Nasdaq under the symbol "NEWX" '
            'in connection with our direct listing. Our transfer agent is Transhare Corporation.')
        self.sec.json.return_value = dict(fields=["cik","name","ticker","exchange"],
                    data=[[1234,"Demo","DEMO","Nasdaq"],[1245,"Example","NEWX","Nasdaq"]])
        directory = DIRECTORY_DATA.replace(b"File Creation Time:",
                  b"Y|NEWX|Example common stock|Q|N|N|D\nFile Creation Time:")
        self.market.fetch.side_effect = {DIRECTORY:directory,HALTS:halts(symbol="OTHER")}.__getitem__

    def test_real_checkpoint_listing_only_after_earlier_ipo_and_no_repeat(self):
        self.exchange_sources()
        s = StateStore(daily.IPO)
        s.data["issuers"]["0000001245"]={"first_alert_at":"2025-01-01T11:11:11+00:00"}
        s.save()
        git(".","add",str(daily.IPO))
        git(".","commit","-m","Older alert")
        git(".","push","origin","main")
        self.prepare()
        self.hook.send.assert_not_called()
        wd.deliver(self.env)
        self.assertEqual((0,0,1),daily.confirmed("2026-12-17",details=True))
        self.assertEqual("NASDAQ:DEMO,NASDAQ:NEWX",git(self.remote,"show","main:research/tradingview-listed.txt"))
        receipt=json.loads(git(self.remote,"show","main:research/delivery.json"))
        self.assertEqual(("confirmed",1,0,0),(receipt["status"],receipt["listing_receipts"],
                                              receipt["ipo_receipts"],receipt["halt_receipts"]))
        self.assertIn("Direct listing",str(self.hook.send.call_args))
        self.assertIn("NEWX",str(self.hook.send.call_args))
        self.assertIn("listing:0000001245:",git(self.remote,"show","main:market_state.json"))
        self.prepare()
        wd.deliver(self.env)
        self.assertEqual(1,self.hook.send.call_count)
        self.market.history.assert_not_called()

    def test_failed_listing_does_not_replay_acknowledged_ipo(self):
        self.exchange_sources(alongside_ipo=True)
        self.hook.send.side_effect=[DeliveryResult("sent","789"),DeliveryResult("failed",error="rejected"),
                                    DeliveryResult("sent","790")]
        self.prepare()
        with self.assertRaisesRegex(ValueError,"Exchange alert unconfirmed"):
            wd.deliver(self.env)
        self.assertEqual(self.previous,json.loads(daily.RECEIPT.read_text()))
        self.prepare()
        wd.deliver(self.env)
        self.assertEqual((1,0,1),daily.confirmed("2026-12-17",details=True))
        self.assertEqual(3,self.hook.send.call_count)

    def test_exchange_failure_preserves_previous_list_and_receipts(self):
        self.exchange_sources(alongside_ipo=True)
        self.sec.listing_hits.side_effect=SecError("missing registrations")
        self.prepare()
        with self.assertRaisesRegex(ValueError,"inventory incomplete"):
            wd.deliver(self.env)
        self.assertEqual(self.previous,json.loads(daily.RECEIPT.read_text()))
        self.assertFalse(wd.radar.LIST_PATH.exists())
        self.assertEqual((1,0,0),daily.confirmed("2026-12-17",details=True))

    def test_halt_html_response_retries_before_delivery(self):
        self.exchange_sources()
        fetch = self.market.fetch.side_effect
        self.market.fetch.side_effect = [fetch(DIRECTORY), b"<html>temporarily unavailable", fetch(HALTS)]
        self.prepare()
        with patch.object(wd, "time") as retry_clock:
            wd.deliver(self.env)
        retry_clock.sleep.assert_called_once_with(2)
        self.assertNotIn("Halt feed unavailable", str(self.hook.send.call_args))
        self.assertEqual(1, self.hook.send.call_count)

    def test_halt_outage_keeps_listing_alert_then_retries_only_halts(self):
        self.exchange_sources()
        fetch = self.market.fetch.side_effect
        self.market.fetch.side_effect = [fetch(DIRECTORY)] + [b"<html>no feed"] * 3
        self.prepare()
        with patch.object(wd, "time"), self.assertRaisesRegex(wd.DataError, "halt feed incomplete"):
            wd.deliver(self.env)
        self.assertEqual((0,0,1), daily.confirmed("2026-12-17", details=True))
        self.assertIn("Halt feed unavailable", str(self.hook.send.call_args))
        self.assertEqual(self.previous, json.loads(daily.RECEIPT.read_text()))
        self.market.fetch.side_effect = {DIRECTORY:fetch(DIRECTORY), HALTS:halts("H10",symbol="NEWX")}.__getitem__
        self.prepare()
        wd.deliver(self.env)
        self.assertEqual((0,1,1), daily.confirmed("2026-12-17", details=True))
        self.assertIn("H10",str(self.hook.send.call_args))
        self.assertEqual(2, self.hook.send.call_count)

    def test_unacknowledged_listing_cannot_be_replayed(self):
        self.exchange_sources()
        self.hook.send.side_effect=[DeliveryResult("uncertain",error="timeout")]
        self.prepare()
        with self.assertRaisesRegex(ValueError,"Exchange alert unconfirmed"):
            wd.deliver(self.env)
        with self.assertRaisesRegex(ValueError,"unconfirmed"):
            self.prepare()
        self.assertEqual(1,self.hook.send.call_count)

    def live_receipt(self, f, status="sent"):
        store = StateStore(wd.filing_receipts.LEDGER)
        store.data["outbox"][f.accession] = dict(cik=f.cik, filing_key=f.key, status=status, payload={},
                                                sent_at=NOW.isoformat(), message_id="702")
        store.save()
        git(".", "add", str(wd.filing_receipts.LEDGER))
        git(".", "commit", "-m", "Filing already covered")
        git(".", "push", "origin", "main")
        self.hook.edit.return_value = DeliveryResult("sent", "702", edited=True)

    def test_intraday_first_during_daily_collection_edits_ipo_once(self):
        self.prepare()
        self.live_receipt(self.new)
        wd.deliver(self.env)
        self.hook.send.assert_not_called()
        self.assertEqual("702", self.hook.edit.call_args.args[0])
        self.assertEqual((0,0,0),daily.confirmed("2026-12-17",details=True))
        self.assertEqual(1, json.loads(daily.RECEIPT.read_text())["updated_in_place"])
        self.prepare()
        wd.deliver(self.env)
        self.hook.edit.assert_called_once()

    def test_listing_upgrades_in_place_without_second_post(self):
        self.exchange_sources()
        self.live_receipt(Filing("0000001245","0000001245-26-000002","CERT","2026-12-16"))
        self.prepare()
        wd.deliver(self.env)
        self.hook.send.assert_not_called()
        self.assertEqual(1, json.loads(daily.RECEIPT.read_text())["updated_in_place"])
        self.assertIn("Listing matched", str(self.hook.edit.call_args))

    def test_ambiguous_fast_receipt_does_not_create_daily_duplicate(self):
        self.live_receipt(self.new, "uncertain")
        self.prepare()
        with self.assertRaisesRegex(ValueError,"Unresolved intraday"):
            wd.deliver(self.env)
        self.hook.send.assert_not_called()
        self.hook.edit.assert_not_called()
