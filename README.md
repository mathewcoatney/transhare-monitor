# Transhare / VStock — IPO Intelligence

Daily Discord research for **Transhare and VStock**. One card introduces each fresh qualifying IPO. A separate digest covers quiet relative volume with a matching public Form 4 purchase and newly observed halt records.

The collector uses public data and Python. It needs a host with SEC and daily-history access. GitHub Actions validates the result, checks the venue and sends through the existing Discord webhook. No brokerage integration or order routing.

[Last completed day](research/delivery.json) · [Daily runs](../../actions/workflows/monitor.yml) · [TradingView list](research/tradingview-listed.txt) · [Operations](docs/OPERATIONS.md) · [Validation](docs/VALIDATION.md)

## What an alert tells you

Each qualified new issuer receives a compact card with its company and disclosed ticker, exchange, transfer agent, filing date, factual stage, and primary SEC filing link. Price/range, offered shares, underwriter, auditor, counsel, domicile and operating location appear only when the filing provides sufficiently clear evidence. A proposed symbol may not yet be available on TradingView.

| Stage | What it establishes |
| --- | --- |
| **PIPELINE** | An IPO registration was filed. Timing is unconfirmed. |
| **TERMS FILED** | Proposed offering terms are disclosed. Pricing and launch timing remain unconfirmed. |
| **EFFECTIVE** | SEC submissions show an effectiveness notice for the same registration. This does not establish the first trading day. |
| **FINAL PROSPECTUS** | A qualifying IPO final prospectus was filed within the configured freshness window. Live trading has not been independently verified. |

Five amendments no longer mean “pricing soon.” A 424B4 no longer means “live.” Offered shares are not labeled as verified tradable float. Cayman incorporation and China/Hong Kong operations remain separate facts.

Download [the interactive preview](docs/preview.html) to view four fictional filing cards, a volume digest and their payloads. The static images in the docs folder show an earlier release.

## Quiet volume alerts

[Screening rules, delayed filings and historical results](docs/QUIET_VOLUME.md)

A new 3× crossing enters research. The daily Discord volume alert requires a quieter price path, limited share count and turnover, an uneventful baseline and a direct Form 4 purchase dated to the same session. The volume report separates unconfirmed patterns and excluded large moves. A purchase disclosure cannot identify every buyer or establish how much volume came from insiders.

## Following listed IPOs

The rolling universe starts with 730 calendar days of matching SEC final prospectuses. The scanner checks the offering at its filing date, then requires the original ticker, CIK and venue to match current SEC and Nasdaq directories. Keep the [TradingView import](research/tradingview-listed.txt) separate from the proposed-ticker list. The listed file **includes names under review**. Check the run report before using it.

