"""Read-only reference data. No accounts, order routing, or intraday signals."""
from __future__ import annotations

import csv
import json
import math
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from decimal import Decimal
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.client import IncompleteRead
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

DIRECTORY = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqtraded.txt"
HALTS = "https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts"
HALT_PAGE = "https://www.nasdaqtrader.com/Trader.aspx?id=TradeHalts"
LISTINGS = "https://www.sec.gov/files/company_tickers_exchange.json"
CODES = {
    "LUDP": "volatility pause", "LUDS": "straddle pause", "M": "volatility pause",
    "T5": "single stock pause", "T7": "quotes only", "H4": "listing noncompliance",
    "H9": "filings not current", "H10": "SEC suspension", "H11": "regulatory concern",
    "T12": "information requested", "T1": "news pending", "T2": "news dissemination",
    "M1": "corporate action", "M2": "quotation unavailable", "IPO1": "IPO not trading",
    "D": "security deletion", "O1": "operations halt",
}
STATUS = {"D": "deficient", "E": "delinquent", "Q": "bankrupt", "G": "deficient + bankrupt",
          "H": "deficient + delinquent", "J": "delinquent + bankrupt", "K": "all three flags"}
EXCHANGES = {"Q": "NASDAQ", "N": "NYSE", "A": "AMEX"}
# NYSE full closures. Early closes are sessions. Check the reference tape as well.
_CLOSED = {
    2024: "0101 0115 0219 0329 0527 0619 0704 0902 1128 1225",
    2025: "0101 0109 0120 0217 0418 0526 0619 0704 0901 1127 1225",
    2026: "0101 0119 0216 0403 0525 0619 0703 0907 1126 1225",
    2027: "0101 0118 0215 0326 0531 0618 0705 0906 1125 1224",
    2028: "0117 0221 0414 0529 0619 0704 0904 1123 1225",
}


class DataError(ValueError):
    pass


def sessions(start: date, end: date) -> list[date]:
    days = []
    while start <= end:
        if start.year not in _CLOSED:
            raise DataError("Update the US market holiday calendar before screening.")
        if start.weekday() < 5 and start.strftime("%m%d") not in _CLOSED[start.year].split():
            days.append(start)
        start += timedelta(days=1)
    return days


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def read_public(url: str) -> bytes:
    # Only public market requests. Never forward SEC contact info or Discord credentials.
    req = Request(url, headers={"User-Agent": "IPOResearchMonitor/3.0",
                                "Accept": "application/json,text/plain,application/xml,*/*"})
    opener = build_opener(NoRedirect())
    for attempt in range(3):
        delay = 2 ** (attempt + 1)
        try:
            with opener.open(req, timeout=15) as response:
                data = response.read(4_000_001)
                if response.status != 200 or not 0 < len(data) <= 4_000_000:
                    raise DataError("Invalid market response size or status.")
                return data
        except HTTPError as exc:
            wait = (exc.headers or {}).get("Retry-After")
            exc.close()
            if (attempt == 2 or exc.code not in {408, 429, 500, 502, 503, 504}
                    or (wait is not None and (not re.fullmatch(r"[0-9]{1,2}", wait) or int(wait)>60))):
                raise DataError(f"Market data HTTP {exc.code}") from None
            delay = max(delay, int(wait or 0), 10 if exc.code == 429 else 0)
        except (OSError, IncompleteRead) as exc:
            if attempt == 2:
                raise DataError("Market data unavailable") from exc
        time.sleep(delay)
    raise DataError("Market source retries exhausted.")


def sec_pairs(data: dict) -> set[tuple[str, str, str]]:
    if (data.get("fields") != ["cik", "name", "ticker", "exchange"]
            or not isinstance(data.get("data"), list) or not data["data"]):
        raise DataError("SEC ticker mapping is missing or malformed.")
    result = set()
    for row in data["data"]:
        if not isinstance(row, list) or len(row) != 4 or not str(row[0]).isdigit():
            raise DataError("Unexpected SEC directory entry.")
        exchange = {"NASDAQ": "NASDAQ", "NYSE": "NYSE", "NYSEAMERICAN": "AMEX",
                    "NYSE AMERICAN": "AMEX", "AMEX": "AMEX"}.get(str(row[3]).upper())
        if exchange:
            result.add((str(row[0]).zfill(10), str(row[2]).upper(), exchange))
    return result


def parse_directory(raw: bytes, today: date) -> dict:
    lines = raw.decode("utf-8-sig").strip().splitlines()
    if len(lines) < 3 or not lines[-1].startswith("File Creation Time: "):
        raise DataError("Nasdaq directory incomplete.")
    stamped = datetime.strptime(lines[-1].split("|")[0][20:].strip(), "%m%d%Y%H:%M").date()
    if not 0 <= (today - stamped).days <= 4:
        raise DataError("Stale or future Nasdaq directory.")
    reader = csv.DictReader(lines[:-1], delimiter="|", quoting=csv.QUOTE_NONE)
    required = {"Nasdaq Traded", "Symbol", "Security Name", "Listing Exchange", "ETF",
                "Test Issue", "Financial Status"}
    if not required.issubset(reader.fieldnames or []):
        raise DataError("Nasdaq directory layout changed.")
    result = {}
    for row in reader:
        if None in row or None in row.values():
            raise DataError("Invalid Nasdaq directory row.")
        exchange = EXCHANGES.get(row["Listing Exchange"])
        if not exchange or (row["Nasdaq Traded"], row["Test Issue"], row["ETF"]) != ("Y", "N", "N"):
            continue
        symbol = row["Symbol"].strip()
        if symbol in result:
            raise DataError("Ambiguous Nasdaq directory symbol.")
        result[symbol] = (exchange, row["Financial Status"].strip(), row["Security Name"].strip())
    if not result:
        raise DataError("No US exchange listings found.")
    return result


