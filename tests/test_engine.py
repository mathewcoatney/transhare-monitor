import copy
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from ipo_monitor.delivery import DeliveryResult, WebhookCheck
from ipo_monitor.engine import Monitor
from ipo_monitor.models import Assessment, Filing, IssuerHistory
from ipo_monitor.sec import SecError
from ipo_monitor.state import StateError, StateStore


TODAY = date(2026, 11, 30)
FILING = Filing("0001234567", "0001234567-26-000001", "F-1/A", "2026-11-30", "ipo.htm", "333-123456", company="Example")


class FakeSec:
    requests = 0
    def __init__(self, filings=None, fail_search=False, fail_history=False):
        self.filings = filings if filings is not None else [FILING]
        self.fail_search, self.fail_history = fail_search, fail_history
    def search(self, start, end):
        if self.fail_search:
            raise SecError("Search unavailable")
        return self.filings
    def history(self, cik):
        if self.fail_history:
            raise SecError("History unavailable")
        return IssuerHistory(cik, "Example", [f for f in self.filings if f.cik == cik])
    def resolve(self, filing, history):
        return filing
    def document(self, filing):
        return "verified by separate analysis regression tests"


class FakeWebhook:
    def __init__(self, result=None, store=None):
        self.calls = []
        self.result = result or DeliveryResult("sent", "123456789")
        self.store = store
    def send(self, payload):
        if self.store:
            disk = json.loads(self.store.path.read_text())
            assert any(e["status"] == "sending" for e in disk["outbox"].values()), "Intent must be durable before POST"
        self.calls.append(payload)
        return self.result


