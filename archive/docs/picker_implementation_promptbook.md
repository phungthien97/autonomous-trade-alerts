# Picker Improvement Implementation Promptbook

This is a sequence of small, test-driven prompts for implementing
[`picker_improvements_plan.md`](../../docs/picker_improvements_plan.md). Run them in order.

## Sizing review

The work was split twice before writing these prompts:

1. First split: account support, allocation, live execution, simulation, picker,
   manual mode, scheduling, reporting, and dashboard.
2. Second split: each area was divided wherever it would otherwise introduce more
   than one new state model, order path, or user-facing workflow.

Each prompt must add focused tests and wire the feature into a real production
path. Do not create a library, state file, or UI component that is not used by
the application in that same task.

## Shared expectations

Every prompt below is intentionally self-contained. The implementation model
should read the repository as it exists when it starts, preserve completed work,
run the relevant existing tests plus new tests, and avoid unrelated formatting or
refactors. All broker interactions must remain safe in tests by using fakes.

---

## 1. Characterize the current behavior and add safety seams

```text
You are working in the autonomous-trade-alerts Python repository. First inspect
the current picker, live worker, broker adapter, state files, dashboard, and
tests. Do not change trading behavior in this task.

Add characterization tests for the current public behavior that later work must
not accidentally lose: whole-share sizing, never-borrow protection, regular
trading-hour order queuing, order idempotency, picker one-week optimization plus
one-month score windows, and Monday pending-selection application. Add small
test helpers/fakes only where existing tests cannot express these contracts.

Create a short developer-facing module or document that names the supported
runtime seams for account-scoped state, broker fakes, clock injection, and email
fakes. Wire it into the existing test suite or developer documentation; do not
leave unused scaffolding.

Run the focused tests and the full test suite. Report the exact commands and
results. Do not implement multi-account support, new picker rules, or UI changes.
```

## 2. Add account-scoped persisted state and a safe registry

```text
You are working in the autonomous-trade-alerts Python repository. Implement an
account registry and account-scoped state layout without changing how a single
configured account trades.

Requirements:
- Define a versioned registry whose records are keyed by immutable IBKR account
  ID, with display alias, configured USD budget, stock source, and setup status.
- Derive all mutable paths from account ID: live state, picker state, pending
  selection, reports, audit/history, queues, and risk state. Prevent path
  traversal and never use a display alias as an identifier.
- Provide an atomic migration from the existing single-account state into one
  account record only when an explicit account ID is supplied. Preserve the old
  files until migration succeeds, make migration idempotent, and include a
  rollback-safe failure path.
- Wire the registry into the existing dashboard/status loader so an empty
  registry produces a clear "no bot accounts configured" state and a migrated
  registry still shows the current bot.

Write tests for serialization, validation, atomic writes, migration, path
isolation, and dashboard/status behavior. Do not place orders or discover broker
accounts yet. Run focused and full tests.
```

## 3. Scope the IBKR adapter and runtime to one account at a time

```text
You are working in the autonomous-trade-alerts Python repository. Add explicit
IBKR account scoping to the broker adapter and worker runtime.

Requirements:
- Add an account ID parameter to every position, account-value, open-order,
  order-placement, cancellation, and reconciliation operation. Reject a request
  when the requested ID is not among the gateway's managed accounts.
- Ensure order objects are sent with the requested IBKR account ID and that
  positions/orders from another account can never enter this account's state.
- Create an account-runner interface that can run one account independently;
  failure in one account must be returned as an account-scoped result rather than
  crashing a caller that is processing other accounts.
- Keep the legacy single-account entry point working by adapting it through the
  new account-runner path.

Use fake IBKR clients in tests. Cover mixed-account positions, mixed open orders,
wrong-account rejection, order tagging, and isolation after a failure. Wire the
worker's existing production path through the new adapter. Run focused and full
tests.
```

## 4. Implement safe Add Bot Account setup

