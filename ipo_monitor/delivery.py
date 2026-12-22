"""Confirmed Discord webhook delivery without replaying ambiguous POSTs."""
from __future__ import annotations

import json
import math
import re
import time
from dataclasses import dataclass, replace
from typing import Callable
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


@dataclass(frozen=True)
class DeliveryResult:
    status: str  # sent / failed / uncertain
    message_id: str = ""
    error: str = ""
    retry_after: float | None = None
    edited: bool = False


@dataclass(frozen=True)
class WebhookCheck:
    ready: bool
    error: str = ""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never carry a webhook token or a message body to a redirected host.
        return None


def _request(url: str, payload: dict, method="POST") -> tuple[int, dict, bytes]:
    encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    request = Request(url, data=encoded, headers={"Content-Type": "application/json", "User-Agent": "TranshareMonitor/2"}, method=method)
    opener = build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=25) as response:
            body = response.read(1024 * 1024 + 1)
            if len(body) > 1024 * 1024:
                raise OSError("Discord response exceeds the receipt limit.")
            return response.status, dict(response.headers), body
    except HTTPError as exc:
        return exc.code, dict(exc.headers or {}), exc.read(65536)


def _inspect(url: str) -> tuple[int, dict, bytes]:
    """Read webhook metadata; this endpoint does not send a message."""
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "TranshareMonitor/2"}, method="GET")
    opener = build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=25) as response:
            body = response.read(1024 * 1024 + 1)
            if len(body) > 1024 * 1024:
                raise OSError("Discord metadata exceeds the response limit.")
            return response.status, dict(response.headers), body
    except HTTPError as exc:
        return exc.code, dict(exc.headers or {}), exc.read(65536)


def _safe_url(url: str) -> str:
    try:
        parsed = urlsplit(url.strip())
        path_valid = re.fullmatch(r"/api/(?:v\d+/)?webhooks/\d{5,25}/[A-Za-z0-9_-]{20,200}", parsed.path)
        if (parsed.scheme != "https" or parsed.hostname != "discord.com" or not path_valid
                or parsed.username is not None or parsed.password is not None
                or parsed.port not in (None, 443) or parsed.fragment):
            raise ValueError
        params = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True) if key != "wait"]
        params.append(("wait", "true"))
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(params), ""))
    except (AttributeError, TypeError, ValueError):
        raise ValueError("DISCORD_WEBHOOK_URL must be an HTTPS Discord webhook URL; no credentials were logged.") from None


def _cooldown(headers: dict, body: bytes) -> float | None:
    candidates = []
    try:
        decoded = json.loads(body)
        if isinstance(decoded, dict) and "retry_after" in decoded:
            candidates.append(decoded["retry_after"])
    except (ValueError, UnicodeError):
        pass
    for key, value in headers.items():
        if str(key).lower() == "retry-after":
            candidates.append(value)
    valid = []
    for candidate in candidates:
        try:
            seconds = float(candidate)
            if math.isfinite(seconds) and seconds >= 0:
                valid.append(seconds)
        except (TypeError, ValueError):
            continue
    return max(valid) if valid else None