- **NEW 3×** requires volume of at least three times the preceding 20-session mean, after a prior day below its own 3× threshold. Both ratios exclude their scored day. Each window requires 22 uninterrupted, positive-volume sessions since the filing.
- **Continuation** stays in the report. An up day ending in the highest quarter of its range is marked separately. Neither observation forecasts returns.
- **Hold** covers identity failures, financial flags, invalid histories and matched halt records. The digest distinguishes a volatility pause from a regulatory notice. Verify current status at [Nasdaq](https://www.nasdaqtrader.com/Trader.aspx?id=TradeHalts). A scheduled restart cannot confirm trading.
- **Separate** keeps SPACs, units, warrants and similar instruments out of the ordinary-share volume screen. Qualifying SPAC filings can still receive an introduction.
- **Forward research** compares the next regular session's gross open-to-close change for timely events. Late observations, missing data and pending outcomes remain visible. No fill, cost or trading result is inferred.

## What qualifies

The monitor searches SEC full-text filings for Transhare and VStock, then reads the issuer's primary prospectus and submission history. It covers `S-1`, `S-1/A`, `F-1`, `F-1/A` and `424B4`.

A candidate must establish its own initial public offering, a current or appointed target transfer-agent role, and its own proposed or approved NASDAQ/NYSE listing. SPACs are included. Resales, secondary offerings, shelves, already-public issuers, OTC-only names and stale final prospectuses are excluded or held for review. Ambiguous evidence does not produce an alert.

The first scan looks back 45 days to establish context. Later scans overlap the previous seven days and recover missed coverage after an outage. **New introductions require a filing no more than seven calendar days old; final-prospectus introductions require two days or less.** Older research candidates can appear in the scan report without being sent to Discord.

## Daily operation

The daily collector starts at **6:15 a.m. Central**. As soon as its complete scan is published, a verified ready file requests delivery. The **13:17 UTC** schedule checks for a missed delivery. GitHub can delay scheduled jobs. GitHub may disable inactive public-repository schedules after 60 days without repository activity. [GitHub schedule behavior](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

At most **five introductions** are delivered per Eastern calendar day, plus one digest per prior completed session if new observations warrant it. Up to five new halt records and eight new volume events appear in the digest. The full report includes the remainder. Additional queued records are checked again against current evidence before a later delivery. Already-announced CIKs and tickers are suppressed. Later amendments and stages remain in research reports without another routine introduction.

The old `seen_filings.json` seed list is preserved and imported. Do not delete that file or the new `monitor_state.json` to “fix” a quiet channel; that would remove delivery history.

## Scheduled operation

1. The collector publishes a dated JSON snapshot to the data branch, verifies the content, then updates only `research/ready.json` on main. See [handoff and recovery](docs/OPERATIONS.md).
2. Actions reads only the JSON file, verifies its date, session, filing evidence and coverage, and loads its own suppression state. A missing or stale packet stops delivery. GitHub rechecks the venue and halt feed for the volume review.
3. The ready file, fallback schedule and a checked **deliver** manual run share one daily receipt. The first successful run finishes the day. Other code changes and unchecked manual runs only preview the cards.
4. Check `research/delivery.json` for today’s date, the run link and confirmed message counts. **quiet** means both scans completed with no new messages. A missing or older date calls for a check of the Actions log. No Discord health messages are sent.

## Research files from each run

| File | Purpose |
| --- | --- |
| `report.md` | Readable findings, source excerpts, qualification notes and exclusion reasons. |
| `candidates.json` | Structured assessments and attributed facts. |
| `tradingview-watchlist.txt` | Qualified, disclosed symbols in TradingView import format. |
| `discord-preview.json` | Rendered card payloads; these are previews, not delivery receipts. |
| `health.json` | Coverage, errors, counts and run status. |
| `delivery-status.json` | Pending, confirmed, failed, cancelled or uncertain delivery records. |

A successful empty scan can be healthy. “Qualified” in a research export does not by itself mean “sent”; freshness, no-repeat and delivery checks apply separately. The volume review adds volume.md, volume.json, volume-health.json, volume-preview.json, forward.json, tradingview-quiet.txt and tradingview-listed.txt. Local files are written to `output/` by default. GitHub preserves the report and recovery state in a run artifact for 30 days.

## Reliability changes

The old workflow could post to Discord and then fail while saving its history. The new GitHub workflow **commits and pushes delivery intent before posting**, then records a returned Discord message ID before moving to the next message. A failed checkpoint stops outgoing messages.

Discord requests use `wait=true`, so the monitor waits for a saved-message response. If a connection fails after a post might have reached Discord, the record is marked **uncertain** and held for review. It is not blindly resent. The recovery procedure makes this network ambiguity explicit. [Discord webhook execution](https://docs.discord.com/developers/resources/webhook#execute-webhook)

Other changes include full search pagination, archived submission-history checks, exact primary-document isolation, atomic state writes, serialized runs, mention suppression, and separate preview/delivery modes.

## Local review and development

Use Python 3.11 or newer. Runtime and tests use the Python standard library.

```bash
python -m unittest discover -s tests -v
python main.py scan
python scripts/build_preview.py
```

`python main.py scan` previews a scan and does not send Discord messages or advance persistent delivery history. It still needs internet access to public SEC endpoints. The command prints its output location.

The full daily pipeline has three commands. Run the collector without Discord secrets. Only the scheduled workflow needs write permission and the webhook.

~~~bash
python -m ipo_monitor.snapshot collect
python -m ipo_monitor.snapshot preview
python scripts/check_sources.py
~~~

The last command tests source access independently. The delivery command is wired into the workflow. Never commit webhook credentials or private trading notes. This repository and its state files are public.

## Scope

This is a daily snapshot. It cannot establish live execution quality, available float, the completeness of regulatory coverage or manipulation. Prices and filings may be revised. Provider associations alone cannot establish misconduct.

[Requirements and decisions](docs/REQUIREMENTS.md) · [Operations](docs/OPERATIONS.md)
