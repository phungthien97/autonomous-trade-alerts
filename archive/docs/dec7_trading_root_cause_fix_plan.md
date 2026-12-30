# Dec 7 Trading Review: Root Cause and Fix Plan

**Scope:** Paper account DUR235447, trading decisions on Dec 7, 2026, plus the Dec 8 exit of the P position entered on Dec 7.

**Status:** Investigation and proposed plan only. No code, server, account settings, or trading behavior has been changed as part of this plan.

## Summary

The records show two distinct issues, plus one important behavior that needs an explicit policy:

1. **The ACN and CRWD first-entry positions were sold soon after their buys by the ordinary 1% trailing sell rule.** The first-entry peak was set from the actual fill, so there is no evidence here that a pre-entry peak caused these exits. CRWD's sell price had fallen far enough below its fill-based stop to trigger it. For ACN, the fill was already about 1.25% above the buy decision reference, putting that reference below the 1% stop as soon as the position opened. Whether ACN's sell was valid depends on whether its sell decision used a fresh post-entry price observation. The retained sell audit does not contain the price-bar timestamp needed to decide that.
2. **The Dec 7 picker and allocation records disagree with the active symbols used for trading.** The picker audit says the applied symbols were the prior five (CSGP, REGN, HCA, GEHC, GNRC), while the live selection/config after application had the new five (CRWD, PANW, ACN, P, CVNA). The deferred capital plan also retained the old list and recorded missing prices. This is a confirmed audit/state consistency problem; the exact point where the event payload became stale remains to be traced.
3. **The bot's sell-price input may be an unfinished hourly bar reused across five-minute cycles.** The IBKR adapter takes the last returned hourly bar without checking its end time or whether it is complete. The records do not prove this caused either exit, but the missing timestamp and completion status prevent us from ruling it out.

The proposed fix keeps the sell stop anchored to actual fills, but requires a decision price to come from a valid post-entry observation. It also makes picker application and its capital plan one traceable, versioned transition, and records enough inputs to explain every order after the fact.

## What happened on Dec 7

### Existing holdings

REGN, HCA, and GNRC were sold in the morning with the ordinary strategy reason sell signal. These were pre-existing positions, not the rapid exits of the new entries. The audit does not label them as capital-plan rebalance sells. The plan should preserve their strategy-sell classification and must not relabel them as allocation sells without new evidence.

### New entries and exits

| Symbol | Entry | Fill vs. decision reference | Exit | What the records establish |
|---|---:|---:|---:|---|
| ACN | 493 shares, average fill $259.90; reference $256.70 | Fill was $3.20 / 1.25% above reference | About five minutes later; reference $256.70, fill $255.00 | A 1% stop from the fill is $257.301. The sell reference is already below it. The audit lacks the sell observation's bar timestamp, so it cannot show whether that reference was fresh after entry. |
| CRWD | 473 shares, average fill $267.40; reference $267.36 | Fill was $0.04 above reference | About ten minutes later; reference $261.91, fill $261.00 | A 1% stop from the fill is $264.726. The sell reference is $2.816 below the stop, a real post-entry price decline sufficient to trigger the rule if the observation is valid. |
| PANW | 271 shares, average fill $473.23; reference $466.66 | Fill was about 1.4% above reference | Later that afternoon; reference $446.84, fill $446.00 | The records show a much later sell decision; this was not a rapid first-cycle exit. |
| CVNA | 1,730 shares, average fill $73.25; reference $73.20 | Fill was close to reference | Later that afternoon; reference $74.07, fill $74.01 | Not a rapid stop-out. |
| P | Bought later on Dec 7, average fill $108.91; reference $108.72 | Fill was close to reference | Dec 8; reference $107.60, fill $107.38 | Not part of the Dec 7 rapid exits; its next-day exit is useful for the same audit-quality review. |

The logged buy quantities were close to their recorded target caps. This review has not established a sizing defect for the new buys.

## Root causes and confidence

### Confirmed: picker/allocation state is not represented consistently in the audit

