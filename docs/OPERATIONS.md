# Operations and recovery

## Intraday publication

[Check runs](../../actions/workflows/intraday.yml) and [the intraday ledger](../research/intraday.json) are independent of the daily completion. The workflow runs at minutes 02, 07, 12 and every five minutes through 57, from 05 through 21 Central each weekday. It coalesces delayed checks. The two collectors can run concurrently. Their publishing jobs share a FIFO queue and reload current history before sending. Only checkpoint and request files from the other workflow may have changed since collection. Code and research-input changes invalidate the packet.

- The SEC queries cover Transhare, VStock, the spaced V Stock Transfer spelling and three exchange forms. The exchange queries also check issuer-specific name matches over the preceding 730 days. A historical connection is labeled separately. A mention can be in an exhibit or about a previous provider.
- The immutable starting inventory was collected on December 22, 2026, at 4:11 p.m. Central. Its 13 existing accessions are excluded from fast alerts. It does not affect the daily qualification checks. The first search includes the launch day. Each later search overlaps the last complete search by seven calendar days.
- Check `last_complete_scan_utc`, `last_run.counts`, `last_run.errors`, `last_run.held` and `last_run.queued`. A successful search with no changes saves a checkpoint when the previous one is at least 25 minutes old. The individual checks are in Actions. A partial result can publish independently verified accessions and cannot advance complete search coverage. A held message keeps the review flag open while other accessions continue.
- Each new accession saves a sending record before the webhook call and a receipt afterward. An interrupted request is held for manual reconciliation. Review the original filing number in the channel before resolving a held record. Never erase the ledger. Only definite rejections are eligible for automatic retry. Quiet runs send no messages.
- The daily reviewer can replace the embeds on an existing intraday alert with verified IPO or listing details. It requires the same message ID on the edit response. An edit failure cannot fall back to a new post. The daily receipt counts these edits separately under `updated_in_place`.
- A manual run defaults to preview. An owner-only main commit changing just `research/intraday-request.json` to a single `requested_at` ISO timestamp can request an additional current scan during operating hours. It expires after an hour. No branch, code push or pull request can request publication this way.
- Use `python -m ipo_monitor.intraday preview` and `python -m scripts.replay_intraday` with a declared SEC identity and no webhook to verify live sources and replay overlapping searches.

## Daily completion check

Start with [the most recent completion](../research/delivery.json). Verify the date, status, IPO and halt counts, remaining queue and linked run. A green skipped job or preview alone cannot establish delivery. If a date is missing, inspect [workflow runs](../../actions/workflows/monitor.yml) and the two outboxes. A partial run can already have delivered an IPO.

## Weekday triggers

| Central time or trigger | Action |
| --- | --- |
| 6:15 and 8:15 a.m. | The owner automation reads GitHub directly. If incomplete, it can request one run per date. It reports unresolved problems privately. |
| 6:23, 7:17, 8:43 and 11:37 a.m. | Independent GitHub schedule. Every slot can collect a fresh report without an owner request. |
| Owner changes only `research/ready.json` | One non-forced, single-parent main commit with exactly `{"date":"YYYY-MM-DD"}` for today requests a fresh run. The previous ready marker is obsolete. |
| Run workflow, deliver unchecked | Preview with no webhook access or history changes. |
| Run workflow, deliver checked | Use the same weekday, freshness and receipt checks as normal publication. |
| Saturday, Sunday or conflicting Eastern and Central dates | Production delivery is closed. A delayed job or rate-limit retry cannot post after the cutoff. |
| Other code pushes | Regression checks only. A same-repository pull request also exercises live public data and the artifact transfer without Discord. |

GitHub can delay or drop scheduled starts. The daily attempts share a concurrency group and production state. If a job fails, the next slot starts a fresh collection. For manual recovery use a **new run**, since a partial job rerun cannot consume a different attempt's artifact.

## Inputs and isolation

- The collector has read-only access and uses a full checkout. `SEC_USER_AGENT` can be supplied as an Actions variable with a project name and monitored email. The default reads the previously declared SEC identification from a pinned workflow in this repository's history. It parses one data field and never executes historical code. Do not print the contact or include it in artifacts.
- The collector uses the primary filings, SEC submission history, two-year final inventory and listing identity file. A filing discovery failure stops the batch. An inventory failure is isolated so independently verified IPOs can still be sent.
- The data file is valid only for the matching input revision, run ID, attempt, trigger and date, with a maximum age of six hours. The sender verifies the bytes against the collector job's checksum. The old data branch and the old volume snapshot commands are outside production.
- The sender alone has repository write permission. The existing `DISCORD_WEBHOOK_URL` secret is scoped to one step. No webhook is needed by CI or the owner automation.
- Keep `monitor_state.json`, `market_state.json`, `seen_filings.json` and `research/delivery.json` intact. The first two files hold the IPO and notice receipts. Historical volume receipts remain valid when checking earlier dates.
- The current watchlist requires both a matching SEC identity and a live Nasdaq directory record. Halt entries are matched separately. Verify current exchange status before relying on a name.

## Coverage and freshness

The initial research window is 45 days. Afterward the collector starts seven days before the last successful coverage watermark or seven days before today, whichever is earlier. An outage therefore extends coverage. Introductions require a filing within seven calendar days. Finals also require at most two elapsed weekdays, counting Monday through Friday. The daily cap is five IPO cards and one halt digest of up to five new notices. The listing report retains additional notices.

## SEC coverage checks

