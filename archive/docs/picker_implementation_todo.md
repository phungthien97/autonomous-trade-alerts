# Picker Improvement TODO Checklist

Status: **Complete — sections 1–18 implemented and verified.**

Source documents:

- [Product plan](../../docs/picker_improvements_plan.md)
- [Implementation promptbook](picker_implementation_promptbook.md)

## Working rules

- [ ] Work one numbered section at a time. Do not begin a dependent section until
  the previous section's focused tests and full test suite pass.
- [ ] Preserve whole shares, RTH-only orders, never-borrow protection, idempotency,
  and safe broker fakes throughout the work.
- [ ] Add/adjust tests before changing live behavior.
- [ ] Keep all state, orders, reports, queues, and history scoped to an immutable
  IBKR account ID. Never use an alias as an identifier.
- [ ] Do not make live IBKR/Gateway changes while developing or testing this work.
- [ ] Record the test command and result in the PR/commit for every completed
  section.

## 1. Baseline characterization

- [x] Inspect the current picker, worker, broker adapter, state, scheduler, and
  dashboard code paths.
- [x] Add characterization tests for whole-share sizing.
- [x] Add characterization tests for never-borrow behavior.
- [x] Add characterization tests for RTH-only queuing.
- [x] Add characterization tests for order idempotency.
- [x] Add characterization tests for current one-week optimization and one-month
  score windows.
- [x] Add characterization tests for pending-selection Monday application.
- [x] Add/reuse safe fake broker, fake clock, and fake email seams.
- [x] Document the supported testing/runtime seams for future implementers.
- [x] Run focused tests. (`31 passed`)
- [x] Run the full test suite. (`283 passed`)

## 2. Account registry and account-scoped state

- [x] Add a versioned bot-account registry keyed by IBKR account ID.
- [x] Store Account Alias only as display data.
- [x] Store per-account USD budget, stock source, and setup status.
- [x] Derive account-scoped paths for live state, picker state, queues, pending
  selection, reports, audit data, risk data, and Decision History.
- [x] Prevent account IDs or aliases from creating unsafe filesystem paths.
- [x] Add atomic registry/state writes.
- [x] Add an idempotent legacy single-account migration requiring an explicit
  account ID.
- [x] Ensure failed migration leaves original legacy state intact.
- [x] Make the dashboard/status loader show a useful empty-registry state.
- [x] Make a migrated single-account setup visible through the dashboard/status
  path.
- [x] Test serialization, validation, path isolation, atomic writes, migration,
  rollback safety, and dashboard/status behavior.
- [x] Run focused tests and the full suite. (`18` focused, `292` total passed)

## 3. Broker account scoping

- [x] Add an explicit account ID parameter to broker balance reads.
- [x] Add an explicit account ID parameter to position reads.
- [x] Add an explicit account ID parameter to open-order reads.
- [x] Add an explicit account ID parameter to order placement and cancellation.
- [x] Reject requests for account IDs not managed by the connected Gateway.
- [x] Ensure all submitted orders include the selected IBKR account ID.
- [x] Ensure positions and orders from another account cannot enter this account's
  state.
- [x] Add an account-runner result model so one account's failure does not crash
  processing for other accounts.
- [x] Adapt the legacy single-account worker entry point through the new runner.
- [x] Test mixed-account positions, orders, wrong-account rejection, tagged
  orders, and isolated failures.
- [x] Run focused tests and the full suite. (`31` focused, `297` total passed)

## 4. Add Bot Account workflow

- [x] Add read-only discovery of Gateway-managed accounts.
- [x] Display broker Account Alias plus account ID, for example `TFSA Bot
  (U1234567)`.
- [x] Keep discovered accounts inactive until the user explicitly adds them.
- [x] Add an **Add Bot Account** setup action in the All Accounts area.
- [x] Require explicit user confirmation that the account is dedicated to the
  bot.
- [x] Require USD budget and stock-source selection during setup.
- [x] Reject setup if any stock/ETF position already exists.
- [x] Reject setup if any open order already exists.
- [x] Report blocking symbols and orders clearly.
- [x] Reject a saved budget larger than actual available USD bot money.
- [x] Report the exact additional USD the user must convert.
- [x] Create account-scoped state only after all setup checks pass.
- [x] Test all accept/reject paths and multi-account isolation.
- [x] Run focused tests and the full suite. (`36` focused, `303` total passed)

