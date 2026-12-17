"""Transhare IPO Intelligence. Running without --deliver is always a preview."""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from ipo_monitor.delivery import DiscordWebhook
from ipo_monitor.engine import Monitor
from ipo_monitor.persistence import GitCheckpoint
from ipo_monitor.sec import SecClient
from ipo_monitor.state import StateStore


def positive(value: str) -> int:
    number = int(value)
    if number < 1 or number > 730:
        raise argparse.ArgumentTypeError("Choose a value between 1 and 730.")
    return number


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", choices=["scan"], default="scan")
    parser.add_argument("--deliver", action="store_true", help="Deliver verified new IPOs to the configured webhook.")
    parser.add_argument("--check-webhook", action="store_true", help="Read-only webhook authentication check; does not post.")
    parser.add_argument("--git-checkpoint", action="store_true", help="Push durable state before and after every delivery.")
    parser.add_argument("--state", type=Path, default=Path("monitor_state.json"))
    parser.add_argument("--legacy-state", type=Path, default=Path("seen_filings.json"))
    parser.add_argument("--out-dir", type=Path, default=Path("output"))
    parser.add_argument("--as-of", type=date.fromisoformat, help="Preview date; historical delivery is disabled.")
    parser.add_argument("--backfill-days", type=positive, default=45)
    parser.add_argument("--ongoing-days", type=positive, default=7)
    parser.add_argument("--max-alerts", type=positive, default=5)
    args = parser.parse_args(argv)
    today = datetime.now(timezone.utc).date()
    if args.deliver and args.as_of and args.as_of != today:
        parser.error("--as-of can change preview dates only.")
    if args.deliver and os.environ.get("GITHUB_ACTIONS") == "true" and not args.git_checkpoint:
        parser.error("GitHub delivery requires --git-checkpoint so history cannot be lost.")
    try:
        checkpoint = None
        if args.deliver and args.git_checkpoint:
            checkpoint = GitCheckpoint(Path.cwd(), args.state,
                                       os.environ.get("MONITOR_BRANCH", "main"))
        store = StateStore(args.state, legacy_path=args.legacy_state, checkpoint=checkpoint)
        webhook = DiscordWebhook(os.environ.get("DISCORD_WEBHOOK_URL", "")) if args.deliver or args.check_webhook else None
        webhook_check = webhook.check() if args.check_webhook else None
        sec = SecClient(os.environ.get("SEC_USER_AGENT", "TranshareMonitor/3.0 (+https://github.com/mathewcoatney/transhare-monitor/issues)"))
        monitor = Monitor(sec, store, webhook=webhook, as_of=args.as_of or today,
                          backfill_days=args.backfill_days, ongoing_days=args.ongoing_days,
                          max_alerts=args.max_alerts, webhook_check=webhook_check)
        result = monitor.run(deliver=args.deliver, out_dir=args.out_dir)
        print(json.dumps(result, indent=2))
        print(f"Review: {args.out_dir / 'report.md'}")
        return 0 if result.get("healthy") else 1
    except (ValueError, RuntimeError) as exc:
        print(f"Monitor stopped safely: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Monitor stopped on unexpected {type(exc).__name__}; inspect the preserved state artifact.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