An invalid SEC search envelope or a failed search shard gets two delayed retries at the exact same offset. Only a valid page advances the search. If the page stays invalid, the client pauses and rechecks the entire batch in two smaller issuer groups or contiguous date ranges. Both parts must succeed. Repeated failure keeps the run incomplete and logs the offset. Access limits stop the scan without splitting. The SEC client uses bounded exponential backoff on network faults and server errors. If retries are exhausted for a search, it retries smaller complete ranges or pauses 16 seconds and repeats an indivisible single-day query once. Access limits and extended cooldowns stop the intraday search. A failed source stays visible in the checkpoint even when other matches can be delivered.

The exchange review runs separately from IPO eligibility. It searches CERT, 8-A12B and 10-12B independently over at least 21 calendar days. It looks for agent names over 730 days for those CIKs and separately checks recent agent disclosures against the issuer’s previous year of exchange events. The recent search overlaps the last successful date by at least seven days. A partial review retains the prior list and prevents a completed receipt. Newly identified same-event IPOs suppress duplicate exchange introductions within 45 days.

Read `listing-review.json` and `listing-preview.json` in the run output for evidence and unsent cards. If Nasdaq returns malformed halt content, the sender tries two more reads. A persistent outage marks halt status unavailable on independent listing cards, saves their receipts and leaves the daily batch open for recovery. A read-only preview must still pass the complete halt check. The daily receipt has `exchange_filings` search counts and a separate `listing_receipts` count. The market ledger holds the active `listing_book` and a key per CIK, event and stage. Preserve these keys on retries. The historical seed adds previously checked symbols without sending a backlog. Each directory refresh requires a current identity match. A later agent disclosure can flag an older exchange event and does not prove the agent at debut. Name matches without role evidence remain review-only. Exchange activity without indexed agent evidence, unsupported filings, delayed or missing documents and ticker changes may still need manual review.

A missing primary filename or a fee-exhibit filename in issuer history requires one unambiguous link for the exact form and accession in the SEC filing index. See [AIDX’s registration amendment](https://www.sec.gov/Archives/edgar/data/1139685/000121390026006263/0001213900-26-006263-index.htm) for an example.

The three IPO search families run separately per name. Never add a slash amendment form to a query for originals or prospectuses. A live replay for December 20, 2025 through December 20, 2026 returned only amendments from the combined query even though each result count appeared exact. The collector deduplicates by CIK and accession and confirms each selected primary against issuer history.

Inspect `filings_by_form` in the last receipt, `discovered_by_form` in the health report, and `sec_coverage` in the run packet. The packet includes a separate 14-day B1/B4 check across all issuers. It checks primary documents for missing name hits. These candidates go through the same issuer, role, venue and freshness checks. Form-only results cannot silently lose known recent filings. A document error or a missing previously qualified in-window filing keeps the listing refresh incomplete. Inspect `coverage_errors` and `inventory_error` before retrying. Independently verified IPO cards retain their receipts.

When changing qualification rules, replay affected cached documents through `radar.final_record` before releasing a new seed. The two-year window advances with filing dates. An expired filing can leave the list even if the issuer still trades. The current directory check can also hold a changed symbol, exchange or delisting. Do not use the list as a permanent historical archive.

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

For listing cards, check the exact listing key and stage in market_state.json. For halt or historical volume delivery, reconcile the date key in market_state.json and preserve its halt fingerprints. An uncertain receipt stops all automated delivery. For introductions, use the issuer key in monitor_state.json. Keep the event and attempted timestamp. Search the intended Discord channel for the issuer/ticker around that time. Compare the exact filing accession and card content.

- **Present:** preserve the Discord message ID and resolve the existing event as delivered. Keep that issuer suppressed for future introductions.
- **Absent:** after inspecting the channel, resolve the existing event for retry. The next scan must revalidate freshness and qualification.
- **Still unclear:** keep it uncertain. The monitor will not repeat it automatically.

Use a narrowly reviewed state correction if the deployed revision does not provide a resolution command. Preserve all other records and include the reconciliation evidence in the commit description without webhook credentials. Do not delete the state file, wipe legacy history, or change `uncertain` to `pending` without first checking Discord. The current command help is authoritative about whether a dedicated resolution helper exists.

## Updating and rollback

Run the standard-library tests before applying a change:

```bash
python -m unittest discover -s tests -v
```

Use a preview for new parsing rules and inspect accepted/rejected examples. Run live-source integration through a same-repository pull request. Routine code merges do not request delivery.

To roll back code, restore the previous code while preserving the latest delivery state. Rolling state backward can repeat posts. Do not restore the old broken state-saving workflow as a recovery shortcut.

## Source limits

SEC full-text search is a website-backed endpoint, not a promised stable versioned API. Indexing can lag and unusual prospectus wording can require review. The monitor records missing evidence rather than inventing it. Requests identify the monitor and are paced below the SEC's published maximum. [SEC access guidance](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data)

Daily history comes from the Nasdaq website. The [symbol directory](https://www.nasdaqtrader.com/trader.aspx?id=symboldirdefs) and [halt snapshot](https://www.nasdaqtrader.com/Trader.aspx?id=TradeHaltCodes) are checked again before the volume decision. Absence from a snapshot cannot certify trading. Corporate actions and changed identifiers may compromise comparisons. Check [SEC suspensions](https://www.sec.gov/enforcement-litigation/trading-suspensions) and current issuer filings separately.

The forward table records each qualifying observation once, including events beyond the Discord display cap. A first observation at or after the target session's regular open is late. Missing outcomes stay missing. The table measures daily changes, including available bars with later holds, without assuming an executable trade. Preview changes exist only in the run artifact.
