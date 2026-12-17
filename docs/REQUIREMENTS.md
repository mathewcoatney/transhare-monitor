# Requirements and implementation decisions

This record separates recovered user requirements, behavior already deployed in the repository, and engineering decisions for the rebuild. Conversation recovery provides requirements context; it is not a complete transcript of every Transhare discussion.

## Recovered requirements

| Source / date | Requirement carried forward | Implementation |
| --- | --- | --- |
| Transhare discussion, January 31, 2026 | Free monitoring and automatic Transhare/VStock IPO-related filing notifications. | Public SEC data, Python standard library, existing GitHub Actions and Discord webhook. No paid service added. |
| Bot specification, April 29, 2026 | `S-1`, `F-1`, amendments and `424B4`; NASDAQ/NYSE only; SPACs included; exclude existing public-reporting names. | Supported forms, primary-prospectus qualification, issuer-specific listing evidence and full available submissions history. |
| Bot specification, April 29, 2026 | Initial 45-day backfill, ongoing seven-day discovery, new alerts instead of repeated filings. | Backfill and overlap; persistent accession/issuer records; legacy suppression migration. |
| Complaint, April 29, 2026 | Alerts included names that were not recent/upcoming IPOs. | Explicit own-IPO evidence, resale/secondary/shelf/public-issuer checks and current-filing revalidation. |
| Refinement, May 6, 2026 | Avoid old 424B4, post-IPO amendments and already-trading issuers. | Definite exclusions are rejected; ambiguity is held for review; fresh final-prospectus cutoff. |
| Handoff, May 6, 2026 | Company, ticker, exchange, form/date, transfer agent, amendment count, structural terms and TradingView data. | Discord card, full attributed report and watchlist export. Unknown facts stay unknown. |
| Current request, November 30, 2026 | Review earlier Transhare work and substantially improve the Discord bot, replacing it if warranted. | Rebuilt internals in the established repository and webhook setup. |

The January discussion also mentioned text and email. The later deployed workflow and current request concern Discord. This rebuild preserves that destination; it does not silently add SMS/email services or new credentials.

Related Transhare research in July 2025 emphasized provider and ownership relationships and rejected an artificial score in that research context. This build includes provider facts when the prospectus establishes their role. It adds no predictive or manipulation score and does not claim to reconstruct all beneficial-ownership relationships.

## Existing behavior preserved

The prior implementation intentionally changed the monitor to **once daily** and suppressed repeated ticker/company introductions. The repository's [May 6, 2026 pull request](https://github.com/mathewcoatney/transhare-monitor/pull/1) and commit `8e0894cbd9181d859ff46cc95457a27013e780ea` document that decision.

These deployed choices supersede the older every-two-hour proposal for the rebuild. Daily frequency remains daily; the minute moves from the top of the hour to minute 17. No routine amendment or stage-change message is added for an already-introduced issuer.

The legacy suppressed tickers are retained: `AFA`, `DTDT`, `ELOG`, `GMCG`, `NBRGU`, `NPT`, `SEAH`, `SSEA`, `SSEAR`, `SSEAU`, `YDDL`, `ZGM`.

## Corrections to earlier behavior and assistant proposals

| Earlier behavior / proposal | Problem | Rebuild decision |
| --- | --- | --- |
| Five amendments imply “PRICING SOON.” | Count does not establish launch timing and can include another registration. | Count within the same registration and report descriptively. |
| A 424B4 implies “LIVE / JUST PRICED.” | Form alone does not establish live trading; stale or non-IPO prospectuses can match. | Verify offering type/freshness; label FINAL PROSPECTUS; trading remains unverified. |
| Nasdaq mentioned anywhere confirms the listing. | Risk factors, comparisons or OTC issuer aspirations can contain the word. | Require the issuer's own proposed/approved listing statement. |
| Transfer-agent name anywhere confirms the role. | Exhibits, former agents or unrelated agreements can match. | Isolate the canonical primary prospectus and require a current/appointed role. |
| Cayman language implies China exposure. | Legal domicile and operating location differ. | Report those facts separately. |
| “VIE” substring implies a VIE structure. | Substrings and negated disclosures produce false flags. | Require explicit structural evidence and respect negation. |
| A returned posting function means success. | The old function also returned after missing credentials or errors. | Require a confirmed Discord saved-message ID. |

The original LIVE / IMMINENT / PIPELINE labels are replaced with **PIPELINE / TERMS FILED / EFFECTIVE / FINAL PROSPECTUS**. These are new implementation labels chosen to eliminate unsupported timing claims, not claimed historical wording from the user.

## New engineering defaults

These are reliability/product choices, not historical user quotations.

| Choice | Reason |
| --- | --- |
| New alerts at most seven calendar days old; final prospectuses at most two days old. | Separate broad research backfill from a fresh introduction. |
| At most five confirmed new deliveries per run. | Keep a recovery scan from flooding the channel. |
| CIK identity plus existing ticker suppression. | Preserve no-repeat behavior through ticker changes and legacy records. |
| Preview by default locally, on relevant code pushes and manual workflow runs. | Make manual review possible without posting; scheduled delivery remains automatic. |
| Commit/push intent before posting and receipt afterward. | Preserve the evidence needed to avoid repeats if a runner stops. |
| Hold ambiguous outcomes for reconciliation. | Timeout cannot prove that a message was not posted. |
| Incomplete discovery blocks posting; incomplete issuer evidence blocks that issuer. | Do not infer missing source facts. Other independently verified issuers remain usable, while incomplete runs stay visibly unhealthy. |
| Complete research and delivery artifacts. | Make qualification, exclusion and actual delivery independently inspectable. |

## December 17 follow-up

The daily post-IPO review now covers the prior completed session, a fresh 3× volume cross, an independently refreshed halt check and a prospective next-session benchmark. Live prices and intraday triggers remain outside the daily workflow. The 730-day population is anchored to filing dates. Incomplete coverage can exclude names. A separate data collector prepares a validated public packet for the hosted runner. A failed collection blocks publication.

The report supports further research. It does not claim verified tradable float, live trading status, a return forecast, proof of manipulation or SEC approval of investment merits.

## Primary technical references

- [SEC: EDGAR APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) — public submissions metadata and older history-file lists.
- [SEC: Accessing EDGAR Data](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data) — declared User-Agent, fair access and rate limits.
- [SEC: Full-text search](https://www.sec.gov/edgar/search/) and [search JavaScript](https://www.sec.gov/edgar/search/js/edgar_full_text_search.js) — website-backed EFTS discovery, not a stable versioned API contract.
- [Discord: Execute Webhook](https://docs.discord.com/developers/resources/webhook#execute-webhook) — `wait`, saved-message responses and allowed mentions.
- [Discord: Rate limits](https://docs.discord.com/developers/topics/rate-limits) — rate-limit responses and retry timing.
- [GitHub: Workflow schedules](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule) — default-branch scheduling, delays and public-repository inactivity behavior.

Operational details and reconciliation are documented in [OPERATIONS.md](OPERATIONS.md).
