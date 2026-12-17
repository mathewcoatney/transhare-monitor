"""Surface independent provider failures without any credentials or response bodies."""
from datetime import datetime, timezone, timedelta
import os
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ipo_monitor.market import (DIRECTORY, HALTS, LISTINGS, MarketClient, parse_directory,
                                parse_halts, sec_pairs, sessions)
from ipo_monitor.radar import EDGAR, ET
from ipo_monitor.sec import SecClient


def main():
    sec = SecClient(os.getenv("SEC_USER_AGENT") or EDGAR)
    market = MarketClient()
    today = datetime.now(ET).date()
    days = sessions(today - timedelta(days=10), today - timedelta(days=1))
    checks = {
        "SEC full-text search": lambda: sec.search(today-timedelta(days=7), today),
        "SEC listing identities": lambda: sec_pairs(sec.json(LISTINGS)),
        "SEC submissions": lambda: sec.history("0002013320").filings,
        "SEC prospectus": lambda: sec.text("https://www.sec.gov/Archives/edgar/data/2013320/000164117225025815/form424b4.htm"),
        "Nasdaq listing directory": lambda: parse_directory(market.fetch(DIRECTORY), today),
        "Nasdaq daily history": lambda: market.history("ELOG", days[0], days[-1]),
        "Nasdaq halt notices": lambda: parse_halts(market.fetch(HALTS), datetime.now(timezone.utc))[1],
    }
    failed = False
    for name, check in checks.items():
        try:
            print(name, "OK", len(check()))
        except (ValueError, RuntimeError, OSError) as exc:
            print(name, "unavailable", str(exc)[:160])
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