## 5. USD hard-budget accounting

- [x] Make USD the only budget, allocation, simulation, and US-stock order
  currency.
- [x] Keep dashboard currency selection display-only.
- [x] Never submit an automatic CAD-to-USD conversion order.
- [x] Define available bot money as assigned USD cash plus current USD bot-holding
  value.
- [x] Define effective deployment budget as the lower of configured budget and
  available bot money.
- [x] Track profit above the configured cap as unallocated bot cash.
- [x] Prevent unallocated profit from creating new trading capacity.
- [x] Allow a user budget increase to use already-unallocated bot profit.
- [x] Ensure losses reduce effective deployment budget without borrowing.
- [x] Do not routinely sell positions merely because market movement changes the
  effective budget.
- [x] Wire effective budget into sizing, reconciliation, and account status.
- [x] Test gains, losses, cap enforcement, budget increases, USD validation, and
  never-borrow behavior.
- [x] Run focused tests and the full suite. (`36` focused, `306` total passed)

## 6. Base sleeves and shared extra-share pool

- [x] Add a separate persisted base sleeve for each active symbol.
- [x] Add a persisted shared extra-share cash pool for each account.
- [x] Track base and extra share quantities separately.
- [x] Calculate equal base slices from effective deployment budget.
- [x] Apply whole-share and estimated-fee rules to base purchases.
- [x] Require each selected symbol to receive at least one base share where the
  plan requires it.
- [x] Keep whole-share remainder in the shared extra pool.
- [x] On a qualifying bounce signal, scan priority order for an affordable extra
  share.
- [x] Skip a higher-priority symbol without a valid bounce signal.
- [x] Resolve simultaneous signals in priority order.
- [x] On normal sell, attribute after-fee proceeds between base and extra shares.
- [x] Return base proceeds to that symbol's reserved base sleeve.
- [x] Return extra-share proceeds to the shared extra pool.
- [x] Enforce the hard budget cap on all returned deployable cash.
- [x] Expose allocation state in account status so it is not orphaned code.
- [x] Test rounding, fees, priority, simultaneous signals, cap behavior, and
  proceeds attribution.
- [x] Run focused tests and the full suite. (`29` focused, `313` total passed)

## 7. Replace SMA20 first-buy behavior

- [x] Remove SMA20/`awaiting_first_buy` from the active live trading path.
  Persist `entry_pending`; accept the old saved field only while reading older
  state files, then write the new field on the next save.
- [x] Remove obsolete SMA20 state/status reasons and tests.
- [x] For added symbols, use 20 completed regular-market hourly closes passed by the existing hourly data feed.
- [x] Seed new-symbol trough with the lowest of those 20 closes.
- [x] Block new-symbol entry while the complete 20-hour history is unavailable.
- [x] Retry missing entry history on the normal five-minute worker cycle.
- [x] Permit immediate new-symbol buy if current price is already above the
  seed-low bounce threshold.
- [x] For retained underweight base sleeves, start a fresh trough at the list,
  priority, or budget-change price.
- [x] Do not use the 20-hour seed for retained-stock base top-ups.
- [x] Preserve ordinary peak/trough sell behavior.
- [x] Test incomplete bars, immediate entry, falling price behavior, retained
  top-ups, and ordinary sells.
- [x] Run focused tests and the full suite. (21 focused, 316 total passed)

## 8. Soft list changes and live rebalance application

- [x] Replace hard rotation with an account-scoped soft-change planner.
- [x] Treat list membership changes as allocation changes.
- [x] Treat priority-order changes as allocation changes.
- [x] Treat confirmed budget changes as allocation changes.
- [x] Do not rebalance for a settings-only weekly refresh.
- [x] Sell removed symbols at the next RTH session even without a normal sell
  signal.
