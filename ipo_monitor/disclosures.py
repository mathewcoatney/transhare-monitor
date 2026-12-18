"""Point-in-time Form 4 evidence for a single issuer and trading session.

Return at most one qualifying Table I row. This does not measure how much
of the session's volume, if any, came from an identified buyer.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from http.client import HTTPException
from zoneinfo import ZoneInfo

from .models import Filing
from .ownership import parse_purchases
from .sec import ACCESSION

_ET = ZoneInfo("America/New_York")
_EVIDENCE = {"accession", "accepted_at", "filed", "transaction_date", "shares",
             "price", "row", "url", "ticker"}
_XML = re.compile(r"(?:xslF345X[0-9]{2}/)?([a-zA-Z0-9_-][a-zA-Z0-9_.-]*\.(?i:xml))")
_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                    r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-5][0-9])")


def _cik(value):
    value = str(value)
    if not re.fullmatch(r"[0-9]{1,10}", value) or not int(value):
        raise ValueError("Invalid issuer identity.")
    return value.zfill(10)


def _day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Invalid disclosure date.")
    return value


def _eastern_day(stamp):
    try:
        return stamp.astimezone(_ET).date().isoformat()
    except OverflowError as exc:
        raise ValueError("Disclosure timestamp is out of range.") from exc


def _context(cik, session, cutoff, ticker):
    if (not isinstance(cutoff, datetime) or cutoff.utcoffset() is None
            or not isinstance(ticker, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9./-]{0,9}", ticker)):
        raise ValueError("Invalid disclosure cutoff or ticker.")
    today = _eastern_day(cutoff)
    if _day(session) > today:
        raise ValueError("Future disclosure session.")
    return _cik(cik), today


def _source(cik, accession, filed, accepted_at):
    # The accession prefix can belong to the submitting party. Resolve the
    # archive under the verified issuer CIK, never a supplied document URL.
    if (not isinstance(accession, str) or not accession.isascii()
            or not ACCESSION.fullmatch(accession)
            or not isinstance(accepted_at, str) or not _STAMP.fullmatch(accepted_at)):
        raise ValueError("Invalid disclosure accession or acceptance time.")
    accepted = datetime.fromisoformat(accepted_at)
    if _eastern_day(accepted) != _day(filed):
        raise ValueError("Disclosure acceptance and filing dates disagree.")
    return accepted, Filing(cik, accession, "4", filed)


def validate_result(result, cik, session, cutoff, ticker):
    """Recheck a snapshot's closed schema and issuer-bound SEC citation."""
    cik, today = _context(cik, session, cutoff, ticker)
    if not isinstance(result, dict) or set(result) != {"status", "evidence"}:
        raise ValueError("Invalid disclosure result.")
    status, item = result["status"], result["evidence"]
    if status in ("none", "unavailable", "amendment") and item is None:
        return result
    if status != "matched" or not isinstance(item, dict) or set(item) != _EVIDENCE:
        raise ValueError("Invalid disclosure evidence.")
    accepted, source = _source(cik, item["accession"], item["filed"], item["accepted_at"])
    if (item["ticker"] != ticker or item["url"] != source.index_url
            or item["transaction_date"] != session or accepted > cutoff
            or not session <= item["filed"] <= today
            or type(item["row"]) is not int or not 1 <= item["row"] <= 50_000
            or any(type(item[k]) not in (float, int) or not 0 < item[k] < 10**32
                   for k in ("shares", "price"))):
        raise ValueError("Disclosure evidence failed validation.")
    return result


def _purchases(sec, history, source, document, ticker):
    match = _XML.fullmatch(document)
    if not match:
        raise ValueError("Unverified Form 4 primary XML path.")
    url = f"{source.directory_url}/{match[1]}"
    # The SEC client caches an IssuerHistory for one run. Adjacent event
    # dates can share a filing. Retain only parsed rows or a failed attempt.
    cache = vars(history).setdefault("_purchase_rows", {})
    key = (url, ticker)
    if key not in cache:
        cache[key] = None
        cache[key] = parse_purchases(sec.public_bytes(url), source.cik, ticker)
    if cache[key] is None:
        raise ValueError("Form 4 was unavailable in this scan.")
    return cache[key]


def search(sec, cik, ticker, session, cutoff):
    """Find the earliest verifiable example known by cutoff, without lookahead."""
    try:
        cik, today = _context(cik, session, cutoff, ticker)
        history = sec.history(cik)
        if (history.complete is not True or _cik(history.cik) != cik
                or not isinstance(history.filings, list) or not isinstance(history.tickers, list)
                or (history.tickers and ticker.upper() not in {t.upper() for t in history.tickers})):
            raise ValueError("Unverified issuer history.")
        forms = []
        amendment = None
        for filing in history.filings:
            if filing.form not in ("4", "4/A") or not session <= _day(filing.filed) <= today:
                continue
            if _cik(filing.cik) != cik:
                raise ValueError("Cross-issuer filing.")
            accepted, source = _source(cik, filing.accession, filing.filed, filing.accepted_at)
            if accepted > cutoff:
                continue
            if filing.form == "4/A":
                # Submissions does not reliably link a correction to the
                # original row. Withhold all earlier and simultaneous examples.
                if amendment is None or accepted > amendment:
                    amendment = accepted
            else:
                forms.append((accepted, source, filing))
        for accepted, source, filing in sorted(forms, key=lambda f: (f[0], f[1].accession)):
            if amendment is not None and accepted <= amendment:
                continue
            for row in _purchases(sec, history, source, filing.primary_document, ticker):
                if row["transaction_date"] != session:
                    continue
                evidence = {k: row[k] for k in ("transaction_date", "shares", "price", "row")}
                evidence.update(accession=source.accession, accepted_at=filing.accepted_at,
                                filed=source.filed, url=source.index_url, ticker=ticker)
                return validate_result({"status": "matched", "evidence": evidence},
                                       cik, session, cutoff, ticker)
        return {"status": "amendment" if amendment else "none", "evidence": None}
    except (ValueError, TypeError, KeyError, AttributeError, RuntimeError, OSError,
            OverflowError, HTTPException):
        # Isolate optional disclosure failures. Never propagate document
        # contents, owner information or an upstream error into a snapshot.
        return {"status": "unavailable", "evidence": None}