```text
You are working in the autonomous-trade-alerts Python repository. Implement the
Add Bot Account setup workflow and wire it into the All Accounts dashboard view.

Requirements:
- Discover broker-managed accounts read-only and show IBKR alias plus immutable
  account ID. Newly discovered accounts must remain inactive by default.
- An account can be added only after the user explicitly selects it, confirms it
  is dedicated to the bot, and supplies a USD budget and initial stock source.
- Reject setup when the account has any stock/ETF position or any open order;
  report the exact blocking symbols/orders and do not mutate the registry.
- Reject a budget larger than actual available USD bot money and show the exact
  additional USD the user must convert. Never submit CAD/USD conversion orders.
- Successful setup must create account-scoped state through the registry and be
  visible immediately in the All Accounts view. Do not add disable or remove
  controls.

Build this through a service layer with a thin dashboard UI, not dashboard-only
logic. Test all accept/reject paths with fakes and test that setup cannot affect
another account. Run focused and full tests.
```

## 5. Enforce the USD hard-budget model

```text
You are working in the autonomous-trade-alerts Python repository. Implement the
USD hard-budget accounting model for one account and wire it into live sizing.

Requirements:
- The configured budget is a hard maximum. Effective deployment budget is the
  lower of configured USD budget and bot-owned USD cash plus current USD market
  value of bot holdings.
- Profit above the configured cap is tracked as unallocated bot cash and cannot
  create further trading capacity. A later user budget increase may use that
  already-unallocated USD without a new deposit.
- Losses reduce effective deployment budget; do not borrow or pretend the budget
  still exists. Existing positions are not routinely sold merely because prices
  moved.
- Budget saves and budget increases validate actual available USD; dashboard
  conversion remains display-only and never authorizes CAD spending.
- Wire the result into current sizing/reconciliation and account status output.

Add deterministic tests for gains, losses, cap enforcement, budget increases,
USD-only validation, and unchanged never-borrow behavior. Run focused and full
tests.
```

## 6. Implement base sleeves and the shared extra-share pool

```text
You are working in the autonomous-trade-alerts Python repository. Add a pure,
persisted allocation model for one account.

Requirements:
- Split effective USD deployment budget into equal base slices for active symbols.
  Base purchases use whole shares and estimated fees; each valid selected symbol
  must be able to receive at least one base share.
- Track a separate base sleeve for each symbol and one shared extra-share cash
  pool. Track base-share quantity and extra-share quantity separately even when
  the broker reports one combined position.
- Extra-pool cash is spent one whole share at a time. At a signal event, scan
  priority order, skip symbols without a valid bounce signal, and buy the first
  affordable qualifying symbol. If several signals occur together, priority wins.
- When a normal sell closes a position, attribute net proceeds proportionally:
  base proceeds return to that symbol's reserved base sleeve; extra proceeds
  return to the shared pool; cap deployable funds at the hard budget.

Keep this task free of live orders: expose the allocation engine through the
existing status path so it is not orphaned. Add exhaustive pure-unit tests for
whole-share rounding, fees, priority, simultaneous signals, cap behavior, and
proceeds attribution. Run focused and full tests.
```

## 7. Replace the SMA20 first-buy gate with seeded bounce entries

```text
You are working in the autonomous-trade-alerts Python repository. Replace the
current SMA20 first-buy gate in the live worker with the agreed seeded-bounce
rules.

Requirements:
- For a newly added symbol, fetch 20 completed regular-market hourly closes.
  Seed its entry trough with their lowest close. If data is incomplete, block the
  entry and retry the data fetch on normal five-minute worker cycles.
- A new symbol may buy immediately in regular market hours when its current price
  is already at or above its seeded trough plus that symbol's buy-bounce percent.
- For a retained symbol that needs a base top-up after a list, priority, or budget
  change, start a fresh trough at the change price; do not use the 20-hour seed.
  Buy the required base shares only after its bounce percentage is reached.
- Remove SMA20/awaiting-first-buy behavior from the active live path, saved state,
  status reason text, and tests. Preserve the ordinary peak/trough sell strategy.

Wire this through real worker decisions with faked bars/broker. Test missing bars,
immediate qualifying entry, falling prices, retained top-ups, and no regression to
ordinary sells. Run focused and full tests.
```

## 8. Apply soft list changes and budget changes to live trading