The Dec 7 picker_applied payload reports the old symbol list, while the applied selection/config records and actual new buy orders identify CRWD, PANW, ACN, P, and CVNA. The capital plan remained deferred with the prior list and missing prices. Therefore the audit trail cannot currently be treated as a single authoritative record of which list and allocation plan were applied.

The review has not yet found which writer or snapshot supplied the stale picker_applied symbols. The fix must trace the apply result through the worker and event writer, rather than only changing the displayed event.

### Confirmed: ACN's fill-to-reference gap makes an immediate 1% stop possible

The entry stop is measured from the actual average fill, not the order reference. At $259.90, ACN's 1% stop is $257.301; the recorded $256.70 reference is already $0.601 below that threshold. Under a rule that evaluates a fresh post-entry market observation immediately, the sell is consistent with the configured 1% stop. Under a rule that waits for the next completed post-entry bar, it should not fire on a pre-entry or overlapping hourly bar. The available audit data cannot distinguish those cases.

This is a strategy-policy boundary, not proof of a code defect by itself. The recommended rule below avoids silently moving the stop to the decision reference or adding an arbitrary grace period.

### Confirmed: CRWD crossed its fill-based stop after entry

CRWD's sell reference of $261.91 was below the $264.726 threshold from its $267.40 fill. The fill-to-entry-reference difference was negligible, so entry slippage alone does not explain this exit. If the recorded sell reference is from a valid post-entry observation, the exit follows the configured stop.

### Likely design defect: hourly input has no completed-bar guard

The broker adapter requests hourly RTH trade bars and selects the final returned bar. It does not persist or validate the bar's interval end/completion time before the five-minute worker uses its close. A partial hourly bar can be updated during the hour, or the same bar can be reused in multiple worker cycles. This behavior is not proven to have caused the ACN decision, because the historical sell event omitted the relevant bar timestamp.

### Confirmed observability gap: order audit lacks the decision trail

The retained audit records the expected/reference price, reason, and fill, but not enough to reconstruct the signal: bar timestamp and completion status, price source/age, peak before and after, stop threshold, or the entry fill that initialized the peak. The final worker snapshot is overwritten by later cycles, so it cannot fill that gap for Dec 7.

## Recommended trading rule

1. A flat-to-long position starts its trailing peak at the actual weighted-average fill price of its first filled shares. For partial initial fills, use the weighted average of the filled quantity. A later top-up does not reset the position's peak.
2. Never use a price bar that ended before the first fill, or a bar whose interval overlaps the entry and cannot establish a post-fill observation, to trigger the new position's trailing sell. Start evaluating the trailing sell on the first valid, completed observation whose end time is after the first fill. If that observation is below the fill-based stop, sell then. This avoids an arbitrary time grace period while preventing a stale/pre-entry bar from instantly closing a newly opened position.
3. Use a clearly defined source for the stop decision. Recommended default: completed RTH hourly close for the hourly strategy. The worker may run every five minutes, but it should not treat repeated reads of the same unfinished hourly close as new completed observations. If product intent is instead to evaluate live quotes intrahour, explicitly define and log that policy and use timestamped quotes consistently.
4. Keep order execution price separate from signal price. The signal uses its declared source; the broker fill is the execution result. Log the difference as slippage, but do not recalculate the historical signal from the fill.

## Detailed remediation plan

### Phase 1 — Make the entry-to-exit transition deterministic

- Represent the first fill as an explicit position transition: flat to open, recording first-fill time, order ID, filled quantity, average fill, and initial peak.
- For an initial order with partial fills, update the initial average fill from executions and protect only the shares actually filled. Record remaining order quantity separately.
- Preserve the existing peak on top-ups. Keep cost basis and trailing peak as distinct fields.
- Track each decision bar's start/end time and reject bars ending at or before the initial fill time for first-entry trailing sells. Define behavior for bars that overlap the fill interval; under the recommended rule, wait for the next completed bar.
- Make the strategy's price-source contract explicit (completed hourly close or live quote). Do not allow one code path to interpret an hourly bar as complete while another treats it as live.

