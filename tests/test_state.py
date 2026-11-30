import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ipo_monitor.state import StateError, StateStore


def pending_event(status="pending"):
    return {"cik": "0001234567", "filing_key": "0001234567:0001234567-26-000001",
            "payload": {"content": "A prepared alert"}, "status": status}


class StateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "state.json"
        self.legacy = Path(self.temp.name) / "seen_filings.json"

    def test_new_store_is_empty_without_writing_until_checkpoint(self):
        store = StateStore(self.path)
        self.assertFalse(self.path.exists())
        self.assertEqual(store.data["schema_version"], 2)
        self.assertIsNone(store.data["last_complete_scan_utc"])
        store.save()
        self.assertEqual(StateStore(self.path).data, store.data)

    def test_migration_preserves_every_legacy_identity_and_original_file(self):
        entries = ["TICKER:AFA", "CIK:1234567", "0001234567-26-000001",
                   "0001234567:0001234567-26-000002:F-1/A", "unknown-old-key"]
        self.legacy.write_text(json.dumps(entries))
        before = self.legacy.read_bytes()
        store = StateStore(self.path, self.legacy)
        self.assertEqual(store.data["legacy"]["tickers"], ["AFA"])
        self.assertEqual(store.data["legacy"]["ciks"], ["0001234567"])
        self.assertEqual(set(store.data["legacy"]["filings"]), set(entries[2:]))
        self.assertEqual(set(store.data["legacy"]["raw_entries"]), set(entries))
        self.assertTrue(store.already_announced("1234567"))
        self.assertTrue(store.already_announced("9999999", "afa"))
        store.save()
        self.assertEqual(StateStore(self.path, self.legacy).data, store.data)
        self.assertEqual(self.legacy.read_bytes(), before)

    def test_legacy_dict_keys_supported_without_truncating_old_records(self):
        entries = {f"old-filing-{i}": True for i in range(5005)}
        entries["TICKER:SSEAU"] = True
        self.legacy.write_text(json.dumps(entries))
        store = StateStore(self.path, self.legacy)
        self.assertEqual(len(store.data["legacy"]["filings"]), 5005)
        self.assertTrue(store.already_announced("123", "SSEAU"))

    def test_old_success_cursor_is_preserved_but_not_trusted(self):
        old = {"last_successful_run_utc": "2026-11-20T12:00:00+00:00", "last_days_back": 7}
        self.path.write_text(json.dumps(old))
        store = StateStore(self.path)
        self.assertIsNone(store.data["last_complete_scan_utc"])
        self.assertEqual(store.data["legacy"]["previous_monitor_state"], old)
        store.save()
        self.assertEqual(StateStore(self.path).data, store.data)

    def test_ambiguous_or_corrupt_existing_state_never_becomes_fresh(self):
        for contents in ("", "{", "[]", "{}", '{"schema_version": 3}',
                         '{"schema_version": 2, "schema_version": 2}'):
            with self.subTest(contents=contents):
                self.path.write_text(contents)
                with self.assertRaises(StateError):
                    StateStore(self.path)
                self.assertEqual(self.path.read_text(), contents)

    def test_bad_legacy_ledger_prevents_run_without_reset(self):
        for old in (["TICKER:AFA", 7], "old-ticker", [""]):
            with self.subTest(old=old):
                self.legacy.write_text(json.dumps(old))
                with self.assertRaises(StateError):
                    StateStore(self.path, self.legacy)
                self.assertFalse(self.path.exists())

    def test_only_confirmed_issuer_state_counts_as_announced(self):
        store = StateStore(self.path)
        store.data["issuers"]["0001234567"] = {"ticker": "EXMU", "last_snapshot_key": "x"}
        store.data["outbox"]["event"] = pending_event("uncertain")
        self.assertFalse(store.already_announced("1234567", "EXMU"))
        store.data["outbox"]["event"].update(status="sent", message_id="1234567890")
        self.assertTrue(store.already_announced("1234567", "EXMU"))
        self.assertFalse(store.already_announced("9999999", "OTHER"))

    def test_checkpoint_observes_fsynced_sending_record_before_return(self):
        observed = []
        def checkpoint():
            observed.append(json.loads(self.path.read_text())["outbox"]["event"]["status"])
        store = StateStore(self.path, checkpoint=checkpoint)
        store.data["outbox"]["event"] = pending_event("sending")
        store.save()
        self.assertEqual(observed, ["sending"])
        self.assertEqual(list(Path(self.temp.name).glob("*.tmp")), [])

    def test_failed_durable_checkpoint_keeps_sending_record_and_raises(self):
        def failed_checkpoint():
            raise RuntimeError("sensitive remote details must not leak")
        store = StateStore(self.path, checkpoint=failed_checkpoint)
        store.data["outbox"]["event"] = pending_event("sending")
        with self.assertRaises(StateError) as caught:
            store.save()
        self.assertNotIn("sensitive remote", str(caught.exception))
        persisted = json.loads(self.path.read_text())
        self.assertEqual(persisted["outbox"]["event"]["status"], "sending")

    def test_failed_atomic_replace_leaves_old_ledger_intact(self):
        store = StateStore(self.path)
        store.save()
        before = self.path.read_bytes()
        store.data["outbox"]["event"] = pending_event()
        with patch("ipo_monitor.state.os.replace", side_effect=OSError("full disk")):
            with self.assertRaises(StateError):
                store.save()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(Path(self.temp.name).iterdir()), [self.path])

    def test_schema_and_credentials_are_checked_before_replacing_file(self):
        store = StateStore(self.path)
        store.save()
        before = self.path.read_bytes()
        for value in ({"webhook_url": "hidden"},
                      {"error": "https://discord.com/api/webhooks/123456/secret"}):
            with self.subTest(value=value):
                store.data["last_run"] = value
                with self.assertRaises(StateError):
                    store.save()
                self.assertEqual(self.path.read_bytes(), before)
        store.data["last_run"] = {}
        store.data["outbox"]["event"] = pending_event("mystery")
        with self.assertRaises(StateError):
            store.save()
        self.assertEqual(self.path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