```text
You are working in the autonomous-trade-alerts Python repository. Replace
hard-rotate application with an account-scoped soft-change planner.

Requirements:
- Compare old and new active lists and priority order. A list change, a priority
  order change, or a confirmed budget change recalculates base slices and the
  shared pool. Weekly settings-only refreshes do not rebalance.
- Removed symbols sell at the next regular session even without their normal sell
  signal. Retained symbols keep their holdings/settings state, but sell any whole
  shares above their new base quantity. Retained underweight base sleeves use the
  seeded top-up rule from the live worker.
- New symbols use the 20-hour seeded entry rule. Do not flatten shared symbols.
- A required sell rejected or partially filled is retried every five minutes for
  only the remaining quantity until complete. Block dependent buys until required
  sells complete. Normal extra shares are never sold merely because a higher
  priority symbol signals later.
- Preserve idempotency, RTH-only execution, never-borrow, and account isolation.

Write planner unit tests and worker integration tests for kept/added/removed
symbols, rank-only changes, budget reduction, partial fills, rejected sells, and
blocked dependent buys. Wire pending picker application through this planner.
Run focused and full tests.
```

## 9. Make the simulation engine match live constraints

```text
You are working in the autonomous-trade-alerts Python repository. Build the
simulation primitives required by the new picker rules and replace fractional
score behavior in the production picker path.

Requirements:
- Simulate whole shares only, actual IBKR fee schedule, one shared buy/sell
  slippage assumption, USD hard-budget cap, and no borrowing.
- Seed each optimization and score period with the 20 preceding regular-market
  hourly closes. Use only regular-market hourly prices in simulations.
- Realized gains count in reported account value but cannot increase future
  deployable trading cash above the simulation's configured cap; losses reduce
  deployable cash.
- Keep buy-and-hold as a report comparison only. Return rich trace data needed by
  reports/tests: orders, fees, slippage, parked profit, cash, shares, and reasons.
- Preserve a compatibility adapter only where needed, but wire picker scoring to
  the new engine immediately.

Use hand-calculated fixtures to test whole-share rounding, seed behavior, fees,
slippage, gain parking, loss handling, and result reproducibility. Run focused
and full tests.
```

## 10. Implement six-month automatic qualification and ranking

```text
You are working in the autonomous-trade-alerts Python repository. Implement the
new automatic picker selection logic as pure, tested domain code and wire it into
the picker ranking run.

Requirements:
- For each S&P 500 symbol, evaluate six consecutive calendar score months; the
  newest includes data through the Saturday run. Each month has its own preceding
  one-week optimization and 20-hour seed.
- Candidate simulation capital is effective deployment budget divided by five,
  even if fewer symbols eventually qualify. Skip a candidate if that amount cannot
  buy one whole share after costs.
- Qualify only when all six tests have reliable data, at least four months are
  profitable after fees, six-month compounded after-fee return is positive, and
  latest-month return is positive. Buy-and-hold never gates eligibility.
- Rank by compounded return; exact tie-breakers are profitable-month count, then
  higher market capitalization, then alphabetical ticker. Do not introduce sector,
  earnings, correlation, drawdown, or single-loss filters.
- Keep final buy/sell settings from the common budget-divided-by-five simulation;
  do not re-optimize after allocation priority is known.

Test every eligibility failure, tie-breaker, partial-current-month window, and
deterministic selection. Wire selected rows and skipped reasons into the current
ranking report. Run focused and full tests.
```

## 11. Make automatic picker runs weekly, account-scoped, and resilient

```text
You are working in the autonomous-trade-alerts Python repository. Convert picker
orchestration from one global biweekly run to account-scoped weekly automatic
runs.

Requirements:
- Remove the biweekly skip. Run every Saturday for each configured account in
  Automatic mode and continue research in Manual mode.
- Each account uses its own effective USD budget and its own account-scoped
  pending selection/report state. Shared market data fetching may be reused but
  never share account state.
- If one to four symbols qualify, trade only those. If none qualify, evaluate VOO
  with the same current one-week/month setting process; if VOO lacks usable
  settings by Monday 9:00 AM Eastern, keep the previous valid automatic setup.
- Existing configured accounts retry failed weekly research every 15 minutes until
  Monday 9:00 AM Eastern, then retain last valid settings/list. A brand-new account
  with no valid result remains inactive and keeps retrying every 15 minutes with
  no cutoff.
- Queue successful automatic changes for Monday 9:30 AM Eastern application via
  the soft-change planner.

Test multi-account isolation, weekly timing, VOO fallback, existing-account
cutoff behavior, new-account endless retry behavior, and a failure in one account
not blocking another. Wire systemd/CLI scheduling to the new weekly orchestrator.
Run focused and full tests.
```

