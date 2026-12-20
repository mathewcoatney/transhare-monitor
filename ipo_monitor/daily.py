"""One daily delivery from a verified publication, schedule or authorized manual run.

Only trusted main code runs. The data branch contributes exactly one JSON blob.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from zoneinfo import ZoneInfo

from . import snapshot
from .persistence import GitCheckpoint
from .radar import ET
from .state import StateStore, _read_json

READY = Path("research/ready.json")
RECEIPT = Path("research/delivery.json")
IPO = Path("monitor_state.json")
MARKET = Path("market_state.json")
REPOSITORY = "mathewcoatney/transhare-monitor"
OWNER = REPOSITORY.split("/")[0]
RUNS = "https://github.com/" + REPOSITORY + "/actions/runs/"
SHA = re.compile("[a-f0-9]{40}")


def single_publication(env):
    """Reject forced updates, branch creation, merges and mixed code/data pushes."""
    before, after = env.get("BEFORE_SHA", ""), env.get("GITHUB_SHA", "")
    if (env.get("GITHUB_ACTOR") != OWNER or env.get("PUSH_FORCED") != "false"
            or not all(SHA.fullmatch(x) and int(x, 16) for x in (before, after))):
        return False

    def git(*args):
        return subprocess.check_output(["git", *args], timeout=30)

    if git("show", "-s", "--format=%P", after).decode().strip() != before:
        return False
    changes = git("diff", "--no-renames", "--name-only", "-z", before, after, "--")
    if changes != READY.as_posix().encode() + b"\0":
        return False
    if not READY.is_file() or READY.is_symlink() or READY.stat().st_size > 512:
        raise ValueError("Daily publication marker is missing or malformed.")
    if git("show", f"{after}:{READY}") != READY.read_bytes():
        raise ValueError("Publication was superseded. Use the latest run.")
    return True


def mode(env, path):
    if env.get("GITHUB_REPOSITORY") != REPOSITORY or env.get("GITHUB_REF") != "refs/heads/main":
        raise ValueError("Delivery is only available on the production default branch.")
    event = env.get("GITHUB_EVENT_NAME")
    if event == "schedule":
        return "scheduled"
    if event == "workflow_dispatch":
        return "manual" if env.get("DELIVER_INPUT") == "true" else "preview"
    if event != "push" or not single_publication(env):
        return "preview"
    if not 0 < path.stat().st_size <= 3_000_000 or _read_json(READY) != snapshot.marker(path.read_bytes()):
        raise ValueError("The requested publication does not match the data branch. No messages sent.")
    return "publication"


def confirmed(day, *, details=False):
    """Use receipt dates so partial runs and retries count together."""
    counts = []
    ids = set()
    listing_count = 0
    for file in (IPO, MARKET):
        count = 0
        for key, record in StateStore(file).data["outbox"].items():
            if record["status"] in ("sending", "uncertain"):
                raise ValueError("A previous send is unconfirmed. Reconcile the channel before delivery.")
            if record["status"] != "sent":
                continue
            mid = record.get("message_id", "")
            stamp = datetime.fromisoformat(record["sent_at"])
            if stamp.tzinfo is None or not re.fullmatch(r"[0-9]{1,25}", mid) or mid in ids:
                raise ValueError("A saved receipt is invalid or duplicated. Review the delivery ledger.")
            ids.add(mid)
            if stamp.astimezone(ET).date().isoformat() == day:
                if file == MARKET and key.startswith("listing:"):
                    listing_count += 1
                else:
                    count += 1
        counts.append(count)
    return (*counts, listing_count) if details else tuple(counts)


def already_finished(day, counts):
    if not RECEIPT.exists():
        return False
    receipt = _read_json(RECEIPT)
    prior = date.fromisoformat(receipt["as_of"]).isoformat()
    if prior > day:
        raise ValueError("Future completion receipt. Check the run date before retrying.")
    # Even tomorrow, a missing ledger must not be treated as a fresh install.
    recorded = counts if prior == day and len(counts) == 3 else confirmed(prior, details=True)
    if (receipt["status"] != ("confirmed" if sum(recorded) else "quiet")
            or recorded != (receipt["ipo_receipts"], receipt.get("halt_receipts", receipt.get("volume_receipts")),
                            receipt.get("listing_receipts", 0))
            or not (IPO.is_file() and MARKET.is_file())):
        raise ValueError("The daily receipt and message history disagree. Review before retrying.")
    return prior == day


def quantity(n, label):
    return f"{n} {label}" + ("" if n == 1 else "s")


def report(text):
    print(text)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fp:
            fp.write(text + "\n\n")


def daily(env, now, path=snapshot.SNAPSHOT):
    if now.astimezone(ZoneInfo("America/Chicago")).weekday() >= 5 or now.astimezone(ET).weekday() >= 5:
        report("Weekend · delivery disabled. No changes to the ledgers.")
        return
    trigger = mode(env, path)
    live = trigger != "preview"
    today = now.astimezone(ET).date().isoformat()
    report(f"### {today} · {trigger}")
    if live:
        counts = confirmed(today)
        if already_finished(today, counts):
            report(f"Already completed. Saved receipts for {quantity(counts[0], 'IPO card')} and "
                   f"{quantity(counts[1], 'volume digest')}. No repeat delivery.")
            return
    seed = _read_json(snapshot.ROOT / "finals.json")
    filings, volume = snapshot.consume(path, seed, deliver=live, check=True,
                                       max_alerts=max(0, 5 - counts[0]) if live else 5)
    if not live:
        report(f"Preview only. {quantity(filings['queued'], 'IPO card')} queued. Volume review complete. "
               "No Discord posts or changes to delivery history.")
        return
    if filings["as_of"] != today or not filings["healthy"] or not volume["healthy"]:
        raise ValueError("Incomplete run. No completion receipt recorded.")
    ipos, digests = confirmed(today)
    if (ipos != counts[0] + filings["sent"]
            or digests != counts[1] + int(volume["delivery"] == "sent")):
        raise ValueError("Run totals and saved receipts disagree. Check the channel before retrying.")
    run_id = env["GITHUB_RUN_ID"]
    if not re.fullmatch(r"\d+", run_id):
        raise ValueError("Invalid run identifier.")
    receipt = dict(as_of=today, status="confirmed" if ipos + digests else "quiet",
                   completed_at=datetime.now(timezone.utc).isoformat(),
                   collected_at=filings["collected_at"], trigger=trigger, run=RUNS + run_id,
                   filings=filings["discovered"], issuers=filings["assessed"],
                   session=volume["session"], screened=volume["screened"], crosses=volume["crosses"],
                   quiet_candidates=volume["quiet_candidates"], purchase_matches=volume["purchase_matches"],
                   late_volume=volume["late"], disclosure_unavailable=volume["disclosure_unavailable"],
                   ipo_receipts=ipos, volume_receipts=digests, queued=filings["queued"])
    checkpoint = GitCheckpoint(Path.cwd(), RECEIPT)
    RECEIPT.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    checkpoint()
    if ipos or digests:
        report(f"**Confirmed** · Discord saved {quantity(ipos, 'IPO card')} and "
               f"{quantity(digests, 'volume digest')}. Remaining queue size is {filings['queued']}.")
    else:
        report("**Quiet day** · Both scans completed successfully. No new alerts qualified.")


def main():
    try:
        daily(os.environ, snapshot.now())
        return 0
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        # No response bodies, webhook URLs, identifiers or subprocess diagnostics.
        detail = str(exc)[:200] if type(exc) in (ValueError, RuntimeError) else type(exc).__name__
        if any(item in detail.lower() for item in ("http://", "https://", "token", "webhooks/")):
            detail = type(exc).__name__
        report("**Monitor stopped** · " + detail)
        return 1


if __name__ == "__main__":
    sys.exit(main())
