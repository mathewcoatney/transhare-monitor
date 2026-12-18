# Quiet volume and disclosed purchases

An elevated share count can come from many kinds of activity. Daily bars cannot identify buyers, establish intent, prove coordinated trading, or tell us who saw a scanner. A Form 4 can establish that a reporting person disclosed a particular transaction. It cannot assign the session's volume to that transaction.

## Seven checks in order

| Check | What goes forward |
| --- | --- |
| 1. Instrument and data | Original ordinary share, CIK, symbol and exchange match. Require 26 consecutive positive-volume sessions at or after the IPO filing. Regulatory holds and unresolved halt coverage block an event. |
| 2. Relative volume | Divide the event's shares by the mean of its preceding 20 sessions. Require at least 3× and strictly below 10×. The event is excluded from its own denominator. |
| 3. Size and liquidity | Under 1 million shares, with closing price × volume from $100,000 inclusive to $5 million exclusive. This proxy cannot measure the spread or actual traded value. |
| 4. Price action | The absolute opening gap and absolute close change each stay within 5% of the prior close. Intraday range must be positive and at most 10% of that close. Both extremes must stay within 10% of it. |
| 5. Recent activity | Each previous five sessions stayed under its own 3× threshold and below 1 million shares. The prior five-session price change stayed within ±10%. A single close-to-close swing of 40% or more inside the 25-session baseline blocks the event. This cannot confirm or rule out a split. |
| 6. Public disclosure | Match the issuer and ticker to original Form 4 XML. Require one direct, non-derivative common or ordinary share purchase, Table I, code P, acquisition, positive shares and price, no equity swap, exact event date. The filing must be public at the collection cutoff. Show a single qualifying row, never aggregate joint owners. |
| 7. Delivery and audit | Use saved receipts and recheck the live listing directory and halt feed. Suppress the volume signal at or after the next regular open for the latest reviewed session. Independent halt notices and IPO filing messages keep their own rules. |

These are initial research limits, selected to remove visible expansion. They are not an optimized trading strategy. Prices are assessed from completed daily bars. The following day's live opening gap, intraday volume, spread, news, tradable float and dilution still require independent checks. The scanner does not trade or issue an automatic exit on a large print.

## Delayed filings

The collector examines the prior completed session and the two immediately preceding sessions. For an older qualifying event it checks subsequent sessions for new large prints, repeat 3× volume, price expansion and cumulative close movement beyond ±5%. It shows the event date and filing date separately. A newly disclosed purchase can appear on a later review even if the latest day has ordinary volume. Once a match is delivered, the issuer, event date and route are suppressed together. A disclosure known after an observation was recorded never changes that observation's original classification.

A reporting person generally has two business days to file, and a missing form leaves ownership unconfirmed. The SEC defines P to include both open-market and private purchases. A private purchase may have contributed nothing to exchange volume. Class designations, filing delays, amendments, indirect holdings, exemptions and data availability limit coverage. The monitor treats an applicable amendment or retrieval failure conservatively. See the [Form 4 instructions](https://www.sec.gov/files/form4.pdf), [investor bulletin](https://www.investor.gov/introduction-investing/general-resources/news-alerts/alerts-bulletins/investor-bulletins-69) and [foreign issuer guidance](https://www.sec.gov/about/divisions-offices/division-corporation-finance/holding-foreign-insiders-accountable-act-section-16a-reporting-requirements).

## What to inspect

- The default Discord digest requires both the quiet pattern and a qualifying purchase. A healthy day with no match can produce no volume post. The report still covers the broad 3× screen, including the reasons a candidate was excluded.
- Open the completed run's **volume.md** summary and **volume.json** artifact for dates, exclusion reasons, disclosure status and matching SEC links. **tradingview-quiet.txt** contains the latest session's research symbols including unconfirmed patterns. It can be empty. It excludes subsequent follow-up days.
- The review uses integer multiples scaled by 10,000, outward-rounded price changes in basis points, and floor-rounded thousands of shares and whole dollars. It carries derived statistics and citations without per-trade or historical quote files. Legacy packets lacking these measurements cannot produce an early volume signal.
- **forward.json** tracks the next regular session's gross open-to-close change. A delayed disclosure gets a separate record on the date it was observable. Late observations stay late. Missing data stays missing. The old close-position categories overlap the newer groups and must not be added to them.
- Evaluate the new rules prospectively against all broad crossings. Preserve failed and missing observations. Record actual spreads and slippage separately. Review false positives and misses before changing thresholds. The absence of events is a valid finding.

## Historical check through December 16, 2026

Across 54 currently matched symbols, a retrospective replay found 899 first 3× crossings. Only 23 from 17 issuers met the price and size rules. Of 22 with a usable path, 6 finished above the next open on day one and 8 did so by the fifth close. Median changes were −0.88% and −1.17% before costs. The screen reduced visible spikes without establishing positive expected returns. These numbers concern the market pattern alone.

SEC submission checks for the 23 dates found no Form 4 or amendment in the tested windows. The strict purchase-confirmed group therefore has no return estimate. Historical venue eligibility and halts were unavailable. Current listing selection, overlapping observations and small samples limit comparisons. No number represents fills or realized profits.
