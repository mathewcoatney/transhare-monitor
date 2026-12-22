# Transhare / VStock — IPO Intelligence

Weekday Discord alerts for **Transhare and VStock**. Each qualifying IPO receives one introduction. The monitor separately follows direct listings, OTC uplistings and other exchange registrations, including late transfer-agent disclosures. New Nasdaq halt records for matched listings can receive a separate notice. The [TradingView company list](research/tradingview-listed.txt) is refreshed directly from verified filings and listings.

The scheduled workflow uses public SEC and Nasdaq data and the existing Discord webhook. It has no price-history, volume-scanning or brokerage dependency. A dated owner request can start it early. GitHub also starts independent recovery attempts.

[Last completed day](research/delivery.json) · [Daily runs](../../actions/workflows/monitor.yml) · [TradingView list](research/tradingview-listed.txt) · [Operations](docs/OPERATIONS.md) · [Validation](docs/VALIDATION.md)

## Intraday filings

[Latest filing checkpoint](research/intraday.json) · [Intraday checks](../../actions/workflows/intraday.yml)

On weekdays, GitHub schedules a check every five minutes from **5:02 a.m. through 9:57 p.m. Central**. The bot searches SEC full text across all forms and indexed attachments, including amendments and filings outside the IPO list. It also checks 8-A12B, 10-12B and CERT against earlier agent mentions for the same issuer. Cards link to the filing and distinguish a text match from a historical association. Neither establishes a current transfer-agent appointment.

A new accession can trigger one post regardless of how many documents or names matched. A new amendment has its own accession. When the daily review has more information on the same filing it updates the existing card in place. The five-introduction limit belongs only to the daily IPO review. A quiet intraday check makes no Discord call. Check the Actions log for individual scans. Quiet runs checkpoint coverage periodically to reduce repository writes.

This is scheduled polling of the public index. [EDGAR dissemination](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data), search indexing and [GitHub scheduling](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule) can delay detection. The next run covers the previous seven days plus any gap since the last complete search, bounded by the launch date.

## What an alert tells you

Each qualified new issuer receives a compact card with its company and disclosed ticker, exchange, transfer agent, filing date, factual stage, and primary SEC filing link. Price/range, offered shares, underwriter, auditor, counsel, domicile and operating location appear only when the filing provides sufficiently clear evidence. A proposed symbol may not yet be available on TradingView.

| Stage | What it establishes |
| --- | --- |
| **PIPELINE** | An IPO registration was filed. Timing is unconfirmed. |
| **TERMS FILED** | Proposed offering terms are disclosed. Pricing and launch timing remain unconfirmed. |
| **EFFECTIVE** | SEC submissions show an effectiveness notice for the same registration. This does not establish the first trading day. |
| **FINAL PROSPECTUS** | A qualifying IPO final prospectus was filed within the configured freshness window. Live trading has not been independently verified. |

Five amendments no longer mean “pricing soon.” A final prospectus does not prove live trading. Offered shares are not labeled as verified tradable float. Cayman incorporation and China/Hong Kong operations remain separate facts.

## Exchange alerts

The monitor checks exchange certificates and registrations across issuers, then looks for earlier VStock and Transhare evidence. It also starts from newly indexed agent disclosures and looks back for exchange activity. Earlier IPO alerts do not permanently silence later exchange moves.

| Discord label | Evidence |
| --- | --- |
| **Role to verify** | A filing names the agent. The common-share transfer role needs review. |
| **On watch** | The filing supports the transfer role. The listing, symbol or venue remains unconfirmed. |
| **Listing matched** | An exchange registration or certificate and a supported transfer role match one common-share symbol in SEC and exchange directory records. Check trading and halt status separately. |

A later disclosure does not establish who handled the shares at the debut. The card links to the filing dates and flags that timing. One card per stage and exchange event can progress from review to a match. Existing [historical entries](research/listing-history.json) are for chart coverage only.

## Following listed companies