- [x] Keep shared symbols in place and update their settings.
- [x] Sell retained whole shares above their new base position.
- [x] Top up underweight retained base sleeves only after their fresh bounce.
- [x] Apply added-symbol 20-hour seeded entry behavior.
- [x] Never flatten shared symbols simply because a picker result changed.
- [x] Retry rejected required sells every five minutes until filled.
- [x] Retry only remaining shares after a partial required sell.
- [x] Block related buys until required sells complete.
- [x] Never sell an already-purchased extra share only because a higher-priority
  symbol later signals.
- [x] Preserve idempotency, RTH-only orders, never-borrow, and account isolation.
- [x] Test added/kept/removed symbols, rank-only changes, budget reduction,
  partial fills, rejected sells, and blocked dependent buys.
- [x] Run focused tests and the full suite. (53 focused, 330 total passed)

## 9. Realistic simulation engine

- [x] Replace fractional picker simulation with whole-share simulation.
- [x] Apply the configured IBKR fee schedule to simulated buys and sells.
- [x] Apply one combined slippage assumption to simulated buys and sells.
- [x] Enforce hard USD deployment cap and no borrowing in simulation.
- [x] Park realized simulation gains above the cap.
- [x] Reduce simulation trading capacity after losses.
- [x] Seed every optimization and score period from 20 prior RTH hourly closes.
- [x] Use only regular-market hourly prices in simulations.
- [x] Preserve buy-and-hold as a report comparison, not an automatic eligibility
  gate.
- [x] Return traces containing simulated orders, fees, slippage, parked profit,
  cash, shares, and reasons.
- [x] Wire production picker scoring through this engine.
- [x] Test hand-calculated whole-share, fee, slippage, seed, gain-cap, loss, and
  deterministic-result cases.
- [x] Run focused tests and the full suite. (44 focused, 339 total passed)

## 10. Six-month automatic picker rules

- [x] Evaluate six consecutive score months per S&P 500 candidate.
- [x] Include the current calendar month through Saturday in the newest test.
- [x] Use the immediately preceding calendar week for each month's optimization.
- [x] Require reliable data for all six tests.
- [x] Use effective deployment budget divided by five for every automatic
  candidate simulation.
- [x] Skip candidates unable to buy one whole share after costs from that amount.
- [x] Require at least four profitable after-fee months.
- [x] Require positive compounded after-fee six-month return.
- [x] Require positive latest-month result.
- [x] Rank by compounded return.
- [x] Break exact ties by profitable-month count.
- [x] Break remaining exact ties by higher market capitalization.
- [x] Break final ties alphabetically by ticker.
- [x] Do not use sector, correlation, earnings, drawdown, or single-loss filters.
- [x] Do not re-optimize selected automatic settings after allocation priority is
  known.
- [x] Add skipped reasons and selection results to the ranking report.
- [x] Test all gates, tie-breakers, current-month handling, and deterministic
  selection.
- [x] Run focused tests and the full suite. (32 focused, 348 total passed)

## 11. Weekly automatic orchestration and VOO fallback

- [x] Remove the biweekly picker skip.
- [x] Run automatic research every Saturday for each configured account.
- [x] Continue automatic research in Manual mode as review-only output.
- [x] Use account-specific state and effective budget for every account run.
- [x] Reuse market data safely without sharing account state.
- [x] Trade only one to four passing symbols when fewer than five qualify.
- [x] Use full effective deployment budget for one passing symbol.
- [x] Do not add VOO merely to fill unused slots.
- [x] When no ordinary symbol qualifies, evaluate VOO fallback settings.
- [x] Keep prior automatic configuration if VOO lacks usable settings by Monday
  9:00 AM Eastern.
- [x] Retry existing-account weekly research every 15 minutes through Monday
  9:00 AM Eastern.
- [x] Keep last valid existing-account configuration after that cutoff.
- [x] Keep a brand-new account inactive and retry every 15 minutes with no cutoff
  until a valid initial result exists.
- [x] Queue valid automatic changes for Monday 9:30 AM Eastern soft application.
- [x] Test weekly timing, account isolation, VOO fallback, both retry policies,
  and single-account failure isolation.
- [x] Update timer/service/CLI entry points.
- [x] Run focused tests and the full suite. (19 focused, 357 total passed)

## 12. Manual-list validation and priority UI