## 12. Add manual-list validation, priorities, and account setup integration

```text
You are working in the autonomous-trade-alerts Python repository. Implement
manual-list management for one account and wire it into its account control tab.

Requirements:
- Allow one to five broker-supported US-listed stocks or ETFs, including symbols
  outside the S&P 500. Use broker-backed search results with ticker, full name,
  and exchange; normalize and reject duplicates/unsupported symbols.
- The complete list is rejected when any entry is invalid or cannot receive one
  whole base share from the effective USD budget after estimated fees. Never drop
  only the bad symbol silently.
- Let the user drag to order the list; visible order is allocation priority.
- Changing only order changes allocation priority but does not immediately
  re-simulate settings. Adding/removing symbols requires the initial simulation
  workflow in the next task.
- Saving a valid manual list cancels that account's pending automatic change and
  moves its source to Manual only after the required confirmation workflow is
  completed.

Put validation and priority semantics in a service layer, with a thin dashboard
adapter. Test valid/invalid lists, ETFs, outside-S&P symbols, broker lookup,
whole-share rejection, reorder-only behavior, and per-account isolation. Run
focused and full tests.
```

## 13. Implement manual settings simulation and combined portfolio scoring

```text
You are working in the autonomous-trade-alerts Python repository. Implement the
manual-list simulation workflow and wire it into manual-list save/refresh.

Requirements:
- Choose each symbol's buy/sell settings separately using the prior one-week
  optimization and its equal base slice. Simulations use the shared realistic
  engine: whole shares, fees, slippage, hard USD cap, and 20-hour RTH seed.
- Score the latest month as one combined manual portfolio: separate base sleeves,
  one shared extra-share pool, ordered priority, normal bounce signals, and
  priority resolution for simultaneous signals.
- A manual simulation report shows read-only settings for each symbol and the
  combined portfolio result. A negative result does not reject a valid manual
  list.
- A reorder-only edit retains existing settings and does not run this workflow.
  The next scheduled manual refresh uses the new order.
- Save all results account-scoped and expose them in the existing account status
  view; do not leave the combined simulation as an unused helper.

Test independent parameter selection, combined cash sharing, priority ordering,
same-hour signals, gain cap, losses, reorder-only saves, and account isolation.
Run focused and full tests.
```

## 14. Add manual-mode retries, temporary failure settings, and source transitions

```text
You are working in the autonomous-trade-alerts Python repository. Implement the
full Manual/Automatic source workflow for an existing configured account.

Requirements:
- Saving a new manual list triggers its immediate settings simulation. Retry every
  15 minutes: three total attempts during weekday market hours, ten total attempts
  outside weekday market hours, and weekend retries through Monday 9:00 AM
  Eastern.
- If an existing-account manual list still lacks settings after its cutoff, leave
  the current active list unchanged and request values only for unresolved
  symbols. Offer 2% buy / 4% sell defaults; allow 1%–15% in 0.5% increments.
  These settings are temporary and a later successful simulation replaces them.
- For initial setup of a brand-new account, never request temporary values: keep
  it inactive and retry its required simulation every 15 minutes without cutoff.
- Manual Saturday refresh updates settings automatically at Monday 9:30 AM while
  preserving active peak/trough state. A failed refresh retains every prior valid
  setting; never partially refresh the manual list.
- Automatic research always continues during Manual mode. Its latest result is
  review-only until the user chooses Use this picker list, which switches to
  Automatic and applies at the next RTH session.

Use a persisted workflow state machine and injected clock. Test all retry/cutoff
paths, temporary settings, replacement, source transitions, preserved state, and
no partial application. Wire the worker/orchestrator to execute the transitions.
Run focused and full tests.
```

## 15. Add confirmation summaries and apply all user-requested changes safely