def parse_halts(raw: bytes, now: datetime) -> tuple[str, dict[str, list[dict]]]:
    try:
        if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
            raise DataError("Unexpected XML declaration.")
        channel = ET.fromstring(raw).find("channel")
        stamped = parsedate_to_datetime(channel.findtext("pubDate"))
        items = channel.findall("item")
        if not -90 <= (now - stamped).total_seconds() <= 600:
            raise DataError("Nasdaq halt snapshot is stale.")
        if int(channel.findtext("{*}numItems")) != len(items):
            raise DataError("Incomplete Nasdaq halt coverage.")
        result = {}
        for item in items:
            def value(key):
                return (item.findtext("{*}" + key) or "").strip()
            symbol, code = value("IssueSymbol"), value("ReasonCode") or "UNKNOWN"
            if not symbol or not re.fullmatch(r"[A-Z0-9]{1,10}", code):
                raise DataError("Unrecognized halt record.")
            day = datetime.strptime(value("HaltDate"), "%m/%d/%Y").date().isoformat()
            result.setdefault(symbol, []).append(dict(
                date=day, time_et=value("HaltTime"), code=code, reason=CODES.get(code, "verify code"),
                scheduled_trade_et=(value("ResumptionDate") + " " + value("ResumptionTradeTime")).strip()))
        return stamped.astimezone(timezone.utc).isoformat(), result
    except (ET.ParseError, TypeError, AttributeError, OverflowError) as exc:
        raise DataError("Invalid Nasdaq halt response.") from exc


@dataclass(frozen=True)
class Bar:
    day: date
    open: float
    high: float
    low: float
    close: float
    volume: int


def parse_bars(raw: bytes, symbol: str, start: date, end: date) -> dict[date, Bar]:
    try:
        payload = json.loads(raw)
        data = payload.get("data")
        if payload["status"]["rCode"] != 200 or not data or data["symbol"].upper() != symbol:
            raise DataError("Missing history or wrong symbol.")
        rows = data["tradesTable"]["rows"]
        if not rows or len(rows) != int(data["totalRecords"]):
            raise DataError("Empty or truncated market history.")
        bars = {}
        for row in rows:
            day = datetime.strptime(row["date"], "%m/%d/%Y").date()
            if day in bars or not start <= day <= end:
                raise DataError("Duplicate or out of range session.")
            if row["volume"] in {"N/A", None, ""}:
                # Explicit no-print placeholders never count as observations.
                bars[day] = Bar(day, 0, 0, 0, 0, 0)
                continue
            prices = [float(str(row[k]).removeprefix("$").replace(",", ""))
                      for k in ("open", "high", "low", "close")]
            volume = int(str(row["volume"]).replace(",", ""))
            b = Bar(day, *prices, volume)
            if (not all(math.isfinite(p) and p >= 0 for p in prices) or volume < 0
                    or (volume and (min(prices) <= 0 or not b.low <= b.open <= b.high
                                    or not b.low <= b.close <= b.high))):
                raise DataError("Invalid daily bar.")
            bars[day] = b
        return bars
    except (TypeError, AttributeError, KeyError, OverflowError) as exc:
        raise DataError("Invalid market data schema.") from exc


class MarketClient:
    def __init__(self, fetch=read_public, pause=time.sleep):
        self.fetch, self.pause = fetch, pause

    def history(self, symbol: str, start: date, end: date) -> dict[date, Bar]:
        if not re.fullmatch(r"[A-Z][A-Z0-9]{0,5}", symbol):
            raise DataError("Unsupported security identifier.")
        params = urlencode(dict(assetclass="stocks", fromdate=start, todate=end, limit=1000))
        self.pause(0.85)
        raw = self.fetch(f"https://api.nasdaq.com/api/quote/{symbol}/historical?{params}")
        return parse_bars(raw, symbol, start, end)


def measure(bars: dict[date, Bar], days: list[date], filed: str) -> dict:
    """An event requires 22 consecutive valid sessions at/after the final.
    Both daily volume ratios use 20 prior sessions, excluding the day scored.
    """
    window = days[-22:]
    if len(window) != 22 or window[0].isoformat() < filed:
        return {"status": "NEW • under 22 sessions"}
    if any(d not in bars or bars[d].volume <= 0 for d in window):
        return {"status": "HOLD • missing session or zero volume"}
    data = [bars[d] for d in window]
    today, prior = data[-1], data[-2]
    denominator = sum(b.volume for b in data[1:-1])
    previous = sum(b.volume for b in data[:-2])
    rvol = 20 * today.volume / denominator
    crossed = 20 * today.volume >= 3 * denominator and 20 * prior.volume < 3 * previous
    clv = (today.close - today.low) / (today.high - today.low) if today.high > today.low else None
    # Use the unrounded prices for the cohort boundary, including exact ties.
    high, low, close = (Decimal(str(p)) for p in (today.high, today.low, today.close))
    top = today.close > prior.close and high > low and 4 * close >= 3 * high + low
    change = 100 * (today.close / prior.close - 1)
    status = "NEW 3×" if crossed else "CONTINUATION" if rvol >= 3 else "BELOW 3×"
    return dict(status=status, rvol=round(rvol, 4), previous_rvol=round(20 * prior.volume / previous, 4),
                up_top=top, open_close_pct=round(100 * (today.close / today.open - 1), 6),
                change_pct=round(change, 2), close_location=round(clv, 4) if clv is not None else None,
                direction="UP" if change > 0 else "DOWN" if change < 0 else "FLAT",
                close_times_volume=round(today.close * today.volume, 2))
