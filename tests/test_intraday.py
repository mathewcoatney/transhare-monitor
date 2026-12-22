"""Release tests for the two publishers, network faults and durable cross-run identity."""
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from ipo_monitor import daily, filing_receipts, intraday as live, weekday
from ipo_monitor.delivery import DeliveryResult, DiscordWebhook, WebhookCheck
from ipo_monitor.models import Filing, IssuerHistory
from ipo_monitor.sec import SecError
from ipo_monitor.state import StateStore, StateError
from test_delivery import URL, MESSAGE_ID, receipt
from test_persistence import git
from test_sec import client, hit, page, response

NOW = datetime(2026, 12, 22, 16, 31, tzinfo=timezone.utc)
DAY = NOW.date()
CIK = "0001234567"


def filing(n=1, kind="8-K", day=DAY):
    return Filing(CIK, f"0001234567-26-{n:06d}", kind, day.isoformat())


def sources(*rows):
    sec = Mock(requests=6)
    sec.listing_hits.side_effect = lambda *_args, **kw: list(rows) if kw.get("name") == "VStock" else []
    sec.history.return_value = IssuerHistory(CIK, "Acme Inc", list(rows), ["ACME"])
    return sec


class Discovery(unittest.TestCase):
    def test_exhibits_issuers_and_multiple_names_collapse_by_accession(self):
        def fetch(url, *_):
            q = parse_qs(urlsplit(url).query, keep_blank_values=True)
            if q["forms"] != [""]:
                return response(page([]))
            data = []
            for doc in ("ex4.htm", "ex10.htm"):
                a = hit()
                a["_id"] = filing().accession + ":" + doc
                a["_source"].update(form="8-K", file_date=DAY.isoformat(), ciks=[CIK, "0001122334"])
                data.append(a)
            return response(page(data))
        sec = client(fetch)
        rows, counts, errors = live.discover(sec, DAY, DAY, set())
        self.assertEqual([], errors)
        self.assertEqual(6, sec.requests)
        self.assertEqual(1, len(rows))
        self.assertEqual(1, counts["Transhare"])
        row = rows[filing().accession]
        self.assertEqual(["Transhare", "VStock"], row["names"])
        self.assertEqual("Example Holdings", row["issuer"])
        self.assertEqual("ex4.htm", row["document"])
        self.assertEqual("", row["filing"]["primary_document"])
        self.assertIn("ex4.htm", json.dumps(live.card(row)))

    def test_unnamed_certificate_uses_prior_issuer_link_with_date_limit(self):
        cert, old = filing(3,"CERT"), filing(1,"10-K",DAY-timedelta(days=300))
        def get(*args, **kw):
            if kw.get("form") == "CERT":
                return [cert]
            if kw.get("name") == "Transhare" and kw.get("ciks") == [CIK]:
                return [old]
            return []
        sec = Mock()
        sec.listing_hits.side_effect = get
        rows, _, errors = live.discover(sec, DAY, DAY, set())
        self.assertFalse(errors)
        row = rows[cert.accession]
        self.assertEqual(cert, live.validate(row, DAY, DAY))
        self.assertIn(old.index_url, str(live.card(row)))
        self.assertIn("earlier", str(live.card(row)))
        row["earlier"]["Transhare"]["cik"] = "0000009999"
        with self.assertRaises(ValueError):
            live.validate(row, DAY, DAY)
        old = filing(1,"10-K",DAY-timedelta(days=730))
        self.assertFalse(live.discover(sec,DAY,DAY,set())[0])

    def test_search_exhaustion_isolated_but_rate_limit_stops_the_run(self):
        for status, attempts, omitted in [(503, 13, ["Transhare"]), (429, 4, sorted(live.QUERIES)),
                                         (403, 1, sorted(live.QUERIES))]:
            def fetch(url, *_):
                if "Transhare" in url:
                    return response({}, status)
                return response(page([]))
            sec = client(fetch)
            with redirect_stdout(io.StringIO()):
                _, counts, errors = live.discover(sec, DAY, DAY, set())
            self.assertEqual(omitted, errors)
            self.assertEqual(attempts, sec.requests)
            self.assertEqual(len(live.QUERIES)-len(omitted), len(counts))

    def test_single_day_server_error_recovers_after_backoff(self):
        responses = iter([response({}, 502)] * 4 + [response(page([]))] * 6)
        sec = client(lambda *_:next(responses))
        sec.sleep = Mock()
        rows, counts, errors = live.discover(sec, DAY, DAY, set())
        self.assertFalse(errors)
        self.assertEqual(6, len(counts))
        self.assertEqual(10, sec.requests)
        sec.sleep.assert_any_call(16)

    def test_card_links_only_to_sec_and_escapes_mentions(self):
        f = filing(7,"S-3/A")
        item = live.discover(sources(f), DAY, DAY, set())[0][f.accession]
        item["issuer"] = "@everyone **test** <@123>"
        payload = live.card(item)
        self.assertEqual([], payload["allowed_mentions"]["parse"])
        self.assertNotIn("@everyone", str(payload))
        self.assertEqual([f.accession], filing_receipts.references(payload))
        item["document"] = "../bogus"
        with self.assertRaises(ValueError):
            live.validate(item, DAY, DAY)

    def test_optional_metadata_outage_still_returns_indexed_filing(self):
        f = filing()
        sec = sources(f)
        sec.history.side_effect = SecError("Not in issuer submissions yet")
        row = live.discover(sec, DAY, DAY, set())[0][f.accession]
        live.enrich(sec, row)
        self.assertIn(f.index_url, str(live.card(row)))
        self.assertFalse(row["ticker"])

    def test_market_hours_dst_and_weekend(self):
        for day in ("2026-12-22", "2026-07-15"):
            base = datetime.fromisoformat(day).replace(tzinfo=live.CLOCK)
            for hour, minute, expected in [(4,59,False),(5,0,True),(21,59,True),(22,0,False)]:
                self.assertEqual(expected, bool(live.open_date(base.replace(hour=hour,minute=minute).astimezone(timezone.utc))))
        self.assertIsNone(live.open_date(NOW + timedelta(days=4)))
        self.assertIsNone(live.open_date(NOW + timedelta(days=5)))

    def test_long_gap_extends_catchup(self):
        state = dict(launch={"date":"2026-12-01"}, last_complete_scan_utc="2026-12-11T12:00:00+00:00")
        self.assertEqual(date(2026,12,4), live.window(state, DAY))
        state["last_complete_scan_utc"] = None
        self.assertEqual(date(2026,12,1), live.window(state, DAY))

    def test_edit_uses_scoped_patch_and_exact_returned_id(self):
        call = Mock(return_value=receipt())
        hook = DiscordWebhook(URL + "?thread_id=100", request=call)
        payload = {"username":"new", "embeds":[{}], "allowed_mentions":{"parse":["everyone"]}}
        result = hook.edit(MESSAGE_ID, payload)
        call.assert_called_once_with(URL + "/messages/" + MESSAGE_ID + "?thread_id=100",
                                     {"embeds":[{}],"allowed_mentions":{"parse":[]}},method="PATCH")
        self.assertTrue(result.edited)
        self.assertEqual("sent", result.status)
        self.assertEqual("failed", hook.edit("999", payload).status)
        call.side_effect = TimeoutError()
        self.assertEqual("failed", hook.edit(MESSAGE_ID, payload).status)
        self.assertEqual(["PATCH"] * 3, [c.kwargs["method"] for c in call.call_args_list])

    def test_no_executable_code_or_partial_pull_request_delivery(self):
        self.assertIsNone(live.trigger(dict(GITHUB_RUN_ID="1", GITHUB_REPOSITORY=daily.REPOSITORY,
                                           GITHUB_REF="refs/heads/main", GITHUB_EVENT_NAME="pull_request"), NOW))
        for repo, branch in [(daily.REPOSITORY,"refs/heads/topic"),("someone/other","refs/heads/main")]:
            with self.assertRaises(ValueError):
                live.trigger(dict(GITHUB_REPOSITORY=repo, GITHUB_REF=branch, GITHUB_EVENT_NAME="schedule"), NOW)


