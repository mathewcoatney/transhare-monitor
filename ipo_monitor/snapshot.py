"""Public, data-only handoff for hosted runners without EDGAR / quotes access.

Collector never uses the webhook. A packet contains no executable instructions,
delivery receipts or message text. GitHub rechecks current listing and halt data.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import __version__, listings
from .analysis import final_age
from .quiet import validate_review
from .delivery import DiscordWebhook
from .engine import Monitor
from .market import MarketClient, sessions
from .models import Assessment
from .persistence import GitCheckpoint
from .radar import EDGAR, ET, LIST_PATH, ROOT, run
from .sec import ACCESSION, FINALS, FORMS, SecClient, valid_document
from .state import StateStore, _check_no_credentials, _unique_object

METRICS = {"status", "rvol", "previous_rvol", "change_pct", "close_location", "direction", "close_times_volume"}
FOLLOW = {"up_top", "open_close_pct"}
AGENTS = {"VStock Transfer", "Transhare Corporation"}
SCRATCH = Path("output")
SNAPSHOT = SCRATCH / "snapshot.json"


def marker(raw):
    packet = json.loads(raw)
    return {"as_of": packet["as_of"], "collected_at": packet["collected_at"],
            "sha256": hashlib.sha256(raw).hexdigest()}


def make_packet(scan, volume, seed):
    def read(folder, name):
        return json.loads((folder / name).read_text(encoding="utf-8"))
    health = read(scan, "health.json")
    stats = read(volume, "volume-health.json")
    if not (health["healthy"] and health["scan_complete"] and stats["healthy"]):
        raise ValueError("Incomplete collection. Do not publish this snapshot.")
    rows, finals = read(volume, "volume.json"), read(volume, "finals.json")
    metrics = {r["key"]: {k: r[k] for k in METRICS | FOLLOW | {"review"} if k in r} for r in rows
               if r["listed"] and (r.get("screenable") or r.get("halts"))}
    # Keep no actual halt data in the handoff. A hit during collection can
    # only remove an event, never promote it if the notice later disappears.
    for item in metrics.values():
        if item["status"].startswith("HOLD"):
            item.clear()
            item["status"] = "HOLD"
    # Keep the core market summary readable by the previous release during
    # rollout. Only numeric measurements and public evidence cross this boundary.
    reviews = {k: m.pop("review") for k,m in metrics.items() if "review" in m}
    # A preview writes a later started_at. Preserve the original observation time.
    collected_at = health.get("collected_at", health["started_at"])
    return dict(version=__version__, collected_at=collected_at, as_of=health["as_of"],
                start=health["search_start"], discovered=health["discovered"], assessed=health["assessed"],
                assessments=read(scan, "candidates.json"), session=stats["session"],
                seed_keys=sorted(k for k in finals if k in seed),
                other_finals={k:v for k,v in finals.items() if k not in seed},
                matched=[[r["cik"],r["ticker"],r["exchange"]] for r in rows if r["listed"]],
                metrics=metrics, quiet_reviews=reviews)


def validate(packet, seed, now):
    _check_no_credentials(packet)
    today = now.astimezone(ET).date()
    stamp = datetime.fromisoformat(packet["collected_at"])
    if stamp.tzinfo is None:
        raise ValueError("Collection time must include a timezone.")
    if (packet["version"] != __version__ or packet["as_of"] != today.isoformat()
            or stamp.astimezone(ET).date() != today or not -60 <= (now - stamp).total_seconds() <= 6*3600):
        raise ValueError("Snapshot is stale or belongs to another release or date.")
    if packet["session"] != sessions(today-timedelta(days=10), today-timedelta(days=1))[-1].isoformat():
        raise ValueError("Unexpected session in daily snapshot.")
    if type(packet["discovered"]) is not int or packet["discovered"] < 0:
        raise ValueError("Invalid discovery count.")
    if "discovered_by_form" in packet:
        counts = packet["discovered_by_form"]
        if (not isinstance(counts, dict) or not counts.keys() <= FORMS
                or any(type(n) is not int or n < 0 for n in counts.values())
                or sum(counts.values()) != packet["discovered"]):
            raise ValueError("Inconsistent SEC filing counts.")
    if date.fromisoformat(packet["start"]) > today:
        raise ValueError("Invalid start of coverage.")
    seen = set()
    for raw in packet["assessments"]:
        a = Assessment.from_dict(raw)
        f = a.filing
        if (not re.fullmatch(r"\d{10}", f.cik) or not int(f.cik) or f.cik in seen
                or not ACCESSION.fullmatch(f.accession) or f.form not in FORMS
                or (f.primary_document and not valid_document(f.primary_document))
                or date.fromisoformat(f.filed) > today or a.disposition not in {"review","eligible","rejected"}):
            raise ValueError("Invalid filing identity in snapshot.")
        seen.add(f.cik)
        if not a.eligible:
            continue
        if (a.transfer_agent not in AGENTS or not {"transfer_agent","exchange","ipo"} <= a.facts.keys()
                or a.facts["transfer_agent"].value != a.transfer_agent or a.facts["exchange"].value != a.exchange
                or (a.ticker and ("ticker" not in a.facts or a.facts["ticker"].value != a.ticker))
                or any(a.facts[k].url != f.url or not a.facts[k].excerpt for k in ("transfer_agent","exchange","ipo"))
                or (f.form in FINALS and final_age(date.fromisoformat(f.filed), today) > 2)):
            raise ValueError("IPO evidence failed validation.")
    if len(seen) != packet["assessed"] or (packet["discovered"] and not seen):
        raise ValueError("Incomplete assessments.")
    keys = set(packet["seed_keys"])
    if not keys.issubset(seed) or keys.intersection(packet["other_finals"]):
        raise ValueError("Unknown or overridden seed.")
    for key, r in packet["other_finals"].items():
        cik, accession = key.split(":")
        if not re.fullmatch(r"\d{10}",cik) or not ACCESSION.fullmatch(accession):
            raise ValueError("Unverified final identity.")
        prefix = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/"
        if (not r["url"].startswith(prefix) or not valid_document(r["url"][len(prefix):])
                or r["disposition"] not in {"eligible","rejected","review"}
                or (r["disposition"]=="eligible" and r["agent"] not in AGENTS)):
            raise ValueError("Unknown prospectus source.")
    records = {**{k:seed[k] for k in keys}, **packet["other_finals"]}
    for row in records.values():
        age = (today-date.fromisoformat(row["filed"])).days
        if not 0 <= age < 730:
            raise ValueError("Final outside two-year cohort.")
    identities = {(k.split(":")[0], r["ticker"], r["exchange"]) for k, r in records.items()
                  if r.get("disposition") == "eligible"}
    for match in packet["matched"]:
        if not isinstance(match, list) or len(match) != 3 or tuple(match) not in identities:
            raise ValueError("Unverified listing identity.")
    reviews = packet.get("quiet_reviews", {})
    if not isinstance(reviews, dict) or not set(reviews).issubset(packet["metrics"]):
        raise ValueError("Unmatched quiet-volume review.")
    for key, metric in packet["metrics"].items():
        if key not in records or not isinstance(metric, dict) or not set(metric).issubset(METRICS | FOLLOW):
            raise ValueError("Foreign instrument or forbidden market field.")
        r = records[key]
        if [key.split(":")[0], r.get("ticker"), r.get("exchange")] not in packet["matched"]:
            raise ValueError("Volume observations must match the listing identity.")
        status = metric["status"]
        if status in {"HOLD", "NEW • under 22 sessions"}:
            if set(metric) != {"status"} or key in reviews:
                raise ValueError("Non-trading observations cannot contain signal fields.")
            continue
        if set(metric) & FOLLOW:
            outcome = metric.get("open_close_pct")
            if (type(metric.get("up_top")) is not bool or type(outcome) not in {int,float}
                    or not math.isfinite(outcome) or outcome < -100
                    or (metric["up_top"] and (metric.get("direction") != "UP"
                                               or (metric.get("close_location") or 0) < .75))):
                raise ValueError("Invalid forward research metric.")
        if (set(metric) - FOLLOW != METRICS or status not in {"NEW 3×","CONTINUATION","BELOW 3×"}
                or metric["direction"] not in {"UP","DOWN","FLAT"}
                or any(type(metric[k]) not in {int,float} or not math.isfinite(metric[k])
                       for k in ("rvol","previous_rvol","change_pct","close_times_volume"))
                or metric["close_times_volume"] <= 0 or metric["change_pct"] < -100
                or metric["rvol"] < 0 or metric["previous_rvol"] < 0
                or (metric["close_location"] is not None and (type(metric["close_location"]) not in (int, float) or not 0 <= metric["close_location"] <= 1))
                or (status == "NEW 3×" and (metric["rvol"] < 3 or metric["previous_rvol"] > 3))):
            raise ValueError("Invalid market metric.")
        if key in reviews:
            validate_review(reviews[key], metric, packet["session"], r, key.split(":")[0], stamp)
        elif "quiet_reviews" in packet:
            raise ValueError("Missing quiet-volume measurements.")
    if packet.get("inventory_ready"):
        extra = packet.get("exchange_review")
        if not isinstance(extra, dict):
            raise ValueError("Missing exchange listing review.")
        listings.validate(extra, today)
        for cik, ticker, venue in extra["pairs"]:
            if cik not in extra["book"] or venue not in listings.VENUES or not re.fullmatch(r"[A-Z0-9./-]{1,18}",ticker):
                raise ValueError("Unverified exchange directory entry.")
    return packet


def now():
    return datetime.now(timezone.utc)


def collect(seed):
    sec = SecClient(os.getenv("SEC_USER_AGENT") or EDGAR)
    store = StateStore("monitor_state.json","seen_filings.json")
    monitor = Monitor(sec,store,as_of=now().astimezone(ET).date())
    summary = monitor.run(out_dir=SCRATCH)
    if not summary["healthy"]:
        raise ValueError("SEC coverage incomplete. Inspect health.json.")
    run(sec,MarketClient(),StateStore("market_state.json"),seed,SCRATCH,
        cutoff=datetime.fromisoformat(summary["started_at"]))
    data = validate(make_packet(SCRATCH,SCRATCH,seed),seed,now())
    SNAPSHOT.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",encoding="utf-8")
    print("Complete public snapshot", data["as_of"], data["assessed"], "assessments")
    (SCRATCH / "ready.json").write_text(json.dumps(marker(SNAPSHOT.read_bytes()), indent=2) + "\n", encoding="utf-8")
    print(SNAPSHOT)


def consume(path, seed, *, deliver=False, check=False, max_alerts=5):
    if not 0 < path.stat().st_size <= 3_000_000:
        raise ValueError("Snapshot size outside supported range.")
    packet = validate(json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object),seed,now())
    webhook = DiscordWebhook(os.environ.get("DISCORD_WEBHOOK_URL","")) if deliver or check else None
    result = webhook.check() if webhook else None
    if result:
        print("webhook_ready =", result.ready)
        if not result.ready:
            raise ValueError(result.error)
    def ledger(name, legacy=None):
        path = Path(name)
        return StateStore(path,legacy,checkpoint=GitCheckpoint(Path.cwd(),path) if deliver else None)
    def publish(text):
        if LIST_PATH.exists() and LIST_PATH.read_text() == text:
            return
        checkpoint = GitCheckpoint(Path.cwd(),LIST_PATH)
        LIST_PATH.write_text(text)
        checkpoint()
    filings = Monitor(None,ledger("monitor_state.json","seen_filings.json"),webhook=webhook,
                      webhook_check=result, max_alerts=max_alerts, as_of=date.fromisoformat(packet["as_of"]))
    summary = filings.run(deliver=deliver,out_dir=SCRATCH,packet=packet)
    print(json.dumps(summary,indent=2))
    if not summary["healthy"] or summary.get("deferred"):
        raise ValueError("Filing delivery incomplete. Inspect saved receipts and cooldowns before retrying.")
    volume = run(None,MarketClient(),ledger("market_state.json"),seed,SCRATCH,
                 webhook=webhook if deliver else None,publish=publish if deliver else None,packet=packet)
    print(json.dumps(volume,indent=2))
    if not volume["healthy"]:
        raise ValueError("Incomplete volume review. See volume-health.json.")
    return summary, volume


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=["collect","preview","deliver"])
    parser.add_argument("--file",type=Path,default=SNAPSHOT)
    parser.add_argument("--check-webhook",action="store_true")
    args = parser.parse_args()
    try:
        seed = json.loads((ROOT/"finals.json").read_text(encoding="utf-8"))
        if args.command == "collect":
            collect(seed)
        else:
            consume(args.file,seed,deliver=args.command=="deliver",check=args.check_webhook)
        return 0
    except (ValueError, RuntimeError, KeyError, OSError, TypeError) as exc:
        print("Snapshot stopped safely",type(exc).__name__,str(exc)[:160] if isinstance(exc,(RuntimeError,ValueError)) else "", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