- [x] Permit one to five valid broker-supported US-listed stocks or ETFs.
- [x] Permit manual symbols outside the S&P 500.
- [x] Add broker-backed symbol search showing ticker, full name, and exchange.
- [x] Normalize symbols and reject duplicate/unsupported selections.
- [x] Reject the entire list if any selected symbol is invalid.
- [x] Reject the entire list if any selected symbol cannot receive one base share
  after fees.
- [x] Never silently drop a bad manual symbol.
- [x] Add visible numeric priorities and drag-and-drop ordering.
- [x] Make first manual-list symbol highest priority.
- [x] Treat reorder-only changes as allocation-priority changes without immediate
  settings re-simulation.
- [x] Cancel that account's pending automatic change only after a valid confirmed
  manual save.
- [x] Test search, validation, ETFs, outside-S&P symbols, rejection, reorder-only
  behavior, and account isolation.
- [x] Run focused tests and the full suite. (28 focused, 369 total passed)

## 13. Manual settings and combined simulation

- [x] Optimize each manual symbol's buy/sell settings separately on its prior
  week using its base slice.
- [x] Use the realistic simulation engine for that optimization.
- [x] Score latest-month manual behavior as one combined portfolio simulation.
- [x] Model separate base sleeves and one shared extra pool.
- [x] Model priority allocation for extra shares.
- [x] Model same-hour signal resolution in priority order.
- [x] Enforce the same hard USD cap in the combined manual simulation.
- [x] Show read-only per-symbol settings and combined portfolio result.
- [x] Permit manual lists with negative combined result.
- [x] Preserve existing settings for reorder-only edits.
- [x] Persist results account-scoped and display them in account status.
- [x] Test parameter selection, cash sharing, priorities, simultaneous signals,
  gain/loss handling, reorder-only behavior, and account isolation.
- [x] Run focused tests and the full suite. (40 focused, 376 total passed)

## 14. Manual-mode retry and source workflow

- [x] Trigger immediate manual simulation when a manual list adds/removes symbols.
- [x] Retry every 15 minutes during initial manual-list calculation.
- [x] Limit existing-account weekday-market attempts to three total.
- [x] Limit existing-account weekday after-hours attempts to ten total.
- [x] Retry existing-account weekend work through Monday 9:00 AM Eastern.
- [x] Leave current active list unchanged if existing-account initial manual
  calculation fails.
- [x] Request values only for unresolved symbols after the existing-account
  cutoff.
- [x] Offer 2% buy / 4% sell defaults.
- [x] Validate temporary settings from 1% to 15% in 0.5% increments.
- [x] Replace temporary settings after the next successful simulation.
- [x] Keep brand-new account setup inactive and retry forever; do not request
  temporary settings there.
- [x] Refresh manual settings every Saturday.
- [x] Apply successful manual refreshes Monday 9:30 AM Eastern.
- [x] Preserve peak/trough state when settings-only refreshes apply.
- [x] Never partially apply a manual settings refresh.
- [x] Keep automatic research running in Manual mode.
- [x] Make automatic result review-only until **Use this picker list** is chosen.
- [x] Test all retry/cutoff states, temporary values, replacement, source changes,
  preserved state, and no-partial-apply behavior.
- [x] Run focused tests and the full suite. (34 focused, 388 total passed)

## 15. Confirmation summaries and user-triggered application

- [x] Require a confirmation before saving a manual list.
- [x] Require a confirmation before **Use this picker list** switches to Automatic.
- [x] Require a confirmation before changing USD budget.
- [x] Show kept, added, and removed symbols.
- [x] Show priority order.
- [x] Show approximate current values of holdings to be sold.
- [x] Show planned base whole-share positions and shared extra cash.
- [x] Show calculated buy/sell settings.
- [x] Show relevant setting changes and application timing.
- [x] Explain future extra-share allocation rules.
- [x] Ensure cancelling confirmation changes no state and places no orders.
- [x] Apply confirmed changes in RTH or queue them for next RTH.
- [x] Never place after-hours orders.
- [x] Do not send an immediate email solely for **Use this picker list**.
- [x] Test summary data, confirmation/cancel paths, timing, and confirmed-only
  worker application.