### Phase 2 — Make the hourly input safe and inspectable

- Have the IBKR adapter return bar records with timestamp, interval, close, RTH/session context, and completion status instead of only a symbol-to-price mapping.
- Select only bars known to be complete for the configured strategy, using an explicit exchange/session timezone. Check missing, duplicate, out-of-order, and stale bars.
- If no fresh complete bar exists, record no_fresh_signal_price and skip ordinary strategy evaluation for that symbol. Keep any separately designed broker-side emergency protection independent of this data-quality gate.
- Persist the selected observation with the signal and order so a later review can reproduce exactly what the bot saw.

### Phase 3 — Make picker apply and capital allocation a single versioned transition

- Give every selection and capital plan a stable revision/job ID. Bind the plan to the exact target symbol list, target weights/settings, confirmed CAD budget, FX conversion, and confirmation time.
- On apply, record one event from the actual apply result: prior revision/list, target revision/list, settings, allocation job ID/status, and the config/active-selection revision written. Read back the saved state before reporting success.
- If a new selection supersedes a deferred or partial plan, explicitly mark the old plan superseded with a reason, then create/reconfirm the plan for the new target list. Do not allow a deferred plan carrying the old symbols to remain the apparent current plan.
- Treat missing prices as a surfaced allocation-block reason with the affected symbols and timestamp. Do not silently present a stale target list as applied.
- Keep strategy stop sells distinguishable from allocation/rebalance sells. Define explicitly whether protective sells can proceed while allocation is blocked; preserve that policy in code and in audit reasons.

### Phase 4 — Record a complete decision and execution trail

For every evaluated signal, record:

- account, strategy/config revision, selection revision, allocation job ID, symbol, position quantity, and worker cycle ID;
- signal price, source, bar start/end, completion status, observation timestamp, and age;
- first-fill time/order ID/average fill for the current holding;
- peak before evaluation, peak after evaluation, configured sell drop, computed threshold, and the comparison that produced the signal;
- signal and reason, order ID, submitted quantity/reference, broker status, fills, average fill, and slippage versus signal price;
- for buys, target sleeve, budget/FX revision, available pool, open-order reserve, and final quantity cap.

Write decision data before submission and append broker updates afterward, so an order that is rejected, cancelled, partially filled, or filled still has its initiating decision.

### Phase 5 — Reconcile the Dec 7 record and then release

- Replay the Dec 7 entry/exit sequence from the new event schema or a targeted fixture. First resolve the missing ACN decision-bar timestamp from any retained IBKR bar data or logs. If that data no longer exists, keep the cause labeled unproven; do not infer it from the fill alone.
- Verify the picker event can be regenerated from apply inputs and matches the persisted active selection and config revision.
- Confirm the deferred Dec 7 capital plan is either explicitly superseded or explicitly resumed with the correct symbol list; ensure no old plan can be applied accidentally.
- Validate with focused unit and integration cases before deployment. Deploy to Paper first, observe a complete selection/apply cycle and a first-entry lifecycle, then consider any separate Live release process.

## Acceptance criteria

- A first-entry trailing sell cannot use a pre-entry or overlapping incomplete hourly bar.
- A valid completed post-entry observation below the fill-based threshold does trigger the configured sell; no arbitrary grace period masks a real stop.
- Partial first fills initialize protection from actual filled quantity and weighted-average price; top-ups leave the existing peak unchanged.
- Every sell can be reconstructed from persisted source price/time, fill-based peak, threshold, and comparison.
- A picker apply event agrees with the persisted active list, config revision, and capital plan revision.
- A deferred/partial capital plan has a visible, explicit status and cannot silently refer to a superseded symbol list.
- Strategy exits and allocation sells have distinct reasons and follow the documented policy when allocation is blocked.

## Open evidence to resolve before implementation is called complete