def assess(filing, document, history, **kwargs):
    return Assessment(filing, "Example", disposition="eligible", ticker="EXAM", exchange="NASDAQ", transfer_agent="Transhare Corporation")


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "state.json"
        self.store = StateStore(self.path)
        self.analysis = patch("ipo_monitor.engine.analyze_filing", side_effect=assess)
        self.analysis.start()
        self.addCleanup(self.analysis.stop)

    def monitor(self, webhook=None, sec=None, **kwargs):
        return Monitor(sec or FakeSec(), self.store, webhook=webhook, as_of=TODAY, **kwargs)

    def test_preview_has_no_delivery_or_state_mutations(self):
        before = copy.deepcopy(self.store.data)
        webhook = FakeWebhook()
        result = self.monitor(webhook).run(out_dir=Path(self.directory.name) / "preview")
        self.assertTrue(result["healthy"])
        self.assertEqual(1, result["queued"])
        self.assertEqual(before, self.store.data)
        self.assertFalse(self.path.exists())
        self.assertEqual([], webhook.calls)

    def test_success_receipt_prevents_repeat_ticker_and_issuer(self):
        webhook = FakeWebhook(store=self.store)
        first = self.monitor(webhook).run(deliver=True)
        second = self.monitor(webhook).run(deliver=True)
        self.assertEqual(1, first["sent"])
        self.assertEqual(0, second["sent"])
        self.assertEqual(1, len(webhook.calls))
        self.assertEqual("123456789", self.store.data["issuers"][FILING.cik]["message_id"])

    def test_legacy_ticker_and_exact_filing_are_preserved(self):
        for group, value in (("tickers", "EXAM"), ("filings", FILING.key + ":F-1/A")):
            self.store = StateStore(self.path)
            self.store.data["legacy"][group].append(value)
            webhook = FakeWebhook()
            result = self.monitor(webhook).run(deliver=True)
            self.assertEqual(0, result["sent"])
            self.assertEqual([], webhook.calls)

    def test_rejected_delivery_is_not_marked_announced_and_can_retry(self):
        rejected = FakeWebhook(DeliveryResult("failed", error="HTTP 400"))
        first = self.monitor(rejected).run(deliver=True)
        self.assertFalse(first["healthy"])
        self.assertFalse(self.store.data["issuers"][FILING.cik].get("first_alert_at"))
        good = FakeWebhook()
        second = self.monitor(good).run(deliver=True)
        self.assertEqual(1, second["sent"])

    def test_ambiguous_delivery_is_held_and_not_replayed(self):
        uncertain = FakeWebhook(DeliveryResult("uncertain", error="No receipt"))
        self.monitor(uncertain).run(deliver=True)
        good = FakeWebhook()
        again = self.monitor(good).run(deliver=True)
        self.assertFalse(again["healthy"])
        self.assertEqual(1, again["uncertain"])
        self.assertEqual([], good.calls)

    def test_crash_after_sending_intent_requires_reconciliation(self):
        self.monitor().run()
        self.store.data["outbox"]["issuer:" + FILING.cik] = {
            "cik": FILING.cik, "filing_key": FILING.key, "status": "sending", "payload": {}}
        webhook = FakeWebhook()
        result = self.monitor(webhook).run(deliver=True)
        self.assertEqual(1, result["uncertain"])
        self.assertEqual([], webhook.calls)

    def test_checkpoint_failure_stops_before_any_post(self):
        def fail():
            raise RuntimeError("Remote push failed")
        self.store.checkpoint = fail
        webhook = FakeWebhook()
        with self.assertRaises(StateError):
            self.monitor(webhook).run(deliver=True)
        self.assertEqual([], webhook.calls)

    def test_failure_at_intent_checkpoint_also_prevents_post(self):
        calls = []
        def checkpoint():
            calls.append(True)
            if len(calls) == 2:
                raise RuntimeError("Push failed")
        self.store.checkpoint = checkpoint
        webhook = FakeWebhook()
        with self.assertRaises(StateError):
            self.monitor(webhook).run(deliver=True)
        self.assertEqual([], webhook.calls)
        self.assertEqual("sending", next(iter(json.loads(self.path.read_text())["outbox"].values()))["status"])

    def test_failed_search_preserves_success_watermark(self):
        self.store.data["last_complete_scan_utc"] = "2026-10-01T12:00:00+00:00"
        result = self.monitor(FakeWebhook(), FakeSec(fail_search=True)).run(deliver=True)
        self.assertFalse(result["healthy"])
        self.assertEqual("2026-10-01T12:00:00+00:00", self.store.data["last_complete_scan_utc"])
        self.assertEqual("2026-09-24", result["search_start"])

    def test_failed_history_remains_retryable_and_does_not_advance_coverage(self):
        webhook = FakeWebhook()
        result = self.monitor(webhook, FakeSec(fail_history=True)).run(deliver=True)
        self.assertFalse(result["healthy"])
        self.assertIn(FILING.key, self.store.data["failures"])
        self.assertIsNone(self.store.data["last_complete_scan_utc"])
        self.assertEqual([], webhook.calls)

    def test_stale_backfill_is_research_only(self):
        stale = Filing(FILING.cik, FILING.accession, FILING.form, "2026-10-31", "ipo.htm")
        webhook = FakeWebhook()
        result = self.monitor(webhook, FakeSec([stale])).run(deliver=True)
        self.assertEqual(1, result["assessed"])
        self.assertEqual(0, result["sent"])
        self.assertEqual([], webhook.calls)

    def test_daily_cap_leaves_extra_issuers_pending(self):
        second = Filing("0007654321", "0007654321-26-000001", "F-1", "2026-11-30", "ipo.htm")
        def symbols(filing, *_args, **_kwargs):
            result = assess(filing, None, None)
            result.ticker = "EXAM" if filing.cik == FILING.cik else "DEMO"
            return result
        with patch("ipo_monitor.engine.analyze_filing", side_effect=symbols):
            result = self.monitor(FakeWebhook(), FakeSec([FILING, second]), max_alerts=1).run(deliver=True)
        self.assertEqual(1, result["sent"])
        self.assertEqual(1, result["queued"])

    def test_verified_issuer_can_deliver_while_another_remains_unresolved(self):
        bad = Filing("0007654321", "0007654321-26-000001", "F-1", "2026-11-30", "ipo.htm")
        sec = FakeSec([FILING, bad])
        original = sec.history
        def history(cik):
            if cik == bad.cik:
                raise SecError("One issuer is unavailable")
            return original(cik)
        sec.history = history
        webhook = FakeWebhook()
        result = self.monitor(webhook, sec).run(deliver=True)
        self.assertEqual(1, result["sent"])
        self.assertFalse(result["healthy"])
        self.assertIsNone(self.store.data["last_complete_scan_utc"])
        self.assertIn(bad.key, self.store.data["failures"])

    def test_long_discord_cooldown_survives_immediate_rerun(self):
        limited = FakeWebhook(DeliveryResult("failed", error="Rate limited", retry_after=86400))
        self.monitor(limited).run(deliver=True)
        good = FakeWebhook()
        result = self.monitor(good).run(deliver=True)
        self.assertEqual([], good.calls)
        self.assertEqual(1, result["queued"])

    def test_uncertain_ticker_is_reserved_across_issuer_changes(self):
        self.store.data["outbox"]["issuer:0009999999"] = {
            "cik": "0009999999", "filing_key": "old", "ticker": "EXAM", "status": "uncertain", "payload": {}}
        webhook = FakeWebhook()
        result = self.monitor(webhook).run(deliver=True)
        self.assertEqual(0, result["sent"])
        self.assertEqual([], webhook.calls)

    def test_read_only_webhook_check_is_reported_without_posting(self):
        webhook = FakeWebhook()
        result = self.monitor(webhook, webhook_check=WebhookCheck(True)).run()
        self.assertTrue(result["webhook_ready"])
        self.assertTrue(result["healthy"])
        self.assertEqual([], webhook.calls)

    def test_failed_webhook_check_is_visible_and_blocks_delivery(self):
        webhook = FakeWebhook()
        monitor = self.monitor(webhook, webhook_check=WebhookCheck(False, "Webhook unavailable"))
        result = monitor.run()
        self.assertTrue(result["scan_complete"])
        self.assertFalse(result["healthy"])
        self.assertIn("Webhook unavailable", result["errors"])
        with self.assertRaises(ValueError):
            monitor.run(deliver=True)
        self.assertEqual([], webhook.calls)


if __name__ == "__main__":
    unittest.main()
