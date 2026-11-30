"""Atomic, validated state and lossless migration of the original seen ledger.

The checkpoint callback is intentionally synchronous: callers must durably
checkpoint a ``sending`` outbox entry before asking Discord to send anything.
An invalid or unreadable ledger is never replaced with an empty one.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Callable


class StateError(RuntimeError):
    """State cannot safely be loaded or durably checkpointed."""


OUTBOX_STATUSES = frozenset({"pending", "sending", "sent", "failed", "uncertain", "cancelled"})
_WEBHOOK = re.compile(r"https?://(?:[a-z]+\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/", re.I)
_SECRET_KEYS = frozenset({"discordwebhookurl", "webhookurl", "discordtoken", "discordbottoken",
                          "bottoken", "authorization", "password", "secret", "accesstoken"})


def _fresh_state() -> dict[str, Any]:
    return {
        "schema_version": 2,
        "last_complete_scan_utc": None,
        "filings": {},
        "issuers": {},
        "legacy": {"tickers": [], "ciks": [], "filings": []},
        "outbox": {},
        "failures": {},
        "last_run": {},
    }


def _unique_object(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise StateError("State contains duplicate JSON keys; restore or repair it before continuing.")
        result[key] = value
    return result


def _read_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle, object_pairs_hook=_unique_object,
                             parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite JSON")))
    except StateError:
        raise
    except (OSError, ValueError, UnicodeError):
        raise StateError("Existing state cannot be read as valid JSON; it has not been reset.") from None


def _cik(value: str) -> str:
    value = str(value or "").strip()
    return value.zfill(10) if value.isdigit() and len(value) <= 10 else value


def _check_no_credentials(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if re.sub(r"[^a-z0-9]", "", str(key).lower()) in _SECRET_KEYS:
                raise StateError("Credentials must not be written to the state ledger.")
            _check_no_credentials(item)
    elif isinstance(value, list):
        for item in value:
            _check_no_credentials(item)
    elif isinstance(value, str) and _WEBHOOK.search(value):
        raise StateError("A Discord webhook URL must not be written to the state ledger.")


def _validate(data: Any) -> None:
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 2:
        raise StateError("Unsupported state schema; refusing to reset the existing ledger.")
    required = {"last_complete_scan_utc", "filings", "issuers", "legacy", "outbox", "failures", "last_run"}
    if not required.issubset(data):
        raise StateError("State is missing required fields; refusing to infer an empty ledger.")
    if data["last_complete_scan_utc"] is not None and not isinstance(data["last_complete_scan_utc"], str):
        raise StateError("State scan cursor must be a timestamp string or null.")
    for field in ("filings", "issuers", "legacy", "outbox", "failures", "last_run"):
        if not isinstance(data[field], dict):
            raise StateError(f"State field {field} must be an object.")
    for field in ("tickers", "ciks", "filings"):
        values = data["legacy"].get(field)
        if not isinstance(values, list) or any(not isinstance(v, str) or not v for v in values):
            raise StateError(f"Legacy {field} must be a list of nonempty strings.")
    for field in ("filings", "issuers", "outbox", "failures"):
        if any(not isinstance(key, str) or not key or not isinstance(value, dict)
               for key, value in data[field].items()):
            raise StateError(f"State field {field} contains an invalid record.")
    for event in data["outbox"].values():
        if event.get("status") not in OUTBOX_STATUSES:
            raise StateError("Outbox contains an unknown delivery state; review is required.")
        for field in ("cik", "filing_key"):
            if not isinstance(event.get(field), str) or not event[field]:
                raise StateError("Outbox record is missing its issuer or filing identity.")
        if not isinstance(event.get("payload"), dict):
            raise StateError("Outbox record is missing its prepared Discord payload.")
        if "message_id" in event and not isinstance(event["message_id"], str):
            raise StateError("Outbox message receipt must be a string.")
    _check_no_credentials(data)


class StateStore:
    def __init__(self, path: str | Path, legacy_path: str | Path | None = None,
                 checkpoint: Callable[[], None] | None = None):
        self.path = Path(path)
        self.checkpoint = checkpoint
        self.data = _fresh_state()
        if self.path.exists():
            existing = _read_json(self.path)
            # This is the exact checkpoint shape written by the original main.py.
            # Preserve it, but do not trust its success cursor: the old monitor
            # swallowed fetch/delivery failures before marking the run successful.
            old_fields = {"last_successful_run_utc", "last_days_back"}
            if (isinstance(existing, dict) and "schema_version" not in existing
                    and "last_successful_run_utc" in existing
                    and set(existing).issubset(old_fields)
                    and isinstance(existing["last_successful_run_utc"], str)
                    and ("last_days_back" not in existing or type(existing["last_days_back"]) is int)):
                self.data["legacy"]["previous_monitor_state"] = existing
            else:
                _validate(existing)
                self.data = existing
        if legacy_path is not None:
            legacy_file = Path(legacy_path)
            if legacy_file.exists() and legacy_file != self.path:
                self._merge_legacy(_read_json(legacy_file))
        _validate(self.data)

    def _merge_legacy(self, old: Any) -> None:
        # Both shapes were supported by the original load_seen implementation.
        if isinstance(old, dict):
            entries = list(old)
        elif isinstance(old, list):
            entries = old
        else:
            raise StateError("Legacy seen ledger must be a list or object; it has not been reset.")
        if any(not isinstance(entry, str) or not entry.strip() for entry in entries):
            raise StateError("Legacy seen ledger contains invalid entries; repair it before continuing.")
        legacy = self.data["legacy"]
        raw = legacy.setdefault("raw_entries", [])
        if not isinstance(raw, list) or any(not isinstance(v, str) for v in raw):
            raise StateError("Legacy raw ledger is malformed; refusing to reset it.")
        for entry in entries:
            if entry not in raw:
                raw.append(entry)
            text = entry.strip()
            prefix, _, suffix = text.partition(":")
            if prefix.upper() == "TICKER" and suffix:
                group, item = "tickers", suffix.upper()
            elif prefix.upper() == "CIK" and suffix:
                group, item = "ciks", _cik(suffix)
            else:
                # Preserve older accession-only and CIK:accession:form keys,
                # including unfamiliar keys; do not truncate to a recent window.
                group, item = "filings", text
            if item not in legacy[group]:
                legacy[group].append(item)
        for field in ("tickers", "ciks", "filings", "raw_entries"):
            legacy[field].sort()

    def already_announced(self, cik: str, ticker: str = "") -> bool:
        wanted_cik, wanted_ticker = _cik(cik), str(ticker or "").strip().upper()
        legacy = self.data["legacy"]
        if wanted_cik and any(_cik(value.removeprefix("CIK:")) == wanted_cik for value in legacy["ciks"]):
            return True
        if wanted_ticker and any(value.removeprefix("TICKER:").upper() == wanted_ticker for value in legacy["tickers"]):
            return True
        for key, issuer in self.data["issuers"].items():
            if wanted_cik and _cik(key) == wanted_cik and (issuer.get("first_alert_at") or issuer.get("message_id")):
                return True
        return bool(wanted_cik and any(
            event.get("status") == "sent" and _cik(event.get("cik", "")) == wanted_cik
            for event in self.data["outbox"].values()
        ))

    def save(self) -> None:
        _validate(self.data)
        try:
            serialized = json.dumps(self.data, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
        except (TypeError, ValueError):
            raise StateError("State is not serializable; the previous ledger is unchanged.") from None
        temporary: str | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent,
                                             prefix=f".{self.path.name}.", suffix=".tmp", delete=False) as handle:
                temporary = handle.name
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
            temporary = None
            if hasattr(os, "O_DIRECTORY"):
                descriptor = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
        except OSError:
            raise StateError("The state ledger could not be durably saved; delivery must stop.") from None
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
        if self.checkpoint is not None:
            try:
                self.checkpoint()
            except Exception:
                raise StateError("State was saved locally, but its durable checkpoint failed; delivery must stop.") from None
