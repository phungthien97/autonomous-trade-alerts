# Trading Decision Review

This file records the questions raised while reviewing the Paper bot's Dec 3, 2026 decisions, the evidence found, proposed fixes, and remaining uncertainty.

> Implementation note (Dec 3, 2026): Proposed fixes in this review have been applied to the Paper code and deployed. The six focused test files passed (56 tests). The full repository test suite was not run.

## CSGP — Dec 3, 2026

### 1. Why were the morning CSGP orders cancelled?

**Finding:** The worker recorded orders 2234 and 2256 as `cancelled`, with no fills. Order 2234 was marked cancelled about five seconds after submission; order 2256 was also marked cancelled soon after submission. This timing rules out the bot's 45-second timeout as the cause of the first cancellation.

**Root cause:** The bot records only the final IBKR status, filled quantity, remaining quantity, and average fill price. Its IBKR adapter does not preserve the broker's cancellation message or associated API error. Therefore the local audit cannot tell why IBKR cancelled these orders. The actual broker-side reason remains unknown from the retained records.

**Follow-up:** Capture IBKR order status details and API error messages with each cancellation. If IBKR provides no reason, record that explicitly.

**Proposed solution:** When submitting an order, attach an IBKR error-event listener and save messages that match its order ID/request ID. Also save the final `Trade.log` entries and full terminal order status. Show the cancellation reason in the bot's audit history; when no broker reason exists, show “IBKR did not provide a reason.”

### 2. Why did the bot repeatedly sell small amounts of CSGP after the 10:01 buy?

**Finding:** The confirmed $900,000 CAD budget change created an allocation plan. The plan remained `partial` while other sleeves waited for bounce buys. The worker calls the scheduled allocation again on each cycle while the plan is `partial`; each call uses fresh positions and prices. The equal-allocation planner sells any sleeve whose current value is above its freshly calculated target.

**Root cause:** The pending budget-allocation plan kept rebalancing on every worker cycle. As prices and FX moved, CSGP was repeatedly recalculated as slightly over target, prompting small trims. The bot was enforcing the open budget plan, not waiting for the active stock list to change.

**Rule fit:** This behavior conflicts with the stated preference to rebalance only when the active stock list changes, unless a user-confirmed budget change is also intended to trigger repeated rebalancing until the plan completes.

**Proposed solution:** Make an immediate budget change create one fixed allocation job with its target budget, symbol list, and FX rate saved at confirmation. Calculate required sells once. If a sell fails or only partly fills, retry only its unfilled quantity; do not create new sell quantities because prices or FX changed slightly. While buys wait for their bounce signal, retry only eligible buys. A new equal-sleeve rebalance should otherwise start when the active stock list changes.

### 3. Why did the dashboard say CSGP was held after the 3:40 full sell?

**Finding:** The 3:40 sell filled all 3,827 remaining CSGP shares. A later direct IBKR position query showed no CSGP shares; the same account held GNRC, HCA, and REGN. The account's saved bot state also showed CSGP shares as zero. The dashboard status code builds its positions table from saved state.

**Root cause:** No persistent position-state error was found: both IBKR and the saved account state said CSGP was flat. The reported dashboard display could not be reproduced from the captured state, so a stale browser view or a different/older dashboard response is possible, but not proven.

**Follow-up:** If the dashboard still shows CSGP, capture its timestamp and refresh the account page while comparing the displayed row with the account's latest saved state and IBKR position.

**Proposed solution:** Keep the broker position snapshot as the source for the dashboard's share count. Refresh the saved position after every fill and worker cycle, and show when that snapshot was taken. If it is stale or IBKR is unreachable, label the holdings as stale instead of showing them as current.

## GEHC — Dec 3, 2026

### 4. Why did the first GEHC buy pass the 1% bounce rule?

**Finding:** At 9:35 a.m., the decision price was $83.33 and the reported 20-hour low was $83.16, a rise of about 0.20%. A 1% rule requires about $83.99. The active picker setting and order audit both store `buy_rise` as `0.01` (a fraction meaning 1%).

**Root cause:** The first-entry path passes `flags.buy_rise / 100` to the bounce check even though the stored picker value is already a fraction. That turns 1% into 0.01%. The logged price clears the wrongly reduced threshold, so the buy was allowed too early. This is a confirmed code-level unit-conversion error.

**Proposed solution:** Treat picker settings as fractions everywhere in the entry check: pass `flags.buy_rise` directly, without dividing by 100. Add boundary checks showing that a 1% rise from $83.16 requires at least $83.9916, and that a 5.5% rise from $219.42 requires at least $231.4881.

### 5. Did GEHC's 9:45 sell use a peak from before the buy?

**Finding:** The 9:30 flat-position decision already had a peak of $84.60. With the 2.5% sell setting, that produces a trigger of about $82.49. At 9:45, the decision price was $81.89, so the sell triggered and all 675 shares sold at an average of $81.64. If the peak had started at the 9:35 signal price of $83.33, the trigger would have been about $81.25, and $81.89 would not have triggered a sell.

