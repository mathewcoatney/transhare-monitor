# Transhare / VStock — IPO Intelligence

A focused Discord feed for **fresh Transhare and VStock IPO filings**, with clear offering details and a direct trail back to the SEC prospectus.

The monitor uses the existing Discord webhook and GitHub repository. It runs once daily and preserves the **no repeated ticker introductions** behavior. It needs no paid data service, AI subscription, Discord bot token, or always-on server.

## What an alert tells you

Each qualified new issuer receives a compact card with its company and disclosed ticker, exchange, transfer agent, filing date, factual stage, and primary SEC filing link. Price/range, offered shares, underwriter, auditor, counsel, domicile and operating location appear only when the filing provides sufficiently clear evidence. A proposed symbol may not yet be available on TradingView.

| Stage | What it establishes |
| --- | --- |
| **PIPELINE** | An IPO registration was filed. Timing is unconfirmed. |
| **TERMS FILED** | Proposed offering terms are disclosed. Pricing and launch timing remain unconfirmed. |
| **EFFECTIVE** | SEC submissions show an effectiveness notice for the same registration. This does not establish the first trading day. |
| **FINAL PROSPECTUS** | A qualifying IPO final prospectus was filed within the configured freshness window. Live trading has not been independently verified. |

Five amendments no longer mean “pricing soon.” A 424B4 no longer means “live.” Offered shares are not labeled as verified tradable float. Cayman incorporation and China/Hong Kong operations remain separate facts.

**[Open the experience preview](docs/preview.html)** by downloading the HTML file and opening it in a browser. It contains four fictional example cards and their exact webhook payloads. GitHub's source view does not execute HTML.

![Desktop experience preview using clearly labeled fictional filing data](docs/preview-desktop.png)

[Mobile preview](docs/preview-mobile.png) · The preview shows the actual alert payloads in a browser-rendered layout. Discord controls its own fonts and spacing.

## What qualifies

The monitor searches SEC full-text filings for Transhare and VStock, then reads the issuer's primary prospectus and submission history. It covers `S-1`, `S-1/A`, `F-1`, `F-1/A` and `424B4`.

A candidate must establish its own initial public offering, a current or appointed target transfer-agent role, and its own proposed or approved NASDAQ/NYSE listing. SPACs are included. Resales, secondary offerings, shelves, already-public issuers, OTC-only names and stale final prospectuses are excluded or held for review. Ambiguous evidence does not produce an alert.

The first scan looks back 45 days to establish context. Later scans overlap the previous seven days and recover missed coverage after an outage. **New introductions require a filing no more than seven calendar days old; final-prospectus introductions require two days or less.** Older research candidates can appear in the scan report without being sent to Discord.

## Daily operation

The workflow is scheduled for **13:17 UTC each day — 7:17 a.m. CST / 8:17 a.m. CDT**. GitHub schedules are best effort and can start late; this is a daily filing monitor. GitHub may disable inactive public-repository schedules after 60 days without repository activity. [GitHub schedule behavior](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

At most **five new alerts** are delivered in one run. Additional queued records are checked again against current evidence before a later delivery. Already-announced CIKs and tickers are suppressed. Later amendments and stages remain in research reports without another routine introduction.

The old `seen_filings.json` seed list is preserved and imported. Do not delete that file or the new `monitor_state.json` to “fix” a quiet channel; that would remove delivery history.

## Using the existing setup

1. In this repository, open **Actions → Transhare IPO Intelligence**. If GitHub shows **Enable workflow**, enable it.
2. The existing repository secret **`DISCORD_WEBHOOK_URL`** continues to select the Discord channel. No new Discord application is required.
3. Set the repository variable **`SEC_USER_AGENT`** to a monitor name and contact email if the existing configured contact needs changing. The SEC requests an identifying User-Agent. [SEC fair-access guidance](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data)
4. Choose **Run workflow** for an immediate check. Leave **deliver** unchecked for a preview. Check it when you intend to send qualified new alerts to the configured channel.
5. Open the finished run's summary or download its artifact to inspect the research, watchlist and delivery results.

Scheduled runs deliver automatically. A push that changes the monitor code or its workflow on `main` runs a preview. The manual workflow also defaults to preview. A code update does not itself send new Discord introductions.

GitHub previews also check the webhook's identity and access using a read-only request. This verifies the existing connection without sending a test message; `health.json` records `webhook_ready`.

If a run is red, open its summary. Missing credentials, incomplete SEC data, unsuccessful state persistence and ambiguous deliveries are visible failures. Incomplete discovery blocks delivery. An issuer-specific source failure blocks that issuer while independently verified issuers can still qualify; the run remains unhealthy and does not advance its coverage cursor. See **[Operations and recovery](docs/OPERATIONS.md)**.

## Research files from each run

| File | Purpose |
| --- | --- |
| `report.md` | Readable findings, source excerpts, qualification notes and exclusion reasons. |
| `candidates.json` | Structured assessments and attributed facts. |
| `tradingview-watchlist.txt` | Qualified, disclosed symbols in TradingView import format. |
| `discord-preview.json` | Rendered card payloads; these are previews, not delivery receipts. |
| `health.json` | Coverage, errors, counts and run status. |
| `delivery-status.json` | Pending, confirmed, failed, cancelled or uncertain delivery records. |

A successful empty scan can be healthy. “Qualified” in a research export does not by itself mean “sent”; freshness, no-repeat and delivery checks apply separately. Local files are written to `output/` by default. GitHub preserves the report and recovery state in a run artifact for 30 days.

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

For live delivery with GitHub-backed history, set the webhook environment variable and use an authorized checkout on `main`:

```bash
python main.py scan --deliver --git-checkpoint
```

The GitHub workflow supplies that setup and requires the checkpoint. Local `--deliver` without a Git checkpoint is intended only for a host with durable local state; use the documented checkpoint command when working with this repository. Keep webhook URLs in GitHub Secrets or the process environment, never in committed files.

## Scope

This build provides SEC filing intelligence. It does not claim live prices, 3× relative-volume alerts, real-time trading status, verified public float, suspension/halts surveillance, ownership-network adjudication or a predictive trade score. Those require additional data and separately defined behavior. A recurring transfer agent or service provider is a research fact, not proof of manipulation.

See **[Requirements and decisions](docs/REQUIREMENTS.md)** for the recovered requirements and design choices, and **[Operations](docs/OPERATIONS.md)** for state, delivery recovery and schedule details.