class DiscordWebhook:
    def __init__(self, url: str, request: Callable | None = None, sleep: Callable = time.sleep,
                 inspect: Callable | None = None):
        self._url = _safe_url(url)
        self._request = request or _request
        self._sleep = sleep
        self._inspect = inspect or _inspect
        parsed = urlsplit(self._url)
        self._inspection_url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
        self._destination = dict(parse_qsl(parsed.query)).get('thread_id')
        self._webhook_id = parsed.path.split("/")[-2]

    def check(self) -> WebhookCheck:
        """Verify the configured secret by GET, without posting or exposing IDs."""
        try:
            for attempt in range(3):
                try:
                    status, headers, body = self._inspect(self._inspection_url)
                except OSError:
                    status, headers, body = 0, {}, b""
                if status == 200:
                    break
                if status in {401, 403, 404}:
                    return WebhookCheck(False, f"Discord webhook unavailable (HTTP {status}). Check the repository secret and channel.")
                if status not in (0, 408, 429, 500, 502, 503, 504) or attempt == 2:
                    return WebhookCheck(False, "Discord metadata check failed. No messages attempted.")
                delay = _cooldown(headers, body)
                if (status == 429 and delay is None) or (delay or 0) > 30:
                    return WebhookCheck(False, "Discord requested a cooldown. Check again later.")
                self._sleep(max(2 ** attempt, delay or 0))
            if not isinstance(headers, dict) or not isinstance(body, (bytes, str)):
                return WebhookCheck(False, "Discord returned invalid webhook metadata; access remains unverified.")
            metadata = json.loads(body)
            if not isinstance(metadata, dict):
                return WebhookCheck(False, "Discord returned invalid webhook metadata; access remains unverified.")
            webhook_id, channel_id = metadata.get("id"), metadata.get("channel_id")
            if (not isinstance(webhook_id, str) or webhook_id != self._webhook_id
                    or not isinstance(channel_id, str) or not re.fullmatch(r"\d{1,25}", channel_id)):
                return WebhookCheck(False, "Discord webhook metadata did not verify the configured destination.")
            if not self._destination:
                self._destination = channel_id
            return WebhookCheck(True)
        except Exception:
            # Exception details and metadata can contain webhook tokens or IDs.
            return WebhookCheck(False, "Discord webhook access could not be verified; no test message was sent.")

    def send(self, payload: dict, *, before_post=None) -> DeliveryResult:
        return self._deliver(self._url, payload, self._request, before_post)

    def edit(self, message_id, payload, *, before_post=None):
        """Upgrade the original alert by ID. Never fall back to a second POST."""
        if not re.fullmatch(r"[0-9]{1,25}", message_id):
            return DeliveryResult("failed", error="Invalid edit target.")
        parts = urlsplit(self._url)
        query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if k == "thread_id"])
        target = urlunsplit((parts.scheme, parts.netloc, parts.path + "/messages/" + message_id, query, ""))
        result = self._deliver(target, {"embeds": payload["embeds"]},
                               lambda url, data: self._request(url, data, method="PATCH"), before_post)
        if result.status == "sent" and result.message_id == message_id:
            return replace(result, edited=True)
        # Replacing the same embeds at the same ID is safe to repeat.
        return DeliveryResult("failed", error="Existing Discord message update unconfirmed.",
                              retry_after=result.retry_after)

    def _deliver(self, url, payload, request, before_post):
        if not isinstance(payload, dict):
            return DeliveryResult("failed", error="Discord payload must be an object.")
        try:
            # Isolate the caller's prepared payload and block all implicit pings.
            safe_payload = json.loads(json.dumps(payload, ensure_ascii=False, allow_nan=False))
            safe_payload["allowed_mentions"] = {"parse": []}
        except (TypeError, ValueError, UnicodeError):
            return DeliveryResult("failed", error="Discord payload is not valid JSON.")
        for attempt in range(3):
            if before_post is not None and not before_post():
                return DeliveryResult("cancelled", error="Delivery window closed before POST.")
            try:
                status, headers, body = request(url, safe_payload)
                if not isinstance(status, int) or not isinstance(headers, dict) or not isinstance(body, (bytes, str)):
                    return DeliveryResult("uncertain", error="Discord returned an unrecognized response; check the channel before retrying.")
            except Exception:
                # Even a connection error can follow a server-accepted POST.
                # Never print exception text: urllib errors can contain tokens.
                return DeliveryResult("uncertain", error="Discord delivery could not be confirmed; check the channel before retrying.")
            if status == 200:
                try:
                    receipt = json.loads(body)
                    message_id = receipt.get("id") if isinstance(receipt, dict) else None
                except (ValueError, UnicodeError):
                    message_id = None
                if isinstance(message_id, str) and re.fullmatch(r"\d{1,25}", message_id):
                    if (receipt.get("webhook_id", self._webhook_id) != self._webhook_id
                            or (self._destination is not None and
                                receipt.get("channel_id", self._destination) != self._destination)):
                        return DeliveryResult("uncertain", error="The Discord receipt did not match the configured destination.")
                    return DeliveryResult("sent", message_id=message_id)
                return DeliveryResult("uncertain", error="Discord returned no valid message receipt; check the channel before retrying.")
            if status == 429:
                seconds = _cooldown(headers, body)
                if seconds is None:
                    return DeliveryResult("failed", error="Discord rate limited delivery without a valid retry interval.")
                if seconds > 60 or attempt == 2:
                    return DeliveryResult("failed", error="Discord rate limited delivery; leave this event pending for a later run.", retry_after=seconds)
                self._sleep(seconds)
                continue
            if 400 <= status < 500:
                return DeliveryResult("failed", error=f"Discord rejected delivery (HTTP {status}); check webhook access or payload.")
            if 300 <= status < 400:
                return DeliveryResult("failed", error=f"Discord returned HTTP {status}; webhook redirects are disabled.")
            # Server errors and unconfirmed 2xx are deliberately not retried.
            return DeliveryResult("uncertain", error=f"Discord delivery has no confirmed receipt (HTTP {status}); check the channel before retrying.")
        return DeliveryResult("failed", error="Discord delivery retry limit reached.")