The rolling list combines 730 days of IPO finals with separately matched exchange events. For each qualified final, the issuer identifier, original ticker and exchange must match current SEC and Nasdaq records. The list can include names under review or subject to a halt. Check current status at [Nasdaq](https://www.nasdaqtrader.com/Trader.aspx?id=TradeHalts). A scheduled resumption does not establish that trading restarted.

Keep proposed symbols separate from verified listings. The common-share list excludes SPACs, units, warrants and similar instruments. Qualifying SPAC filings can still receive an introduction. Earlier [volume research](docs/QUIET_VOLUME.md) and the [historical preview](docs/preview.html) remain available for offline reference only.

## What qualifies

The monitor searches SEC full-text filings for Transhare and VStock, then reads the issuer's primary prospectus and submission history. It checks registrations (`S-1`, `F-1`), amendments (`S-1/A`, `F-1/A`) and prospectuses (`424B1`, `424B3`, `424B4`) in independent queries. SEC full-text search can silently return only amendments when these families are combined. Duplicate filings across results count once. The weekday collector also checks the last 14 calendar days of B1/B4 filings across all issuers for transfer-agent names missing from keyword results.

An IPO introduction must establish the issuer’s own initial or first listed public offering, a current or appointed target transfer-agent role, and its own proposed or approved NASDAQ/NYSE listing. SPACs are included. Resales, secondary offerings, shelves, already-public issuers, OTC-only names and stale final prospectuses are excluded or held for review. A previously reporting issuer requires explicit first-market evidence in a final prospectus. Ambiguous IPO evidence does not produce an IPO introduction. The listed research file includes verified first listed offerings, identified separately in the filing record. Direct listings, OTC intentions and uplistings are distinct from these primary offerings.

The first scan looks back 45 days to establish context. Later scans overlap the previous seven days and recover missed coverage after an outage. Introductions require a filing no more than seven calendar days old. A final prospectus must also be within two weekdays, so a Friday filing can be reviewed on Monday. Older research candidates can appear in the scan report without being sent to Discord.

## Daily operation

All times are US Central, Monday through Friday. The owner automation checks at **6:15 a.m.** and **8:15 a.m.** It can request one fresh run per date by updating only `research/ready.json`. The GitHub schedule independently checks at **6:23, 7:17, 8:43 and 11:37 a.m.** [GitHub can delay scheduled starts](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule). These times are opportunities to finish a single batch.

1. Check the receipt and saved message history first. The daily receipt ends only the daily research run. The intraday index continues independently.
2. A read-only job retrieves SEC filings, primary documents and issuer histories. It packages the results for this run. No previous data branch, chat terminal or quote API is required.
3. The sender checks the date, input revision, run, attempt, checksum, coverage window, evidence and Discord destination. Each IPO has a durable intent and a verified receipt. The limit is five IPO introductions per day. Exchange alerts have separate receipts and do not count against that limit. Remaining candidates need fresh verification on the next run.
4. The watchlist, new halt notices and exchange cards are processed after IPO delivery. A feed outage can leave the run incomplete while preserving delivered cards. A fresh retry checks receipts before posting.
5. Open [delivery.json](research/delivery.json). A current **confirmed** record counts acknowledged messages. A current **quiet** record means the daily checks completed without new daily posts. Existing messages enriched in place are counted separately. An older date means completion is unverified. Check [operations and recovery](docs/OPERATIONS.md).

## Research files from each run

| File | Purpose |
| --- | --- |
| `report.md` | Readable findings, source excerpts, qualification notes and exclusion reasons. |
| `candidates.json` | Structured assessments and attributed facts. |
| `tradingview-watchlist.txt` | Qualified, disclosed symbols in TradingView import format. |
| `discord-preview.json` | Rendered card payloads; these are previews, not delivery receipts. |
| `health.json` | Coverage, errors, counts and run status. |
| `delivery-status.json` | Pending, confirmed, failed, cancelled or uncertain delivery records. |
| `tradingview-listed.txt` | Listed companies matched against both directories. |
| `listings.json` | Listing checks, instrument types and any matched halt records. |

The workflow preserves reports and recovery state in a run artifact for 30 days. Reports and proposed tickers can include issuers that were already announced.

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

For a current source check from a full clone with internet access, run `python -m ipo_monitor.weekday integration` without any webhook configured. Pull-request checks also verify the transfer of the artifact between isolated jobs. Never commit webhook credentials or private trading notes. This repository and its state files are public.

## Scope

This is a daily snapshot. It cannot establish live execution quality, available float, the completeness of regulatory coverage or manipulation. Prices and filings may be revised. Provider associations alone cannot establish misconduct.

[Requirements and decisions](docs/REQUIREMENTS.md) · [Operations](docs/OPERATIONS.md)
