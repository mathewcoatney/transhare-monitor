# Operations and recovery

This guide explains what the monitor does automatically, how to review a run, and how to recover without losing history or repeating alerts.

## Where it runs

The existing public repository runs Python through GitHub Actions. The monitor uses a Discord incoming webhook; it does not need a Discord Gateway bot or Message Content Intent. SEC submissions and filings are public sources with no paid API key. [SEC API documentation](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) · [Discord webhooks](https://docs.discord.com/developers/resources/webhook)

The daily request starts with a validated publication. The fallback schedule is `17 13 * * *`: 13:17 UTC, 7:17 a.m. CST or 8:17 a.m. CDT. GitHub runs schedules on the default branch and can delay or drop scheduled jobs under load. Minute 17 avoids the start-of-hour concentration. Public-repository schedules may be disabled after 60 days without repository activity; check the workflow's status if runs stop. [Official scheduling behavior](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

Workflow runs are serialized so a manual run and scheduled run cannot send the same issuer concurrently. Delivery requires `contents: write` to save checkpoints. A repository or organization policy that prevents a checkpoint stops outgoing messages.

## Data handoff

Some hosted runners reject EDGAR and Nasdaq history requests. An independent scheduled job on a data-capable host prepares the public facts at 06:15 America/Chicago. It never sees the Discord secret. The delivery runner only needs the public listing directory, halt feed, GitHub and Discord.

1. Check out current main, including both ledgers if present. Use Python 3.11 or later and a clean working directory.
2. Run **python -m ipo_monitor.snapshot collect**. Allow paced requests to finish. On failure inspect the health files and run **python scripts/check_sources.py** to isolate the source. Do not publish partial output.
3. Replace only **research/snapshot.json** on the existing **data/ipo-research** branch with the generated **output/snapshot.json**. Use a current blob SHA and compare the resulting blob with **git hash-object output/snapshot.json**. Keep private information and raw price files out of the repository.
4. With the publisher authenticated as the repository owner, copy only the generated **output/ready.json** to **research/ready.json** on **main** in its own commit. Use the current file SHA. This requests live delivery through the single monitor workflow. Never publish a ready file for an unverified upload. The marker contains the Eastern date, collection timestamp and SHA-256 of the exact snapshot bytes. No webhook credentials are available to the collector.
5. Actions fetches JSON as data. It never runs code from the data branch. Check the snapshot commit in the artifact. A packet must cover the scan window, match the release and Eastern date, identify the prior session and be at most six hours old. A missed collection needs a fresh run. Never edit the timestamp by hand.
6. The collector re-queries the rolling window and uses immutable final-prospectus records plus previously saved additions. Reset a bad cached record only after reviewing its SEC accession. Refresh the market holiday table before 2029 or after an exceptional closure.

## Trigger behavior

| Trigger | Default behavior |
| --- | --- |
| Owner publication of only `research/ready.json` on main | Verify the single non-forced commit, marker and current data. Deliver the daily batch if still outstanding. |
| Daily schedule | Recover an outstanding daily batch with a fresh, validated snapshot. |
| Monitor-code or workflow push to `main` | Preview; no webhook messages. |
| **Run workflow**, deliver unchecked | Preview; no webhook messages. |
| **Run workflow**, deliver checked | Live delivery with durable Git checkpoints. |
| Local `python main.py scan` | Preview. |
| Local `python main.py scan --deliver --git-checkpoint` | Live delivery if configuration and checkpoint requirements are satisfied. |

After both stages finish, **research/delivery.json** links to the completing run and records the date, session, coverage, queue and receipt counts. **confirmed** requires saved message identifiers. **quiet** records a completed day with no new messages. A prior date means today is still outstanding. The receipt contains no webhook or channel identifier. A failed run leaves the prior daily receipt in place.

Live runs check the durable ledgers before sending. A late run after daily completion checks the saved totals and exits. A partial failure resumes only missing events, up to five new IPO cards per Eastern day. An unresolved send or inconsistent receipt blocks a retry pending reconciliation. Use the Actions summary and both saved ledgers when investigating a failure.

A preview does not update the persistent coverage cursor, pending queue or announced identities. It can show the same potential candidates repeatedly without affecting the next live run. Only the listed paths start a code preview. Mixed code and marker commits cannot request a delivery.

Scheduled snapshot delivery always uses Git checkpoints. A standalone local `--deliver` can use durable local files without Git, but that is not the workflow used by this repository and should not be run from disposable storage.

## Inputs

| Input | Location | Meaning |
| --- | --- | --- |
| `DISCORD_WEBHOOK_URL` | GitHub repository **Secret** | Existing webhook for the intended channel. Required for delivery. |
| `SEC_USER_AGENT` | Collector environment | Optional SEC identity override. The default uses the public project contact. |
| `seen_filings.json` | Versioned file | Legacy suppression records imported into the current state. Preserve it. |
| `monitor_state.json` | Versioned file created/updated by live runs | Issuer history, snapshots, coverage and delivery queue. |

The volume ledger **market_state.json** holds delivery receipts, recent final prospectuses and observed events. Preserve it alongside **monitor_state.json**. The research list uses current identity checks and deliberately retains flagged names. A missing or stale halt feed blocks the volume digest. Independently qualified IPO cards may already have been delivered before a venue check fails.

The webhook URL contains a credential. Error messages are designed not to print it. Keep it out of source, issues, PRs and screenshots.

The CLI supports `--state`, `--legacy-state`, `--out-dir`, `--backfill-days`, `--ongoing-days` and `--max-alerts`. `--as-of YYYY-MM-DD` supports reproducible historical previews; historical delivery is disabled. Run `python main.py --help` for the available options in the deployed revision.

`--check-webhook` performs a read-only identity/access check against the configured Discord integration. GitHub preview runs include this check and report `webhook_ready`; they do not post a test message. Webhook credentials and channel identifiers are not copied into reports.

## Coverage and freshness

Initial discovery looks back 45 days. Normal discovery overlaps seven days. After incomplete processing or an outage, the next scan starts early enough to cover the gap plus the overlap. The coverage cursor advances only after complete discovery and issuer processing. Failed searches are never treated as zero results.

Search results are paginated and deduplicated by accession/issuer. Large search windows are subdivided. The canonical primary document is resolved from issuer submissions, rather than analyzing whichever exhibit matched the search. Older submission archives are read so public-reporting history is not hidden outside the recent array. The SEC explains the additional archive-file list in its [submissions API documentation](https://www.sec.gov/search-filings/edgar-application-programming-interfaces).

| Limit | Default | Purpose |
| --- | --- | --- |
| Initial backfill | 45 days | Establish research context and the current candidate set. |
| Ongoing overlap | 7 days | Revisit indexing delays and recent filings. |
| New-alert filing age | At most 7 calendar days | Avoid introducing old filings as current opportunities. |
| Final-prospectus age | At most 2 calendar days | Exclude stale 424B4 alerts. |
| New deliveries per run | At most 5 | Keep recovery/backfill from flooding the channel. |

Pending records are checked against current filings before sending. Completed, withdrawn, stale, no-longer-qualified or already-announced offerings are cancelled instead of replayed. A queue entry is not permission to send an obsolete snapshot. Discord rate-limit delays are retained for later retries when applicable.

## Understanding the output

Open **Actions → Transhare IPO Intelligence → the run**. The readable report appears in the run summary. The artifact `ipo-monitor-<run ID>-<attempt>` retains `output/` and recovery state for 30 days. Start with `report.md`, `health.json` and `delivery-status.json`.

| Outcome | Meaning |
| --- | --- |
| `eligible` | Filing qualification passed. Delivery still depends on freshness, no-repeat history and the per-run limit. |
| `review` | Evidence was incomplete or ambiguous; that assessment does not produce an IPO alert. |
| `rejected` | A definite exclusion applies; the report records why. |
| Healthy, zero sent | Can be normal: no new issuer qualified, or all were already introduced. |
| Incomplete discovery | Coverage is unknown, so no messages are published from that run. |
| Issuer-specific source failure | The scheduled collector will not publish a failed scan. Standalone filing-only mode can still process independently verified issuers. |
| Uncertain delivery | Discord might have received a message, but the monitor cannot establish the result. Reconciliation is required. |

`candidates.json` preserves attributed values and excerpts. `discord-preview.json` contains possible card payloads, not posting receipts. `delivery-status.json` provides the actual queue/receipt status. `tradingview-watchlist.txt` uses `NASDAQ:`, `NYSE:` or `AMEX:` prefixes for valid qualified symbols; some proposed symbols will not resolve on TradingView yet.

## How delivery is protected

1. Complete discovery and verify the candidate's current primary filing and history.
2. Check legacy suppression, prior CIK introductions and prior announced symbols.
3. Save research and pending records atomically; commit and push the checkpoint.
4. Change one event to `sending`; commit and push that intent before calling Discord.
5. POST with `wait=true` and `allowed_mentions.parse=[]`.
6. When Discord returns a valid saved-message ID, record `sent`, the ID and announced identity; commit and push before another message.
7. Hold ambiguous outcomes as `uncertain`. A runner stopped after intent is treated as potentially delivered when it recovers.

The previous implementation attempted to rebase before committing modified state and hid push failures. Checkpoint failure now stops delivery. A crash after posting but before receipt persistence is handled as uncertainty rather than silently replayed. Discord's default `wait=false` does not provide the same saved-message confirmation. [Execute Webhook](https://docs.discord.com/developers/resources/webhook#execute-webhook)

The design prioritizes avoiding duplicates. It does not promise exactly-once delivery across a network failure.

## Troubleshooting

| Symptom | Check / next step |
| --- | --- |
| No recent runs | Open the workflow. Enable it if disabled, then run a preview. Check the default branch and schedule. |
| Green run, no Discord post | Read `sent`, `suppressed`, `queued` and candidate reasons. No new qualified issuer is a valid result. |
| Missing/unauthorized/deleted webhook | Check the repository secret and channel integration. A failed delivery is not marked sent. |
| SEC 403 or rate limiting | Verify the identifying User-Agent. Retry on a later run; aggressive repeated requests do not improve access. |
| Incomplete SEC JSON, pagination or history | Preserve state, inspect the recorded error, and retry after the source recovers or correct the parser if its schema changed. |
| Git checkpoint fails | Check write permissions, branch rules and state conflicts. Fix persistence before another live delivery. |
| `uncertain` delivery | Follow reconciliation below. Re-running live mode does not blindly replay the event. |
| Older candidates in a report | Research backfill is wider than the dispatch freshness window. Check delivery status rather than assuming all candidates were posted. |
| Desired issuer held for review | Read the filing and reason. Add a representative fixture and a narrow parser correction if evidence is present; retain qualification checks. |

## Reconciling an uncertain delivery

For volume delivery, reconcile the session key in market_state.json and preserve its halt fingerprints. Any uncertain volume receipt holds the digest queue. For introductions, use the issuer key in monitor_state.json. Keep the event and attempted timestamp. Search the intended Discord channel for the issuer/ticker around that time. Compare the exact filing accession and card content.

- **Present:** preserve the Discord message ID and resolve the existing event as delivered. Keep that issuer suppressed for future introductions.
- **Absent:** after inspecting the channel, resolve the existing event for retry. The next scan must revalidate freshness and qualification.
- **Still unclear:** keep it uncertain. The monitor will not repeat it automatically.

Use a narrowly reviewed state correction if the deployed revision does not provide a resolution command. Preserve all other records and include the reconciliation evidence in the commit description without webhook credentials. Do not delete the state file, wipe legacy history, or change `uncertain` to `pending` without first checking Discord. The current command help is authoritative about whether a dedicated resolution helper exists.

## Updating and rollback

Run the standard-library tests before applying a change:

```bash
python -m unittest discover -s tests -v
```

Use a preview for new parsing rules and inspect accepted/rejected examples. Code pushes affecting the monitor preview the scan; the scheduled workflow retains once-daily introductions.

To roll back code, restore the previous code while preserving the latest delivery state. Rolling state backward can repeat posts. Do not restore the old broken state-saving workflow as a recovery shortcut.

## Source limits

SEC full-text search is a website-backed endpoint, not a promised stable versioned API. Indexing can lag and unusual prospectus wording can require review. The monitor records missing evidence rather than inventing it. Requests identify the monitor and are paced below the SEC's published maximum. [SEC access guidance](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data)

Daily history comes from the Nasdaq website. The [symbol directory](https://www.nasdaqtrader.com/trader.aspx?id=symboldirdefs) and [halt snapshot](https://www.nasdaqtrader.com/Trader.aspx?id=TradeHaltCodes) are checked again before the volume decision. Absence from a snapshot cannot certify trading. Corporate actions and changed identifiers may compromise comparisons. Check [SEC suspensions](https://www.sec.gov/enforcement-litigation/trading-suspensions) and current issuer filings separately.

The forward table records each qualifying observation once, including events beyond the Discord display cap. A first observation at or after the target session's regular open is late. Missing outcomes stay missing. The table measures daily changes, including available bars with later holds, without assuming an executable trade. Preview changes exist only in the run artifact.
