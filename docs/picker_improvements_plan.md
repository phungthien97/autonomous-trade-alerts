# Stock Picker Improvements Plan

This is a draft plan for improving automatic stock selection and adding a manual stock-list option. It is written for review; the choices below can be changed before implementation.

## The basic choice

The bot can get its **active trading list** in one of two ways. The automatic picker still runs and reports its results in both modes; manual mode changes which list controls trading, not whether picker research happens.

```mermaid
flowchart TD
    A[Picker runs on schedule] --> B[Shows recommendations for review]
    B --> C{Which list controls trading?}
    C -->|Automatic - default| D[Trade the picker list]
    C -->|Manual| E[Trade the user's list]
    E --> F[Picker recommendations remain visible]
    F --> G[User may review and switch to them]
```

Add a dashboard setting called **Stock source**:

| Choice | What it means |
|---|---|
| Automatic picker | The system researches stocks and its latest approved list controls trading. This is the default. |
| My stock list | The user enters the exact stocks the bot may trade. The picker keeps researching and shows recommendations, but does not change the active list automatically. |

Example manual list:

```text
Stock source: My stock list
Stocks: MSFT, AAPL, JPM
```

Manual lists may contain from one to five valid broker-supported US-listed stocks or ETFs. They do not need to be current S&P 500 constituents. When the user saves a list, validate the number of symbols, normalize symbols, remove duplicates, and confirm that every symbol is supported by the broker. If the list has fewer than one or more than five symbols, or contains an unsupported symbol, do not apply any of the list. Tell the user which symbols need to be re-entered; never silently drop them. A valid manual save takes priority over automatic mode: switch the source to Manual and cancel any pending automatic picker change before the worker can apply it.

The manual-list editor provides a search box of valid US-listed stocks and ETFs. Each search result shows its ticker, full company or ETF name, and exchange. The user selects search results instead of relying on exact typed tickers, reducing typing mistakes before list validation.

Automatic mode continues to research only the S&P 500 universe. If a stock in an active manual list later leaves the S&P 500, keep it in the manual list and continue trading it until the user edits the list.

Manual mode uses the same equal-sleeve allocation as Automatic mode: divide the available bot trading budget equally among the active manual stocks and ETFs, subject to the existing whole-share and never-borrow rules. Before accepting a manual list, confirm that every selected stock or ETF can buy at least one whole share from its actual equal sleeve after estimated fees. Reject the complete list if any one cannot; tell the user which selections need to change.

The manual list controls which stocks are eligible to trade. It does not change when the bot buys or sells: the bot still waits for its buy and sell signals. When the user saves a manual list, immediately run the same picker simulation for every entered stock: optimize the buy/sell settings from the prior week of hourly prices, then score them against the latest month. Use the best settings found for that stock. Show the settings and score to the user. The settings are chosen by the simulation; the user cannot overwrite them. A negative score does not block a valid manual list because the user is deliberately overriding automatic selection. The normal Saturday refresh continues after the list is active.

If the weekly picker simulation cannot produce usable settings for a manual stock, retry it first. If it still cannot produce usable settings by Monday at 9:00 AM Eastern, include a request in the Monday summary email asking the user to enter that stock's buy-bounce and sell-drop percentages. Show 2% to buy and 4% to sell as the suggested starting values. Limit either user-entered percentage to 1% through 15%, in 0.5% steps. This is the only case where the user can choose settings for a manual stock; successful simulations remain read-only. User-entered settings are temporary: the next successful weekly simulation replaces them automatically. A manual list is all-or-nothing: do not apply any part of it until every stock has simulation-selected settings or user-entered settings after a simulation failure.

For the immediate simulation triggered by saving a manual list, retry every 15 minutes. On a weekday during US market hours, make three total attempts. On a weekday outside US market hours, make ten total attempts. On a weekend, follow the regular weekend rule instead: retry every 15 minutes until Monday at 9:00 AM Eastern. If all allowed attempts fail, leave the current active list unchanged and ask the user to enter settings for each unresolved stock. Once the user has supplied settings for every unresolved stock, apply the complete manual list at the next available US market session.

Send an immediate email when a manual list is blocked because it needs user-entered settings, and another when a manual list is queued or applied. These manual-action emails are separate from the single Monday weekly summary.

