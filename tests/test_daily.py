"""Exercise the real daily pipeline against a temporary Git remote, never Discord."""
from contextlib import redirect_stdout
from datetime import timedelta
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ipo_monitor import daily, snapshot
from ipo_monitor.delivery import DiscordWebhook, DeliveryResult, WebhookCheck
from ipo_monitor.radar import run as run_volume
from test_delivery import URL
from test_market import NOW, RECORD, FILING, mock_sources
from test_persistence import git
import test_snapshot


class DailyPipeline(unittest.TestCase):
    def setUp(self):
        fixture = test_snapshot.Handoff()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        root = Path(self.temp.name)
        self.remote = root / "remote.git"
        git(root, "init", "--bare", str(self.remote))
        git(root, "clone", str(self.remote), "repo")
        os.chdir(root / "repo")
        git(".", "switch", "-c", "main")
        git(".", "config", "user.name", "Test publisher")
        git(".", "config", "user.email", "test@example.com")
        Path("research").mkdir()
        Path("research/finals.json").write_text(json.dumps({FILING.key: RECORD}))
        git(".", "add", "research")
        git(".", "commit", "-m", "Initial history")
        before = git(".", "rev-parse", "HEAD")
        snapshot.SCRATCH.mkdir()
        self.packet = fixture.packet
        self.write_packet()
        self.env = dict(GITHUB_REPOSITORY=daily.REPOSITORY, GITHUB_REF="refs/heads/main",
                        GITHUB_EVENT_NAME="push", GITHUB_RUN_ID="42", GITHUB_ACTOR=daily.OWNER,
                        PUSH_FORCED="false", BEFORE_SHA=before, GITHUB_SHA=git(".", "rev-parse", "HEAD"))
        _, self.market = mock_sources()
        self.sent = []
        self.answers = [DeliveryResult("sent", "9001"), DeliveryResult("sent", "9002")]

        def fake_send(payload):
            self.sent.append(payload)
            return self.answers.pop(0)

        def fake_volume(*args, **kwargs):
            return run_volume(*args, **kwargs, now=lambda: NOW)

        for ctx in (patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": ""}),
                    patch("ipo_monitor.snapshot.now", return_value=NOW),
                    patch("ipo_monitor.engine.utc_now", return_value=NOW.isoformat()),
                    patch("ipo_monitor.snapshot.MarketClient", return_value=self.market),
                    patch("ipo_monitor.snapshot.run", side_effect=fake_volume),
                    redirect_stdout(io.StringIO())):
            self.enterContext(ctx)
        self.hook = self.enterContext(patch("ipo_monitor.snapshot.DiscordWebhook")).return_value
        self.hook.check.return_value = WebhookCheck(True)
        self.hook.send.side_effect = fake_send

    def write_packet(self):
        path = snapshot.SNAPSHOT
        path.write_text(json.dumps(self.packet))
        daily.READY.write_text(json.dumps(snapshot.marker(path.read_bytes())))
        git(".", "add", str(daily.READY))
        git(".", "commit", "-m", "Daily publication")
        git(".", "push", "-u", "origin", "main")

    def execute(self, **overrides):
        daily.daily({**self.env, **overrides}, NOW)

    def test_weekends_skip_even_stale_or_missing_packets_and_checked_dispatch(self):
        snapshot.SNAPSHOT.unlink()
        for delta in (2, 3):
            for event in ("schedule", "push", "workflow_dispatch"):
                daily.daily({**self.env, "GITHUB_EVENT_NAME": event, "DELIVER_INPUT": "true"},
                            NOW + timedelta(days=delta))
        self.hook.check.assert_not_called()
        self.assertFalse(self.sent)
        self.assertFalse(daily.RECEIPT.exists())
        self.assertFalse(daily.IPO.exists())

    def test_publication_schedule_and_dispatch_form_one_batch(self):
        self.execute()
        receipt_data = json.loads(git(self.remote, "show", "main:research/delivery.json"))
        self.assertEqual("confirmed", receipt_data["status"])
        self.assertEqual((1, 1), (receipt_data["ipo_receipts"], receipt_data["volume_receipts"]))
        self.assertNotIn("9001", str(receipt_data))
        self.assertIn("9001", git(self.remote, "show", "main:monitor_state.json"))
        self.assertIn("9002", git(self.remote, "show", "main:market_state.json"))
        self.execute(GITHUB_EVENT_NAME="schedule")
        self.execute(GITHUB_EVENT_NAME="workflow_dispatch", DELIVER_INPUT="true")
        self.assertEqual(2, len(self.sent))
        self.hook.check.assert_called_once()

    def test_next_day_checks_the_prior_receipts_before_resetting_anything(self):
        self.execute()
        tomorrow = (NOW + timedelta(days=1)).date().isoformat()
        self.assertFalse(daily.already_finished(tomorrow, (0, 0)))
        daily.IPO.unlink()
        with self.assertRaisesRegex(ValueError, "disagree"):
            daily.already_finished(tomorrow, (0, 0))

    def test_preview_cannot_refresh_the_age_of_the_previous_collection(self):
        self.packet["collected_at"] = (NOW - timedelta(hours=1)).isoformat()
        snapshot.SNAPSHOT.write_text(json.dumps(self.packet))
        self.execute(GITHUB_EVENT_NAME="workflow_dispatch")
        packet = snapshot.make_packet(snapshot.SCRATCH, snapshot.SCRATCH, {FILING.key: RECORD})
        self.assertEqual(self.packet["collected_at"], packet["collected_at"])

    def test_single_digest_label(self):
        self.assertEqual("1 volume digest", daily.quantity(1, "volume digest"))
        self.assertEqual("0 IPO cards", daily.quantity(0, "IPO card"))

    def test_preview_and_foreign_push_cannot_post(self):
        for env in (dict(GITHUB_EVENT_NAME="workflow_dispatch", DELIVER_INPUT="false"),
                    dict(GITHUB_EVENT_NAME="workflow_dispatch"), dict(GITHUB_ACTOR="other"),
                    dict(PUSH_FORCED="true"),dict(GITHUB_EVENT_NAME="pull_request"),
                    dict(BEFORE_SHA="0"*40),dict(GITHUB_SHA="bad")):
            self.execute(**env)
        self.assertFalse(daily.RECEIPT.exists())
        self.assertFalse(daily.IPO.exists())
        self.assertFalse(self.sent)

    def test_code_or_mixed_commit_is_preview_only(self):
        Path("code.py").write_text("# never execute data\n")
        git(".", "add", "code.py")
        git(".", "commit", "--amend", "--no-edit")
        self.execute(GITHUB_SHA=git(".", "rev-parse", "HEAD"))
        self.assertFalse(self.sent)

    def test_non_main_and_non_owner_repo_blocked(self):
        for env in (dict(GITHUB_REF="refs/heads/data/ipo-research"), dict(GITHUB_REPOSITORY="fork/example")):
            with self.assertRaises(ValueError):
                self.execute(**env)
        self.hook.check.assert_not_called()

    def test_changed_data_cannot_use_previous_publication(self):
        snapshot.SNAPSHOT.write_bytes(snapshot.SNAPSHOT.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.execute()
        self.hook.check.assert_not_called()

    def test_stale_scheduled_packet_checked_before_discord(self):
        self.packet["collected_at"] = (NOW - timedelta(hours=7)).isoformat()
        snapshot.SNAPSHOT.write_text(json.dumps(self.packet))
        with self.assertRaisesRegex(ValueError, "stale"):
            self.execute(GITHUB_EVENT_NAME="schedule")
        self.hook.check.assert_not_called()

    def test_inconsistent_listing_evidence_stops_delivery(self):
        self.packet["matched"][0][1] = "FAKE"
        with self.assertRaisesRegex(ValueError, "identity"):
            snapshot.validate(self.packet, {FILING.key: RECORD}, NOW)

    def test_healthy_empty_day_has_its_own_receipt(self):
        self.packet.update(assessments=[], discovered=0, assessed=0, metrics={}, quiet_reviews={})
        snapshot.SNAPSHOT.write_text(json.dumps(self.packet))
        self.execute(GITHUB_EVENT_NAME="schedule")
        self.assertFalse(self.sent)
        self.assertEqual("quiet", json.loads(daily.RECEIPT.read_text())["status"])

    def test_uncertain_delivery_blocks_automatic_replay(self):
        self.answers[0] = DeliveryResult("uncertain", error="Timeout")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.execute()
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            self.execute(GITHUB_EVENT_NAME="schedule")
        self.assertEqual(1, len(self.sent))
        self.assertFalse(daily.RECEIPT.exists())

    def test_failed_digest_retries_only_missing_message(self):
        self.answers.insert(1, DeliveryResult("failed", error="rate limited"))
        with self.assertRaisesRegex(ValueError, "Incomplete volume"):
            self.execute()
        self.assertFalse(daily.RECEIPT.exists())
        self.execute(GITHUB_EVENT_NAME="schedule")
        self.assertEqual(3, len(self.sent))
        self.assertEqual(self.sent[1], self.sent[2])
        self.assertNotEqual(self.sent[0], self.sent[1])
        self.assertEqual((1, 1), daily.confirmed(self.packet["as_of"]))

    def test_missing_webhook_cannot_create_success(self):
        self.hook.check.return_value = WebhookCheck(False, "Unavailable")
        with self.assertRaisesRegex(ValueError, "Unavailable"):
            self.execute()
        self.assertFalse(self.sent)
        self.assertFalse(daily.RECEIPT.exists())


class Preflight(unittest.TestCase):
    def test_transient_metadata_failure_retried_without_a_post(self):
        data = iter([(503, {}, b""), (429, {"Retry-After": "3"}, b""),
                     (200, {}, b'{"id":"123456789012345678","channel_id":"1024"}')])
        sleeps = []
        hook = DiscordWebhook(URL, inspect=lambda url: next(data), sleep=sleeps.append,
                              request=lambda *args: self.fail("Unexpected POST"))
        self.assertTrue(hook.check().ready)
        self.assertEqual([1, 3], sleeps)

    def test_receipt_for_wrong_channel_or_webhook_is_uncertain(self):
        for detail in (dict(channel_id="999"), dict(webhook_id="999")):
            msg = json.dumps(dict(id="701", **detail)).encode()
            hook = DiscordWebhook(URL, inspect=lambda url: (200, {}, b'{"id":"123456789012345678","channel_id":"1024"}'),
                                  request=lambda *args: (200, {}, msg))
            self.assertTrue(hook.check().ready)
            self.assertEqual("uncertain", hook.send({"content":"Daily alert"}).status)