- What exact bar timestamp and value did the worker use for ACN's 14:43Z sell decision? Was it a complete post-fill hour, a bar that overlapped the fill, or a repeated unfinished bar?
- Which event writer/source generated the old-symbol picker_applied payload while the persisted applied selection contained the new list?
- Why did the 14:32Z capital plan have missing prices for all old-list symbols, and what exact status transition produced deferred before the new-symbol buys began?
- Were there broker quote/bar records retained outside the worker's current state that can close these gaps?

## Out of scope for this plan

This document does not direct a manual trade, change account enablement, alter live configuration, deploy code, or assert a loss amount. The existing holdings and fills should be evaluated from broker-confirmed execution history before any financial impact is stated.

## Dec 14 Paper follow-up: stale session price, entry state, and allocation gate

**New incident:** Paper account DUR235447 on Monday, Dec 14, 2026. This section supersedes any earlier assumption that the Dec 7 implementation fully closed the first-entry and stale-price gaps.

### Verified sequence

- At 9:31 a.m. ET, picker run 20261212_050007 applied SN, CRWD, ACN, PANW, and CHTR as the five active selections. P and CVNA remained in the live config as exit-only sleeves.
- The replacement capital plan was bound to seven config symbols, including exit-only P and CVNA, instead of only the five active selections. It calculated seven sleeves, then became deferred because of missing-price and bounce-gate skips.
- At 9:36 a.m. ET, SN bought 516 shares using the Friday, Dec 11 4:00 p.m. ET hourly bar at $241.20. Average fill was $247.50, a $6.30 (2.61%) adverse difference from the decision reference.
- At 9:41 a.m. ET, SN sold all 516 shares using the same Friday bar/reference; average fill was $240.00. The recorded gross loss was $3,870 and reported commissions totaled $7.7142, for an estimated realized loss of $3,877.71.
- At 10:34 a.m. ET, CHTR bought 700 shares using the completed Monday 9:30 a.m. ET bar at $176.50; average fill was $176.47. At 11:00 a.m. ET it added 8 shares at an average fill of $178.49. The latest after-hours mark in the retained state was $174.61 and the bot held 708 shares.

### Root causes confirmed from the deployed worker and audit

1. **Historical-bar freshness was not enforced.** The adapter filtered out unfinished hourly bars but treated the latest completed bar as usable regardless of age or trading-session date. At Monday's open, Friday's last completed bar passed the completion check and drove a Monday order. Completion does not imply freshness.
2. **First-fill state was not persisted on the ordinary open-position path.** The deployed patch assigned the first-entry timestamp in memory, but wrote that field only in the short-position branch. A normal positive position therefore lost the timestamp on save. The next cycle had no timestamp with which to reject the pre-entry bar. Also, capital-plan allocation fills must initialize the same first-fill fields; protection cannot depend on the picker entry_pending flag.
3. **The deferred-plan BUY gate was applied too early.** The worker suppressed a BUY before processing entry_pending. The later entry-bounce branch could set BUY again, bypassing the deferred allocation hold. This explains how SN and CHTR ordinary buys proceeded while the plan was deferred.
4. **Plan reconciliation used config symbols rather than target symbols.** The applied live config intentionally retains exit-only names. Passing all config symbols into the capital-plan rebind therefore included P and CVNA and diluted the target across seven names.

### Fix sequence

#### 0. Contain Paper activity before the next session

- Pause the Paper worker timer until the stale-price, first-fill persistence, and BUY-gate fixes are deployed and verified.
- Read the Paper broker's open orders, positions, queue, active selection, and capital-plan status before resuming. Cancel or clear only orders/intents proven stale, and preserve broker-confirmed holdings.
- Do not reset holdings, wipe state, flatten positions, or copy Paper state into any other environment as part of this containment step.

#### 1. Define a strict price-observation contract

- Continue to use completed RTH hourly bars for this strategy. A price is eligible only if its bar belongs to the current US trading session, has ended, is timestamped, and is within the configured maximum age.
- At the open, before a same-session hourly bar has completed, return no signal price for that symbol. Do not fall back to Friday's close, a stored mark, or a stale close for live order decisions.
- Keep display marks separate from decision prices: an old mark may be displayed with its timestamp and stale label, but cannot drive a BUY or SELL.
- Persist bar start/end, session date, completion flag, age, source, and rejection reason. If any field cannot be validated, record stale_or_invalid_price and skip the strategy decision.
- Do not silently switch to intrahour quotes. If that behavior is desired later, define it as a separate strategy source with its own timestamp, freshness, and testing contract.