**Root cause:** The seeded first-entry path sets the BUY signal but does not reset the strategy peak to the entry price. After the fill, it saves the old peak of $84.60. The next cycle therefore applies the trailing sell rule to a peak from before GEHC was held. This is a confirmed state-transition bug and likely caused the early exit.

**Proposed solution:** When a flat symbol first gets a filled BUY, initialize its holding peak from the actual average fill price (or weighted average fill price for a partial fill). Apply the sell-drop rule only to highs recorded from that point forward. Keep the existing peak when adding shares to a position that was already open.

### 6. Why was the GEHC buy only about $55,600 instead of about $126,200?

**Finding:** The 675-share order was expected at $83.33 ($56,248) and filled at an average $82.39 ($55,613). The five-sleeve target after the budget increase was about $126,200.

**Root cause:** The sizing code computes the remaining buy pool from fresh broker positions and invested value, then subtracts `inflight_buy_usd`. It also adds orders with status `filled` to that in-flight amount. A prior filled order is therefore represented once in current positions/invested value and again as an in-flight reserve when sizing a later symbol. This double-counting reduced the pool for GEHC. The audit does not store the per-order pool, so the exact intermediate cap cannot be reconstructed, but the code path and resulting order size align with this cause.

**Proposed solution:** Count filled shares only through the broker's current positions. Reserve cash only for the still-unfilled portion of open orders; for a partial order, reserve only its remaining quantity. Do not subtract a filled order again as in-flight cash. Record the pool and share cap used for each order so the target can be checked later.

## GNRC — Dec 3, 2026

### 7. Why did the first GNRC buy pass the 5.5% bounce rule?

**Finding:** At 9:35 a.m., GNRC was $230.00 versus a reported 20-hour low of $219.42, a rise of about 4.82%. A 5.5% rule requires about $231.49. The active picker setting was stored as `0.055`.

**Root cause:** The same first-entry path divides the already fractional picker setting by 100, turning 5.5% into 0.055%. $230.00 clears that incorrect threshold. This is the same confirmed unit-conversion error as GEHC.

**Proposed solution:** Apply the same fraction-unit fix as GEHC. GNRC must wait until at least $231.4881 if the seed low is $219.42 and the setting is 5.5%.

### 8. Was the 487-share GNRC order the right target after the budget increase?

**Finding:** At the $230 order reference, 487 shares equal $112,010; the fill at an average $233.25 cost $113,593. The confirmed post-change budget was about $631,061 USD, or about $126,212 per five-stock sleeve. The order was therefore roughly $12,600–$14,200 below target. At the order reference price, 548 shares would have been needed to get close to the target.

**Root cause:** The amount was too small for the new target. The same-cycle double-counting of already filled buys described for GEHC is present in the GNRC sizing path and is a strong explanation for an undersized later order. Also, $112,010 is close to the old per-sleeve target ($112,242), but the order audit does not record the sizing pool or cap. The retained records therefore do not prove which of these inputs set the final 487-share quantity.

**Proposed solution:** After fixing the shared buy-pool accounting, size GNRC from the allocation job's confirmed $631,061 USD budget divided across the five active sleeves, using a fresh execution price and available cash. At the $230 reference price, 548 whole shares are needed to get near the $126,212 target; if the bot cannot safely afford that amount, it should record the exact limiting cash or reserve calculation and retry the remaining target when the buy rule permits.

**Follow-up:** Record the budget, investable pool, reserve amounts, active/long/flat counts, equal target, and final share cap used for every buy decision. This will allow exact order sizing to be verified from the audit.

## Cross-solution compatibility review

The proposed fixes do not require opposing trading rules, but they share state and need these boundaries:

- **Allocation retries and buy sizing:** Use one confirmed budget, ticker list, and FX rate for the allocation job. Use fresh prices and broker positions to calculate safe share quantities, but do not let mark changes create new sell quantities on every retry. Retry the remaining quantity of an existing order only when it did not fill fully.
- **Bounce rules:** The 20-hour-low bounce applies to a stock's first entry. A top-up to an existing position must continue to use its separately defined top-up bounce rule. Fixing the first-entry percentage conversion must not silently change the top-up rule.
- **Sell peak:** Set the peak when the first shares actually fill. A partial fill for that initial order uses its actual average fill price. Later top-up buys must keep the existing holding peak; they must not reset it.
- **Order reservations:** Filled quantities belong in broker positions and invested value. Only open, unfilled quantity is an in-flight reserve. Partial fills count the filled part as a position and reserve only the remaining part.
- **Dashboard freshness:** Show broker-confirmed shares with the timestamp of the position snapshot. If the broker cannot be checked and the saved snapshot is stale, label it stale rather than presenting it as current.
- **Audit data:** Cancellation details and buy-size calculations are reporting additions. They should explain decisions without changing order eligibility or quantities themselves.

No direct conflict was found after applying these boundaries. The main overlap is that items 6 and 8 need one shared buy-pool fix, while item 2 defines when the allocation job may retry that corrected sizing.
