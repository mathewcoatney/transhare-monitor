import json
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from ipo_monitor.delivery import DiscordWebhook, _NoRedirect, _inspect


URL = "https://discord.com/api/webhooks/123456789012345678/" + "x" * 68
MESSAGE_ID = "987654321098765432"


class Transport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, payload):
        self.calls.append((url, payload))
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def receipt():
    return (200, {}, json.dumps({"id": MESSAGE_ID}).encode())


class DeliveryTests(unittest.TestCase):
    def test_preflight_uses_separate_read_only_inspector_and_strips_all_query(self):
        transport = Transport([])
        inspected = []
        def inspect(url):
            inspected.append(url)
            return 200, {}, b'{"id":"123456789012345678","channel_id":"234567890123456789"}'
        result = DiscordWebhook(URL + "?wait=false&thread_id=12345", request=transport, inspect=inspect).check()
        self.assertTrue(result.ready)
        self.assertEqual(result.error, "")
        self.assertEqual(inspected, [URL])
        self.assertEqual(transport.calls, [])
        self.assertNotIn("123456789012345678", str(result))
        self.assertNotIn("234567890123456789", str(result))

    def test_default_metadata_transport_constructs_get_with_no_body(self):
        observed = []
        class Response:
            status = 200
            headers = {}
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self, maximum):
                return b'{}'
        class Opener:
            def open(self, request, timeout):
                observed.append((request.get_method(), request.data, request.full_url, timeout))
                return Response()
        with patch("ipo_monitor.delivery.build_opener", return_value=Opener()) as factory:
            self.assertEqual(_inspect(URL), (200, {}, b'{}'))
        self.assertEqual(observed, [("GET", None, URL, 25)])
        self.assertIsInstance(factory.call_args.args[0], _NoRedirect)

    def test_preflight_rejects_mismatched_ids_and_missing_channel(self):
        for data in ({"id": "987654321", "channel_id": "234567890"},
                     {"id": "123456789012345678"},
                     {"id": "123456789012345678", "channel_id": "not-numeric"},
                     {"id": 123456789012345678, "channel_id": "234567890"},
                     {"id": "123456789012345678", "channel_id": 234567890}, []):
            with self.subTest(data=data):
                result = DiscordWebhook(URL, inspect=lambda url: (200, {}, json.dumps(data).encode())).check()
                self.assertFalse(result.ready)
                self.assertNotIn("987654321", result.error)
                self.assertNotIn("234567890", result.error)

    def test_preflight_errors_never_expose_secret_response_or_channel(self):
        for status, body in ((401, URL.encode()), (404, b'{"channel_id":"234567890"}'),
                             (429, URL.encode()), (500, URL.encode()), (200, URL.encode())):
            with self.subTest(status=status):
                result = DiscordWebhook(URL, inspect=lambda url: (status, {}, body)).check()
                self.assertFalse(result.ready)
                self.assertNotIn(URL, result.error)
                self.assertNotIn("234567890", result.error)
        def broken_inspector(url):
            raise TimeoutError(url)
        result = DiscordWebhook(URL, inspect=broken_inspector).check()
        self.assertFalse(result.ready)
        self.assertNotIn(URL, result.error)

    def test_confirmed_send_forces_wait_and_neutralizes_mentions_without_mutation(self):
        transport = Transport([receipt()])
        payload = {"content": "@everyone Test", "allowed_mentions": {"parse": ["everyone"], "users": ["1"]}}
        result = DiscordWebhook(URL + "?thread_id=1234&wait=false", request=transport).send(payload)
        self.assertEqual(result.status, "sent")
        self.assertEqual(result.message_id, MESSAGE_ID)
        url, sent = transport.calls[0]
        self.assertEqual(parse_qs(urlsplit(url).query), {"thread_id": ["1234"], "wait": ["true"]})
        self.assertEqual(sent["allowed_mentions"], {"parse": []})
        self.assertEqual(payload["allowed_mentions"]["parse"], ["everyone"])

    def test_unconfirmed_or_malformed_success_never_claims_sent(self):
        for response in ((204, {}, b""), (200, {}, b"not-json"), (200, {}, b"{}"),
                         (200, {}, b'{"id": 123}'), (200, {}, b'{"id": "bad-id"}'),
                         (200, {}, b"[]"), (201, {}, b'{"id":"123"}')):
            with self.subTest(response=response):
                transport = Transport([response])
                result = DiscordWebhook(URL, request=transport).send({"content": "Test"})
                self.assertEqual(result.status, "uncertain")
                self.assertEqual(result.message_id, "")
                self.assertEqual(len(transport.calls), 1)

    def test_timeout_and_server_errors_are_not_retried_or_exposed(self):
        for response in (TimeoutError(URL), OSError(URL), RuntimeError(URL),
                         (500, {}, b"secret-error"), (502, {}, b""), (503, {}, b"")):
            with self.subTest(response=type(response).__name__):
                transport = Transport([response, receipt()])
                sleeps = []
                result = DiscordWebhook(URL, request=transport, sleep=sleeps.append).send({"content": "Test"})
                self.assertEqual(result.status, "uncertain")
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(sleeps, [])
                self.assertNotIn(URL, result.error)
                self.assertNotIn("secret-error", result.error)

    def test_rate_limit_seconds_honored_then_confirmed(self):
        transport = Transport([(429, {}, b'{"retry_after": 0.75}'), receipt()])
        sleeps = []
        result = DiscordWebhook(URL, request=transport, sleep=sleeps.append).send({"content": "Test"})
        self.assertEqual(sleeps, [0.75])
        self.assertEqual(result.status, "sent")
        self.assertEqual(len(transport.calls), 2)

    def test_stricter_header_cooldown_is_honored(self):
        transport = Transport([(429, {"Retry-After": "5"}, b'{"retry_after": 2}'), receipt()])
        sleeps = []
        result = DiscordWebhook(URL, request=transport, sleep=sleeps.append).send({"content": "Test"})
        self.assertEqual(sleeps, [5])
        self.assertEqual(result.status, "sent")

    def test_long_cooldown_defers_without_waiting_or_retrying_early(self):
        transport = Transport([(429, {}, b'{"retry_after": 120.5}')])
        sleeps = []
        result = DiscordWebhook(URL, request=transport, sleep=sleeps.append).send({"content": "Test"})
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.retry_after, 120.5)
        self.assertEqual(sleeps, [])
        self.assertEqual(len(transport.calls), 1)

    def test_rate_limit_retry_bound(self):
        transport = Transport([(429, {"retry-after": "1"}, b"{}")] * 3)
        sleeps = []
        result = DiscordWebhook(URL, request=transport, sleep=sleeps.append).send({"content": "Test"})
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.retry_after, 1)
        self.assertEqual(sleeps, [1, 1])
        self.assertEqual(len(transport.calls), 3)

    def test_invalid_cooldown_is_not_guessed(self):
        for body in (b"{}", b'{"retry_after": -1}', b'{"retry_after": "inf"}', b"invalid"):
            with self.subTest(body=body):
                transport = Transport([(429, {}, body)])
                sleeps = []
                result = DiscordWebhook(URL, request=transport, sleep=sleeps.append).send({"content": "Test"})
                self.assertEqual(result.status, "failed")
                self.assertEqual(sleeps, [])

    def test_definite_rejections_fail_without_retry(self):
        for status in (400, 401, 403, 404, 302):
            with self.subTest(status=status):
                transport = Transport([(status, {}, URL.encode())])
                result = DiscordWebhook(URL, request=transport).send({"content": "Test"})
                self.assertEqual(result.status, "failed")
                self.assertNotIn(URL, result.error)
                self.assertEqual(len(transport.calls), 1)

    def test_invalid_endpoint_never_reaches_transport(self):
        invalid = [URL.replace("https:", "http:"), URL.replace("discord.com", "evil.example"),
                   URL.replace("discord.com", "discord.com.evil.example"),
                   URL.replace("discord.com", "user@discord.com"), URL + "#fragment",
                   "https://discord.com/api/channels/123/messages", URL.replace("webhooks/", "webhooks/%2e%2e/"),
                   URL.replace("discord.com", "discord.com:8443")]
        for url in invalid:
            with self.subTest(url=url[:50]):
                transport = Transport([])
                with self.assertRaises(ValueError) as caught:
                    DiscordWebhook(url, request=transport)
                self.assertNotIn("x" * 68, str(caught.exception))
                self.assertEqual(transport.calls, [])

    def test_versioned_endpoint_is_supported(self):
        transport = Transport([receipt()])
        result = DiscordWebhook(URL.replace("/api/", "/api/v10/"), request=transport).send({"content": "Test"})
        self.assertEqual(result.status, "sent")

    def test_invalid_payload_is_rejected_before_http(self):
        transport = Transport([])
        webhook = DiscordWebhook(URL, request=transport)
        for payload in ([], {"x": object()}, {"value": float("nan")}):
            result = webhook.send(payload)
            self.assertEqual(result.status, "failed")
        self.assertEqual(transport.calls, [])

    def test_transport_never_follows_a_redirect(self):
        self.assertIsNone(_NoRedirect().redirect_request(None, None, 302, "redirect", {}, "https://evil.example"))


if __name__ == "__main__":
    unittest.main()