#### 2. Initialize first-entry protection from every actual fill

- Centralize position-fill handling so both ordinary strategy orders and capital-plan allocation orders share it.
- On the first positive fill from flat, persist filled quantity, weighted-average fill price, first-fill timestamp, order ID, and initial peak. Do this based on the actual flat-to-long broker position transition, not solely on a picker marker.
- On partial initial fills, protect only filled shares and update the weighted average as executions arrive. Keep the first-fill time/order lineage. A later top-up must not reset the existing position peak.
- On a trailing SELL, require a valid completed observation whose bar end is strictly after the first-fill timestamp. If not, skip the sell and leave peak/position state unchanged.
- Persist the same fields in the normal positive-position state row and test reload from disk before the next worker cycle.

#### 3. Make allocation status an authoritative order gate

- Derive the target allocation symbols from the active selection, filtering out exit_only entries. If no active selection is available, derive them from enabled, non-exit-only assets.
- Validate that a plan's symbol revision matches the active selection revision immediately before execution. If not, supersede and rebind the plan before any allocation order is formed.
- Apply the BUY hold after all strategy gates have produced a final candidate signal and immediately before intent creation/submission. No later entry-bounce, top-up, extra-pool, or queued-order path may restore a BUY while an allocation is scheduled, running, partial, or deferred.
- Keep protective strategy SELLs allowed while the plan waits. Tag them distinctly from allocation/rebalance sells.
- A deferred plan stays visible and blocks ordinary BUYs until it is explicitly resumed, superseded by a new picker selection, or cancelled. Record a specific reason and provide a clear recovery action; do not let a deferred plan be bypassed.
- Preserve the confirmed amount and currency across rebinds. Recompute the USD budget from a fresh FX snapshot when the replacement plan starts, then freeze that conversion for that plan ID.

#### 4. Make audit events sufficient to explain this incident class

- For every order decision, record account, worker-cycle ID, picker run/selection revision, capital-plan ID/status, symbol, signal and reason, position before order, decision price/source, bar interval/session/freshness, first-fill fields, peak before/after, stop threshold, target quantity, and sizing inputs.
- Append broker order status, filled quantity, weighted-average fill, commission, and slippage against the decision price.
- For rejected data, record the skipped decision and why; never report a Friday bar as a current Monday signal price.

#### 5. Validate and roll out to Paper only

- Add tests proving Friday's last bar is rejected for Monday decisions, no same-session completed bar means no order, and a fresh completed Monday bar is accepted.
- Add tests for first fills through both ordinary strategy and allocation execution, persistence after reload, partial fills, top-ups, and the post-entry sell boundary.
- Add tests proving an entry bounce cannot bypass a deferred-plan BUY gate, exit-only names never enter allocation targets, and a plan cannot execute against a stale selection revision.
- Replay the Dec 14 SN and CHTR cases as fixtures. SN must not buy from Friday's bar; a completed current-session entry may still buy if its bounce qualifies. CHTR's first entry and top-up should follow the selected policy and sizing rules.
- Run the full suite. Deploy to Paper only after it passes, verify an after-hours no-order cycle, then supervise the first regular-session cycle and confirm the logged price timestamp, plan status, fills, positions, and cash reconcile.
- Keep Live unconfigured. This incident does not authorize a real-money deployment.

### Exit criteria

- No order can use a prior-session hourly bar.
- A new long position cannot be sold from a bar ending at or before its first fill.
- First-fill fields survive state reload and exist for all entry paths.
- Deferred allocation state cannot be bypassed by any BUY path.
- Capital plans contain exactly the active non-exit-only target symbols and a matching selection revision.
- The SN replay produces no Friday-reference orders; all simulated fills and final positions reconcile.