- [x] Run focused tests and the full suite. (63 focused, 393 total passed)

## 16. Scheduled Monday reporting and notifications

- [x] Build an account-aware Saturday/Monday orchestrator.
- [x] Enforce Monday 9:00 AM Eastern final cutoff for existing weekly work.
- [x] Apply valid queued changes Monday 9:30 AM Eastern.
- [x] Send one combined Monday 9:00 AM Eastern email for all configured accounts.
- [x] Label each email section with IBKR Account Alias and account ID.
- [x] Include source, lists, changes, priority, base/extra allocation, settings,
  dates, errors, fallback, fees, and slippage.
- [x] Include waiting status for new accounts still building an initial result.
- [x] Show all-account total in CAD and USD at top of email.
- [x] Show FX rate and timestamp used for the conversion.
- [x] Use a stale FX rate only when it is no older than five days.
- [x] Clearly label stale totals.
- [x] Omit converted totals and explain when FX is older than five days.
- [x] Keep immediate emails only for manual blocked/queued/applied events and
  account-access safety failure.
- [x] Include account alias and ID in every immediate email.
- [x] Test Eastern/DST scheduling, one-email aggregation, stale FX behavior,
  waiting accounts, and account-failure isolation.
- [x] Run focused tests and the full suite. (47 focused, 402 total passed)

## 17. Slippage calibration and Decision History

- [x] Record expected decision price, actual fill price, and IBKR-reported
  commission for every paper/live fill (including partial fills and rebalances).
- [x] Record account ID and sleeve impact: Base, Extra pool, or Both.
- [x] Pool fill data across all configured bot accounts for weekly slippage
  calibration, while keeping the history rows account-scoped.
- [x] Calibrate buys and sells separately; require at least two fills on that
  side before changing its assumption.
- [x] Use that side's median adverse slippage when its minimum is met.
- [x] Retain a side's prior assumption when it has fewer than two fills.
- [x] Persist append-only account-scoped Decision History.
- [x] Retain two rolling years of history.
- [x] Record orders, fills, partial fills, rejections, and cancellations.
- [x] Record meaningful waiting-state changes but not repetitive five-minute waits.
- [x] Record settings/list/budget/source changes, picker results, VOO fallback,
  retries, and failures.
- [x] Add filters for account, date, stock, decision type, and source.
- [x] Wire calibrated buy and sell slippage into simulations and Monday report.
- [x] Test fill math, buy/sell median logic, minimum-fill behavior, deduplication,
  retention, filters, and account isolation.
- [x] Run focused tests (111 passed) and full suite (407 passed).

## 18. Final integration, migration, and deployment validation

- [x] Add fake-broker end-to-end tests for new account setup.
- [x] Add end-to-end tests for automatic weekly ranking and application.
- [x] Add end-to-end tests for manual override and picker review.
- [x] Add end-to-end tests for base/extra allocation and normal-sell proceeds.
- [x] Add end-to-end tests for a list change with partial required sell.
- [x] Add end-to-end tests for broker outage recovery, stale-order cancellation,
  and recalculation.
- [x] Add end-to-end tests for multi-account isolation and combined Monday email.
- [x] Verify legacy single-account migration is safe and idempotent.
- [x] Keep Paper and Live as separate deployments with separate Gateway logins,
  ports, credentials, and state roots.
- [x] Ensure dashboard only displays Paper/Live environment; it must not switch
  environments.
- [x] Ensure new Live deployment starts empty and never copies Paper positions,
  cash, queues, pending selection, settings, or history.
- [x] Update architecture and deployment documentation.
- [x] Remove stale documentation references to biweekly picker, hard rotate,
  SMA20 first buy, one account, fractional picker scoring, or dashboard mode
  switching.
- [x] Create a release checklist for paper validation, live clean-slate setup,
  dedicated account verification, USD funding, and account-ID verification.
- [x] Run the entire test suite (`418 passed`).
- [x] Record final test results and remaining manual deployment actions: Paper deployment completed on OVH on 2026-12-03; the legacy Paper state was copied into the account-scoped store, and the worker, picker timer, Monday summary timer, and dashboard passed startup checks. Monitor the first regular-session cycle. No Live Gateway was configured or contacted.