class Runs(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        here = Path(root.name)
        self.remote = here / "remote.git"
        git(here, "init","--bare",str(self.remote))
        git(here, "clone",str(self.remote),"local")
        os.chdir(here / "local")
        git(".", "switch", "-c", "main")
        git(".", "config","user.name","Test")
        git(".", "config","user.email","test@example.org")
        Path(".gitignore").write_text("output/\n")
        for file in [daily.IPO,daily.MARKET]:
            StateStore(file).save()
        store = StateStore(filing_receipts.LEDGER)
        store.data["launch"] = dict(date=DAY.isoformat(), baseline=[filing(99).accession])
        store.save()
        self.commit("Start")
        self.env = dict(GITHUB_REPOSITORY=daily.REPOSITORY, GITHUB_REF="refs/heads/main",
                        GITHUB_RUN_ID="42",GITHUB_RUN_ATTEMPT="1",GITHUB_EVENT_NAME="schedule",
                        GITHUB_OUTPUT=str(here/"outputs"),SEC_USER_AGENT="Monitor test@example.org")
        self.clock = self.enterContext(patch.object(weekday, "now", return_value=NOW))
        self.client = self.enterContext(patch.object(live, "SecClient", return_value=sources(filing())))
        self.web = self.enterContext(patch.object(live,"DiscordWebhook"))
        self.hook = self.web.return_value
        self.hook.check.return_value = WebhookCheck(True)
        self.hook.send.side_effect = [DeliveryResult("sent",str(n)) for n in range(1001,1020)]
        self.enterContext(patch.dict(os.environ, {"GITHUB_STEP_SUMMARY":""}))
        self.enterContext(redirect_stdout(io.StringIO()))

    def commit(self, label):
        git(".", "add", ".")
        git(".", "commit","-m",label)
        git(".", "push","origin","main")

    def prepare(self):
        out = Path(self.env["GITHUB_OUTPUT"])
        out.unlink(missing_ok=True)
        live.prepare(self.env)
        if not out.exists():
            return False
        data = dict(l.split("=",1) for l in out.read_text().splitlines())
        self.env["EXPECTED_SHA256"] = data["sha256"]
        return True

    def send(self):
        live.deliver({**self.env, "DISCORD_WEBHOOK_URL":URL})

    def remote_ledger(self):
        return json.loads(git(self.remote,"show","main:"+str(filing_receipts.LEDGER)))

    def test_new_amendment_same_ticker_and_daily_already_finished(self):
        daily.RECEIPT.write_text(json.dumps(dict(as_of=DAY.isoformat(),status="quiet")))
        self.commit("Already finished daily")
        self.client.return_value = sources(filing(),filing(99))
        self.assertTrue(self.prepare())
        self.web.assert_not_called()
        self.send()
        self.clock.return_value += timedelta(minutes=5)
        self.assertFalse(self.prepare())
        self.client.return_value = sources(filing(),filing(2,"8-K/A"),filing(99))
        self.assertTrue(self.prepare())
        self.send()
        self.assertEqual(2,self.hook.send.call_count)
        self.assertEqual({filing().accession,filing(2).accession}, set(self.remote_ledger()["outbox"]))
        self.assertIn("ACME", str(self.hook.send.call_args))
        self.clock.return_value += timedelta(minutes=30)
        self.assertTrue(self.prepare())
        self.send()
        self.assertEqual(2,self.web.call_count)
        self.assertEqual(0,self.remote_ledger()["last_run"]["new_posts"])

    def test_interrupted_after_post_does_not_replay_and_next_accession_still_delivers(self):
        def crash(*args, **kwargs):
            self.assertEqual("sending",self.remote_ledger()["outbox"][filing().accession]["status"])
            raise KeyboardInterrupt
        self.hook.send.side_effect = crash
        self.assertTrue(self.prepare())
        with self.assertRaises(KeyboardInterrupt):
            self.send()
        self.client.return_value = sources(filing(),filing(2))
        self.hook.send.side_effect = [DeliveryResult("sent","2024")]
        self.assertTrue(self.prepare())
        with self.assertRaises(ValueError):
            self.send()
        self.assertEqual(2,self.hook.send.call_count)
        state = self.remote_ledger()
        self.assertEqual(1,state["last_run"]["held"])
        self.assertEqual("sent",state["outbox"][filing(2).accession]["status"])
        self.assertEqual("uncertain",state["outbox"][filing().accession]["status"])

    def test_same_issuer_has_no_five_filing_limit(self):
        self.client.return_value = sources(*[filing(i) for i in range(1,8)])
        self.assertTrue(self.prepare())
        self.send()
        self.assertEqual(7,self.hook.send.call_count)
        self.assertEqual(7,self.remote_ledger()["last_run"]["new_posts"])

    def test_daily_sent_first_while_in_flight(self):
        self.prepare()
        daily_box = StateStore(daily.IPO)
        daily_box.data["outbox"]["issuer:"+CIK] = dict(cik=CIK, filing_key=filing().key, payload={},
                                                       status="sent",message_id="45",sent_at=NOW.isoformat())
        daily_box.save()
        self.commit("Daily receipt landed")
        self.send()
        self.web.assert_not_called()
        self.assertEqual(0,self.remote_ledger()["last_run"]["new_posts"])

    def test_definite_failure_obeys_retry_after(self):
        self.hook.send.side_effect = [DeliveryResult("failed", retry_after=600), DeliveryResult("sent","334")]
        for _ in range(2):
            self.prepare()
            with self.assertRaises(ValueError):
                self.send()
            self.clock.return_value += timedelta(minutes=5)
        self.prepare()
        self.send()
        self.assertEqual(2, self.hook.send.call_count)
        self.assertEqual("complete",self.remote_ledger()["last_run"]["status"])

    def test_partial_search_reports_problem_and_keeps_successful_receipt(self):
        def get(*args,**kwargs):
            if kwargs.get("name") == "V Stock":
                raise SecError("Unexpected search schema")
            return [filing()] if kwargs.get("name") == "Transhare" else []
        self.client.return_value.listing_hits.side_effect = get
        self.prepare()
        with self.assertRaises(ValueError):
            self.send()
        self.assertIsNone(self.remote_ledger()["last_complete_scan_utc"])
        self.client.return_value = sources(filing())
        self.clock.return_value += timedelta(minutes=5)
        self.prepare()
        self.send()
        self.assertEqual(1,self.hook.send.call_count)
        self.assertEqual("complete",self.remote_ledger()["last_run"]["status"])

    def test_compromised_artifact_attempt_and_revision_fail_before_discord(self):
        self.prepare()
        raw = live.PACKET.read_bytes()
        live.PACKET.write_bytes(raw + b" ")
        with self.assertRaisesRegex(ValueError,"checksum"):
            self.send()
        live.PACKET.write_bytes(raw)
        self.env["GITHUB_RUN_ATTEMPT"]="2"
        with self.assertRaisesRegex(ValueError,"Mismatched"):
            self.send()
        self.env["GITHUB_RUN_ATTEMPT"]="1"
        self.clock.return_value += timedelta(minutes=40)
        with self.assertRaisesRegex(ValueError,"Stale"):
            self.send()
        self.clock.return_value = NOW
        Path("other.py").write_text("# changed")
        self.commit("Unrelated code")
        with self.assertRaisesRegex(ValueError,"Mismatched"):
            self.send()
        self.web.assert_not_called()

    def test_preview_and_weekend_are_read_only(self):
        self.env["GITHUB_EVENT_NAME"]="workflow_dispatch"
        self.assertFalse(self.prepare())
        self.send()
        self.env["GITHUB_EVENT_NAME"]="schedule"
        self.clock.return_value += timedelta(days=4)
        self.assertFalse(self.prepare())
        self.send()
        self.assertEqual(1,self.client.call_count)
        self.web.assert_not_called()
        self.assertEqual("",git(".","status","--porcelain"))

    def test_launch_request_is_a_single_new_owner_marker(self):
        self.env.update(GITHUB_EVENT_NAME="push",BEFORE_SHA=weekday.head(),GITHUB_ACTOR=daily.OWNER,PUSH_FORCED="false")
        live.REQUEST.write_text(json.dumps({"requested_at":NOW.isoformat()}))
        self.commit("Request a review")
        self.env["GITHUB_SHA"]=weekday.head()
        self.assertTrue(self.prepare())
        self.send()
        self.assertEqual(1,self.hook.send.call_count)
        self.env["GITHUB_ACTOR"]="other"
        self.assertFalse(self.prepare())

    def test_ledger_corruption_and_failed_checkpoint_block_outbound(self):
        self.prepare()
        with patch.object(live.GitCheckpoint, "__call__", side_effect=OSError("down")):
            with self.assertRaises(StateError):
                self.send()
        self.hook.send.assert_not_called()
        filing_receipts.LEDGER.write_text("{}")
        with self.assertRaises(StateError):
            self.prepare()
        filing_receipts.LEDGER.unlink()
        with self.assertRaisesRegex(ValueError, "Missing"):
            self.prepare()
