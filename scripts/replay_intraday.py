"""Replay a week of public SEC evidence twice without webhook access or state writes."""
from datetime import timedelta
import os

from ipo_monitor import intraday, weekday


def main():
    if os.environ.get("DISCORD_WEBHOOK_URL"):
        raise ValueError("The SEC replay cannot have a webhook.")
    day = weekday.now().astimezone(weekday.CT).date()
    start = day - timedelta(days=7)
    sec = intraday.SecClient(weekday.sec_identity(os.environ))
    rows, counts, errors = intraday.discover(sec, start, day, set())
    if errors or not rows:
        raise ValueError("Replay has missing search results.")
    indirect = 0
    for acc, row in rows.items():
        filing = intraday.validate(row, start, day)
        if acc != filing.accession or not intraday.card(row)["embeds"]:
            raise ValueError("A result does not match the alert identity.")
        indirect += bool(row["earlier"])
    repeated, _, errors = intraday.discover(sec, start, day, set(rows))
    if errors:
        raise ValueError("Replay coverage incomplete.")
    if rows.keys() & repeated.keys():
        raise ValueError("An existing filing would be posted a second time.")
    print(f"Validated {len(rows)} unique SEC accessions, including {indirect} exchange links.")
    print(f"Second pass skipped all prior accessions. {len(repeated)} newly indexed since the first pass.")
    print(f"Source counts {counts}. No Discord access.")


if __name__ == "__main__":
    main()
