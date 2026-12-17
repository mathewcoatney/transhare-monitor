import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from ipo_monitor.market import DataError, HALTS, read_public


def error(code, wait=None):
    return HTTPError(HALTS, code, "try later", {"Retry-After": wait} if wait else {}, None)


class PublicAccessTests(unittest.TestCase):
    def setUp(self):
        opener = patch("ipo_monitor.market.build_opener")
        self.request = opener.start().return_value.open
        delay = patch("ipo_monitor.market.time.sleep")
        self.wait = delay.start()
        self.addCleanup(opener.stop)
        self.addCleanup(delay.stop)
        self.response = MagicMock()
        self.response.__enter__.return_value.status = 200
        self.response.__enter__.return_value.read.return_value = b"verified"

    def test_transient_network_and_gateway_errors(self):
        self.request.side_effect = [TimeoutError(), error(502), self.response]
        self.assertEqual(b"verified", read_public(HALTS))
        self.assertEqual([2, 4], [x.args[0] for x in self.wait.call_args_list])
        self.assertEqual({"GET"}, {x.args[0].get_method() for x in self.request.call_args_list})

    def test_respect_server_cooldown(self):
        self.request.side_effect = [error(429, "32"), self.response]
        self.assertEqual(b"verified",read_public(HALTS))
        self.wait.assert_called_once_with(32)

    def test_never_retry_denied_access_or_long_cooldown(self):
        for exc in [error(403),error(301),error(429,"86400"),error(503,"bad")]:
            self.request.side_effect = exc
            with self.assertRaises(DataError):
                read_public(HALTS)
        self.assertEqual(4,self.request.call_count)
        self.wait.assert_not_called()

    def test_bounded_retry_count(self):
        self.request.side_effect = TimeoutError()
        with self.assertRaises(DataError):
            read_public(HALTS)
        self.assertEqual(3,self.request.call_count)