Example: the user enters MSFT, AAPL, and JPM. The app gets the prior week and latest month of hourly prices for each stock, simulates different buy/sell percentages on the prior week, and might show:

| Stock | Suggested buy after bounce | Suggested sell after drop | Latest-month score |
|---|---:|---:|---:|
| MSFT | 2.5% | 4.0% | +$8 on a $333 sleeve |
| AAPL | 3.0% | 5.0% | +$5 on a $333 sleeve |
| JPM | 2.0% | 3.5% | -$2 on a $333 sleeve |

These are example numbers only. The user can review the results, but cannot change the settings selected by the simulation. The simulation uses recent history; it does not promise that the settings will make money next month.

```mermaid
flowchart TD
    A[User enters manual stock symbols] --> B[Get prior-week and latest-month hourly prices]
    B --> C[Try buy and sell settings on prior week]
    C --> D[Score selected settings on latest month]
    D --> E[Show selected percentages and result]
    E --> F[Save simulation settings with manual list]
    F --> G[Bot uses saved settings for that stock]
```

In manual mode, each scheduled picker run still creates a reviewable recommendation with its results and reasons. It must not replace the manual active list or queue a rotation on its own. Keep the latest recommendation available until the next weekly picker run replaces it. The user can review a recommendation and choose **Use this picker list**; that explicit action changes the active source to Automatic and applies the list at the next available US market session. Do not send an immediate email for this dashboard action. From then on, future weekly picker runs control the bot again. The user can also keep the manual list. Switching the Stock source to Automatic without selecting a fresh result uses the latest successful picker result and applies it at the next available US market session.

## How a changed list takes effect

Apply a changed list by comparing the old and new lists. Keep a stock that appears in both lists and immediately update its settings. Sell every stock removed from the list at the next available US market session, even if its normal sell signal has not fired. Add only new stocks, which must pass the existing SMA20 first-buy check and then receive a normal buy signal before entering. This includes VOO when it becomes the automatic fallback. A manual-list change is queued and applied immediately when the worker is in US market hours. If the user saves it outside US market hours, apply it at the next US market opening; do not send after-hours orders.

Before saving a manual list or switching the source to Automatic, show a short confirmation screen. It lists stocks that will be kept, sold, and added, shows the approximate current dollar value of every holding that will be sold and the planned equal dollar allocation for every added stock or ETF, shows each added stock or ETF's calculated buy and sell percentages, notes any setting changes for kept stocks, and states when the change will apply. The user confirms this summary before the app queues the change.

```mermaid
flowchart TD
    A[User saves manual list or approves a picker recommendation] --> B[Compare old and new lists]
    B --> C[Keep shared stocks and update their settings]
    B --> D[Sell removed stocks]
    B --> E[Start watching added stocks]
    E --> F[Buy added stocks only when each has a valid buy signal]
```

Example: the current list is MSFT, AAPL, SMH and the new list is MSFT, JPM, COST. The bot keeps its MSFT holding and changes MSFT to its newly calculated settings. It sells AAPL and SMH. It then watches JPM and COST; it does not buy them merely because they were added, since each still needs a buy signal.

## How the automatic picker should work

Keep the current one-week optimization and one-month score. The picker runs every week instead of every two weeks, and it uses repeated past results to make a stronger stock-selection decision.

Each weekly automatic run uses the prior calendar week of hourly prices to choose the buy-bounce and sell-drop settings. It then checks those settings over the following latest calendar month of hourly prices. After-fee and buy-and-hold results remain in the report. The automatic list uses the improved selection rules below and still contains no more than five stocks.

```mermaid
flowchart TD
    A[Weekly picker run, in either stock-source mode] --> B[Start with S&P 500 stocks]
    B --> C[Use prior 1 week to choose settings]
    C --> D[Test those settings on latest 1 month]
    D --> E[Repeat the same test across 6 months]
    E --> F[Apply qualification and ranking rules]
    F --> G[Save recommendation and show it for review]
    G --> H{Is automatic mode active?}
    H -->|Yes| I[Queue recommendation under normal rules]
    H -->|No, manual mode| J[Keep manual active list; wait for user approval]
```

### 1. Use the current one-week optimization and one-month score