```text
You are working in the autonomous-trade-alerts Python repository. Implement the
confirmation workflow for manual-list saves, Use this picker list, and USD budget
changes.

Requirements:
- Before queuing a change, show kept/added/removed symbols, priority order, base
  whole-share positions, shared leftover pool, approximate sale values, calculated
  settings, and application timing. Explain that extra shares are later awarded
  only on normal bounce signals.
- Require explicit confirmation. A cancelled confirmation makes no state/order
  changes.
- During RTH, confirmed changes queue for immediate worker application; outside
  RTH they wait for next RTH. Never submit after-hours orders.
- Apply list, priority, and budget changes via the soft-change planner. Keep
  shared symbols, update settings, and use the correct top-up/seed rules.
- No immediate email is sent merely because the user chose Use this picker list.

Test rendered-summary data separately from Streamlit, confirmation/cancel paths,
RTH timing, and that the live worker receives only confirmed changes. Run focused
and full tests.
```

## 16. Add scheduled orchestration and the Monday report

```text
You are working in the autonomous-trade-alerts Python repository. Build the
account-aware weekend/Monday orchestrator and replace scattered picker emails.

Requirements:
- Saturday runs weekly automatic research and manual refresh preparation. Monday
  9:00 AM Eastern is the final retry cutoff for existing weekly work; Monday
  9:30 AM Eastern applies valid queued results.
- Send exactly one combined Monday 9:00 AM Eastern email across configured
  accounts, with clearly labeled IBKR alias and account-ID sections. It reports
  source, lists, changes, priorities, base/extra allocation, settings, dates,
  errors, VOO fallback, slippage/fees, and waiting new-account setup state.
- At the top, report combined totals in CAD and USD using latest IBKR FX. If no
  fresh rate exists, use a last-known rate no older than five days and label it
  stale; otherwise omit converted totals with an explanation.
- Keep immediate emails only for manual-list blocked/queued/applied events and
  account-access safety failures. Include account alias and ID in them.

Use an injected Eastern-time clock and fake email sender. Test DST-safe timing,
one-email aggregation, stale FX rules, new-account waiting status, and failure
isolation. Wire the deployed timer/service entry points to this orchestrator.
Run focused and full tests.
```

## 17. Add slippage calibration and Decision History

```text
You are working in the autonomous-trade-alerts Python repository. Implement the
remaining operational feedback loop and audit trail.

Requirements:
- Record each broker-paper or live fill's decision price, fill price, commission,
  fees, account ID, and sleeve impact: Base, Extra pool, or Both for a full sell.
- Weekly, pool fills from all configured bot accounts. With at least two fills,
  calibrate buy and sell slippage separately from all configured accounts;
  update either side only after at least two fills for that side, using its
  median adverse slippage, and otherwise retain that side's prior assumption.
- Add account-scoped append-only Decision History with a two-year retention rule.
  Record meaningful events only: signals causing orders, fills, partials,
  rejects, cancellations, list/budget/source changes, retry/failure transitions,
  picker results, VOO fallback, and meaningful waiting-state changes. Do not log
  the same five-minute wait repeatedly.
- Wire history into dashboard filtering by account, date, stock, decision type,
  and source; wire slippage into simulation and Monday reporting.

Test fill math, median/minimum-fill behavior, history deduplication, retention,
account isolation, and dashboard query results. Run focused and full tests.
```

## 18. Run end-to-end safety, migration, and deployment validation

```text
You are working in the autonomous-trade-alerts Python repository. Perform the
final integration implementation and test pass for the new picker system.

Requirements:
- Add end-to-end tests with a fake broker and frozen Eastern clock covering:
  new account setup; automatic weekly ranking; manual override; priority base and
  extra allocations; normal sell proceeds; a list change with partial required
  sell; reconnect cancellation/recalculation; Monday report; and account
  isolation.
- Add migration tests from legacy single-account state and verify old state is not
  overwritten before successful migration.
- Enforce separate Paper and Live deployments: no dashboard mode switch, distinct
  gateway configuration/ports/state roots, and a clean live bootstrap that never
  copies paper cash, positions, pending orders, settings, or history.
- Update operator documentation, deployment service examples, architecture docs,
  and dashboard wording so they no longer describe biweekly ranking, hard rotate,
  SMA20 first buys, a single account, fractional picker scoring, or a dashboard
  Paper/Live switch.
- Run the full test suite and add a short release checklist covering paper
  validation, live clean-slate setup, USD funding, IBKR account selection, and
  verification that no unintended account is configured.

Do not make live broker changes. Report test results, migration behavior, and any
remaining manual deployment actions.
```
