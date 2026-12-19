# December 19, 2026 recovery checks

The [declared-contact test](https://github.com/mathewcoatney/transhare-monitor/actions/runs/50490588418) verified SEC search, submissions, the primary prospectus and the current listing map from an Ubuntu runner. The [read-only December 18 replay](https://github.com/mathewcoatney/transhare-monitor/actions/runs/50490718109) used the existing December 17 ledger. It found 10 filing matches, assessed 17 issuers including previously tracked companies, queued one introduction and matched 54 company listings. The replay used records available on December 19. It cannot establish when a Friday filing was first indexed.

The [first hosted integration](https://github.com/mathewcoatney/transhare-monitor/actions/runs/50491251428) checked current public filings and Nasdaq data. The recovery suite simulates a missing collection, a delayed weekend start, missing ledgers, changed packet bytes, an expired artifact, ambiguous Discord replies, definite rejection, an interrupted watchlist update, duplicate triggers and a Monday catch-up. These checks never sent a Discord message.

Earlier reports below describe the versions tested at the time.

---

# December 17, 2026 validation

A read-only test used actual SEC discovery, canonical prospectuses, Nasdaq daily bars, listed symbols and the halt feed. These numbers describe that run only. The [hosted integration preview](https://github.com/mathewcoatney/transhare-monitor/actions/runs/50017281381) validated the handoff without webhook credentials.

| Stage | Observed |
| --- | --- |
| November 2 through December 17 | 43 filing matches and 28 assessed issuers |
| Decision | 7 eligible, 12 rejected and 9 held for review |
| Introduction preview | 2 queued, 5 suppressed, zero sent |
| Two-year final prospectuses | 276 records, 81 eligible, 172 rejected and 23 held for review |
| Current venue match | 64 listed instruments, including 54 common-share research symbols |
| December 16 | 39 measured, 2 new volume events and 4 newly observed halt records |

The hosted runner could reach Nasdaq directory and halt data but received HTTP 403 from EDGAR and daily history. This is why the scheduled pipeline separates collection and delivery. Tests cover clock and session checks, legacy state, cold restarts, interrupted delivery, exact thresholds, partial history, stale halt notices and next-session outcomes. Paper outcomes are a separate research exercise. A preview is never evidence of a received post.

---

# Validation — November 30, 2026

## Code and regression checks

The rebuild passed **122 standard-library regression tests** locally and in GitHub Actions on **Python 3.11 and Python 3.13**. The checks cover actual prospectus wording recovered during validation, IPO/resale/public-company distinctions, conditional listing language, provider-role boundaries, pagination, legacy state migration, failed and uncertain delivery, rate-limit recovery, and concurrent state edits.

The persistence tests use real temporary Git repositories. They reproduce dirty-state checkpointing, confirm a committed state reaches the remote before subsequent work, and reject an unexpected remote ledger change instead of silently merging stale delivery decisions.

[Verified code checks](https://github.com/mathewcoatney/transhare-monitor/actions/runs/46529305070)

## Live SEC preview

The final read-only scan covered **October 16–November 30, 2026** and completed at **22:43 UTC on November 30**. It made 62 paced SEC requests, using the official search, submissions and archive endpoints.

| Result | Count |
| --- | ---: |
| Unique filing matches | 53 |
| Issuers assessed | 32 |
| Qualified research candidates | 12 |
| Excluded candidates | 13 |
| Held for review | 7 |
| Fresh, unsuppressed introductions in the preview queue | 3 |
| Older qualified candidates suppressed from introductions | 9 |
| SEC processing errors | 0 |
| Discord messages sent during this validation | 0 |

Research qualification and dispatch eligibility are distinct: the 45-day backfill can contain a valid IPO prospectus that is too old for a new alert. Every delivery revalidates current source evidence and history.

The extra spaced **V Stock** discovery alias found additional filings beyond the initial Transhare/VStock-only pass. Exhibit-only amendments remained review items rather than silently borrowing old terms. An issuer that had not selected between NASDAQ and NYSE retained that ambiguity and was omitted from exchange-specific TradingView export.

## Live wording regressions caught and corrected

- “Applied to have our shares listed” is a proposed listing, not actual trading.
- “If” or “assuming” shares become listed does not establish current trading.
- A direct listing/resale cannot qualify merely because the document discusses IPOs.
- An exhibit-only amendment does not provide a current prospectus cover.
- A U.S. counsel extraction cannot cross a sentence and attach the name of Singapore counsel or the underwriter's lawyer.
- A disclosed offer share count is not a verified tradable float.

## Presentation verification

GitHub's Chrome renderer generated [desktop](preview-desktop.png) and [mobile](preview-mobile.png) captures from the self-contained [experience preview](preview.html). Both captures were visually inspected. They show clearly labeled fictional examples rendered from the real webhook payloads; they are not screenshots of messages sent to Discord.

## Delivery verification boundary

Delivery behavior was exercised with controlled transports and durable-checkpoint tests. The GitHub rollout preview performs an additional read-only webhook identity/access check and records `webhook_ready` in its run report. That check does not post a test message. A confirmed live message can only be claimed after the outbox records Discord's returned message ID.

The existing schedule was observed as disabled for inactivity before the rebuild. Its status must be checked after rollout; a green branch test alone is not evidence that a daily schedule is active.