For each S&P 500 stock, use hourly prices from the calendar week immediately before the score period to choose the buy and sell settings. Then test those settings on the latest calendar month. This preserves the current trading strategy and runs it weekly; the automatic stock-selection rules add the repeated six-month checks below.

```mermaid
flowchart LR
    A[Prior 1 calendar week] --> B[Try buy and sell settings]
    B --> C[Choose the best setting]
    C --> D[Latest 1 calendar month]
    D --> E[Score that setting after fees]
```

The existing one-week optimization and one-month after-fee score remain unchanged. The selection decision improves by checking whether each stock has worked repeatedly, rather than selecting it only because it did well in the latest month.

### 2. Improve stock selection with repeated past tests

For every S&P 500 stock, repeat the existing process over several earlier months:

1. Use the week before a past month to choose its buy/sell settings.
2. Score those settings over that past month.
3. Record the result after fees and its edge against buying and holding the same stock.

Use six consecutive calendar months for these tests. The newest test includes the current calendar month through the Saturday picker run, and the other five are the preceding consecutive months. Each month has its own immediately preceding calendar week for the optimization step.

This does not change the trading strategy. It simply gives the picker more evidence before it decides whether a stock deserves a place in the automatic list.

```mermaid
flowchart LR
    A[Past week] --> B[Choose buy and sell settings]
    B --> C[Score following month]
    C --> D[Repeat across earlier months]
    D --> E[Keep stocks that work repeatedly]
    E --> F[Rank the final automatic list]
```

Example: Stock A made +10% in the latest month but lost money in four of the six historical tests. Stock B made +4% in the latest month and had positive results in four of six tests. The improved picker can prefer Stock B because its result is more repeatable.

The improved selector uses price history and the bot's simulated trading results. It does not use earnings dates, sector, or stock-to-stock similarity. Market capitalization is used only as the agreed exact-tie breaker. Every simulation uses the live bot's whole-share rule, current bot trading budget, and estimated IBKR fees and market-order slippage; it cannot use fractional shares or a fixed $1,000 test amount. Use a fixed five-sleeve simulation amount: current trading budget divided by five for every automatic candidate, even if fewer than five stocks eventually qualify. Skip a stock for that week if its fixed sleeve cannot buy at least one whole share. It uses the last six months of repeated results to decide which stocks qualify and how to rank them. Skip a stock for that week if it lacks reliable data for all six historical monthly tests. A stock must make money after fees in at least four of those six monthly tests, its compounded after-fee percentage return across all six must be positive, and its latest one-month after-fee result must be positive. Compounding means a loss in an earlier month reduces the value carried into later months. Buy-and-hold comparisons remain visible in the report, but are not qualification rules. Do not disqualify a stock for a single large loss or drawdown; a fast rebound can still produce a qualifying compounded result. Rank qualifying stocks by their compounded after-fee percentage return across the six months. Only when two compounded returns are exactly equal, rank the stock with more profitable months first. If both values are exactly equal, rank the company with the higher market capitalization first. If market-cap data is unavailable or still tied, use alphabetical ticker order. The picker still chooses no more than five stocks. The live settings for a selected stock continue to come from the most recent one-week optimization.

Use the configured IBKR fee schedule and one combined slippage assumption for both buys and sells before a simulated or live order. The commission plan must reflect billed account evidence rather than the desired pricing tier: missing or ambiguous evidence uses the conservative IBKR Pro Fixed model, while weekly calibration may persist Tiered only after at least two distinct terminal fills unambiguously match that published plan. After every broker-paper or live fill, record the actual fill price and billed commission/fees. Compare those actual values with the simulation assumptions and review the fee/slippage model weekly. When a week has at least two actual fills, automatically set the following week's combined slippage assumption to the median slippage measured from those fills. If it has fewer than two fills, keep the previous slippage assumption.

