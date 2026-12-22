"""One Discord post per SEC accession across the fast and daily publications."""
from datetime import date, datetime
from pathlib import Path
import re

from . import daily
from .sec import ACCESSION
from .state import StateStore

LEDGER = Path("research/intraday.json")
BLOCKED = {"sent", "sending", "uncertain"}
ARCHIVE = re.compile(r"https://www\.sec\.gov/Archives/edgar/data/\d+/(\d{10})(\d{2})(\d{6})/")


def load(checkpoint=None):
    if not LEDGER.is_file() or LEDGER.is_symlink():
        raise ValueError("Missing intraday filing history. Restore the ledger.")
    store = StateStore(LEDGER, checkpoint=checkpoint)
    state = store.data
    initial = state["launch"]
    date.fromisoformat(initial["date"])
    seen = set()
    if not isinstance(initial["baseline"], list) or not all(ACCESSION.fullmatch(a) for a in initial["baseline"]):
        raise ValueError("Invalid launch inventory.")
    for acc, row in state["outbox"].items():
        if not ACCESSION.fullmatch(acc) or row["filing_key"] != row["cik"] + ":" + acc:
            raise ValueError("Invalid intraday filing identity.")
        if row["status"] == "sent":
            mid = row.get("message_id", "")
            if (not re.fullmatch(r"[0-9]{1,25}", mid) or mid in seen
                    or datetime.fromisoformat(row["sent_at"]).tzinfo is None):
                raise ValueError("Missing or inconsistent intraday receipt.")
            seen.add(mid)
    return store


def references(payload):
    """Use only the generated SEC target and the listing card's evidence links.

    Never derive a message to edit from a company name or from quoted text.
    """
    refs = []
    for embed in payload.get("embeds", []):
        links = [embed.get("url", "")]
        links.extend(f["value"] for f in embed.get("fields", []) if f["name"] == "Verify")
        for link in links:
            for match in ARCHIVE.finditer(link):
                refs.append("-".join(match.groups()))
    return list(dict.fromkeys(refs))


def daily_covered():
    """Include prior receipts and durable, possibly delivered attempts."""
    covered = set()
    for path in (daily.IPO, daily.MARKET):
        if not path.is_file() or path.is_symlink():
            raise ValueError("Missing daily delivery history.")
        state = StateStore(path).data
        for entry in state["legacy"]["filings"]:
            covered.update(v for v in entry.split(":") if ACCESSION.fullmatch(v))
        for key, record in state["outbox"].items():
            if record["status"] not in BLOCKED:
                continue
            if path == daily.IPO:
                covered.add(record["filing_key"].split(":")[-1])
            elif key.startswith("listing:"):
                covered.update(references(record["payload"]))
    return covered


def prior_message(box, accessions):
    # Prefer the filing that prompted the daily review. A later disclosure
    # may be the only one that has an intraday receipt.
    for acc in accessions:
        event = box.get(acc, {})
        if event.get("status") in {"sending", "uncertain"}:
            raise ValueError("Unresolved intraday delivery. Check the channel before retrying.")
        if event.get("status") == "sent":
            return event["message_id"]
    return ""

def edited_today(day):
    return sum(1 for path in (daily.IPO, daily.MARKET)
               for row in StateStore(path).data.get("filing_updates", {}).values()
               if row["date"] == day)