Use the weekly top-five qualifying list whenever it changes. Shared holdings remain in place with refreshed settings, while removed stocks sell and added stocks wait for their first-buy rules. If one to four stocks pass the improved selection rules in an automatic weekly run, trade only those stocks; do not add VOO to fill unused slots. Split the full trading budget equally among the passing stocks, so one passing stock receives the full budget. If no stocks pass, do not keep the prior automatic stock list. Queue a safe rotation: sell the current automatic holdings, then make `VOO` the automatic list. Calculate VOO's buy/sell settings through the same weekly one-week optimization and one-month score process. VOO is a special fallback and is not required to be an S&P 500 constituent. If VOO cannot get usable settings by Monday at 9:00 AM Eastern, cancel the fallback for that week and keep the previous automatic list and settings.

### 3. Refresh settings every week

Run the picker every Saturday in both modes. It prepares the automatic recommendation and refreshed manual-stock settings from the latest available closed hourly bars, using the prior one-week optimization and latest one-month score. Apply the resulting automatic list or manual settings when the US market opens on Monday at 9:30 AM Eastern. In Automatic mode, each successful weekly result follows the existing queue-and-apply process without a dashboard confirmation. In Manual mode, the stock symbols remain the user's choices, while each manual stock receives fresh buy/sell settings from this weekly picker simulation and applies them automatically at Monday 9:30 AM without a dashboard confirmation. The automatic picker still saves its separate recommendation for review.

When a weekly refresh changes settings for a stock that is already held, apply the new settings on the first worker cycle after Monday's US market open. Keep the stock's existing peak or trough state; only the percentage used to decide its next buy or sell changes. For example, if a held stock has a peak of $110 and the new sell-drop setting changes from 4% to 3%, its next sell trigger changes immediately from $105.60 to $106.70.

Send one picker email every Monday at 9:00 AM Eastern. Do not send picker emails on Saturday or for individual retry attempts. This email is the final weekend summary and must state whether anything will apply at the 9:30 AM market open.

The Monday summary is a detailed report. It includes the active source (Automatic or Manual), the current list, the proposed automatic list and changes, the exact buy-bounce and sell-drop percentages for every active stock, any refreshed manual settings and their previous values, the one-week optimization and one-month score dates, and any failure or user action required. It also shows the current slippage assumption, the week's measured median slippage, the number of fills used, whether the assumption changed, and the previous week's actual total IBKR commissions and fees. During Manual mode, also include the top five automatic-picker candidates with their settings, strategy returns, and edges against buy-and-hold. Mark these candidates as review-only; they do not change the manual list unless the user chooses **Use this picker list**. Include the VOO fallback when used. Send the email even if the weekly result made no changes.

If the Saturday picker run cannot finish because broker or price data is unavailable, keep the active stock list and settings from the last successful run. Retry the picker every 15 minutes until Monday at 9:00 AM Eastern. A failed or incomplete run must never replace a valid active list, manual settings, or a valid pending automatic selection.

The same retry rule applies to manual-stock settings. If even one manual stock cannot be simulated, retry every 15 minutes until Monday at 9:00 AM Eastern. Do not apply a partial manual refresh. Keep the last valid settings for every manual stock until a complete new refresh succeeds. For a newly submitted manual list with no prior settings, wait until every stock has settings before applying any of the list.

If no retry succeeds by Monday at 9:00 AM Eastern, state in the Monday summary email that the weekly picker failed and that the bot is continuing with its previous valid list and settings. Also show this status on the dashboard.

```mermaid
flowchart TD
    A[Weekly picker run] --> B[Create automatic picker recommendation]
    B --> C{Which mode is active?}
    C -->|Automatic| D[Use existing queue-and-apply process]
    C -->|Manual| E[Keep user stock symbols]
    E --> F[Refresh settings with weekly picker simulation]
    F --> G[Show automatic recommendation for review]
```

## What should appear in the dashboard

In manual mode, show the active manual list, the simulated settings for each manual stock, and the latest automatic picker recommendation:

```text
Stock source: Manual
Current list: MSFT, AAPL, JPM
MSFT: buy after +2.5% bounce; sell after -4.0% drop (refreshed weekly by picker simulation)
AAPL: buy after +3.0% bounce; sell after -5.0% drop (refreshed weekly by picker simulation)
JPM: buy after +2.0% bounce; sell after -3.5% drop (refreshed weekly by picker simulation)
Latest picker recommendation: MSFT, JPM, XOM
Picker result: strategy return and edge after estimated costs
Action: Use this picker list | Keep my list
```

In automatic mode:

```text
Stock source: Automatic
Current list: MSFT, JPM, XOM
Why these stocks: current picker strategy return and edge after estimated costs
```

When no ordinary stock passed, the automatic view should instead say:

```text
Stock source: Automatic
Current list: VOO
Reason: no S&P 500 stock passed this week's picker rules
```

For each automatic candidate, show its strategy return, its edge against buy-and-hold, its chosen buy setting, and its chosen sell setting.

## Suggested saved settings

Store the stock source, the manual list and its per-stock settings, and the details of the latest automatic selection. For example:

```json
{
  "stock_source": "automatic",
  "manual_symbols": ["MSFT", "AAPL", "JPM"],
  "manual_stock_settings": {
    "MSFT": {"buy_rise_pct": 2.5, "sell_drop_pct": 4.0, "source": "weekly_picker_simulation"},
    "AAPL": {"buy_rise_pct": 3.0, "sell_drop_pct": 5.0, "source": "weekly_picker_simulation"},
    "JPM": {"buy_rise_pct": 2.0, "sell_drop_pct": 3.5, "source": "weekly_picker_simulation"}
  },
  "selection_created_at": "timestamp",
  "selection_reason": "automatic picker",
  "selection_metrics": "latest test results"
}
```

The dashboard should make it clear which source currently controls trading, while keeping the latest picker recommendation available to review either way. Show only the newest picker report in the dashboard; do not add a historical report browser.

## Decision History tab

Add a **Decision History** tab to the dashboard. The Picker tab remains focused on the newest picker report, while this new tab shows the full record of decisions made by the bot.

Each history row should show the time, stock, stock source (Automatic or Manual), price, current buy/sell settings, decision, and plain-English reason. Record only meaningful decisions and state changes, rather than every routine five-minute wait check. Record events such as:

- a BUY, SELL, queued order, fill, partial fill, rejection, or cancellation;
- no action because the bot is waiting for its buy or sell trigger;
- a blocked first buy because the stock is below its SMA20;
- a setting update, stock-list addition, stock-list removal, or switch between Manual and Automatic mode;
- a picker result, VOO fallback, retry, failed refresh, or user-entered emergency settings.

Example rows:

| Time | Stock | Decision | Reason |
|---|---|---|---|
| Mon 09:31 ET | MSFT | Settings updated | Buy +2.0% to +2.5%; sell -4.0% to -3.0% |
| Mon 10:05 ET | JPM | No buy | Price is below its SMA20 |
| Tue 11:00 ET | AAPL | BUY filled | Price rose 2% from its running low |
| Sat 12:15 ET | Picker | Recommendation ready | MSFT, JPM, XOM selected for review |

Store this as an append-only decision log so it survives worker restarts. Keep a rolling two years of history, removing entries older than two years as part of normal log maintenance. The dashboard should support filters for date range, stock, decision type, and Automatic versus Manual source.

## Suggested build order

1. Add the Automatic / My stock list setting.
2. Let the user enter and validate a manual list.
3. Change the automatic picker schedule from every two weeks to every week; retain its current one-week optimization and one-month score.
4. When a manual list is saved, immediately run the same one-week optimization and one-month score for every entered stock before applying the list.
5. Retry an immediate manual-list simulation every 15 minutes: three total attempts during weekday market hours, ten total attempts during weekday after-hours, or through Monday 9:00 AM Eastern on weekends.
6. For each active manual stock, run the same one-week optimization and one-month score every Saturday, then save the selected settings.
7. Save the simulation-selected settings with the manual list; display them as read-only unless the simulation fails.
8. Keep scheduled automatic picker research running in both modes and save each result as a reviewable recommendation.
9. In manual mode, prevent automatic picker results from changing the active list unless the user approves one.
10. Apply approved or automatic list changes using the existing sell-old, then enter-new process.
11. Show active list, manual stock settings, automatic recommendations, results, and simple reasons in the dashboard.
12. Run the weekly process in broker-paper mode before using it to control live selection. There is no fixed trial length; keep it in paper mode until the user is satisfied with the observed results.

## Decisions to review

- Automatic fallback ETF: `VOO`.
- Send one Monday 9:00 AM Eastern summary email for every weekend. It is the final retry cutoff and states what will apply at the 9:30 AM market open.

