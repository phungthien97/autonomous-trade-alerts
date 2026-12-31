# Current system architecture

## In plain language

The picker studies stocks and prepares a recommended list. The account's selected source decides which list is active: Automatic uses the picker list; Manual uses only the list entered by the user. Both can be reviewed in the dashboard.

The worker checks each active stock every five minutes. It reads account positions and cash, gets current regular-session prices, applies the stock's buy/sell settings, checks the budget and safety rules, and submits an order only when the rules allow it. Orders and meaningful decisions are saved to that account's history. New audit rows may include additive `actor`, `cause`, and `initiated_by` metadata; the dashboard also labels legacy rows with clearly marked inference rather than rewriting history. Repeated unchanged status rows are grouped only at display time, while capital-plan status writes are limited to transitions and periodic heartbeats. Outage rows distinguish expected maintenance/data windows from abnormal or reviewable outages without weakening fail-closed recovery.

## Main flow

```mermaid
flowchart TD
  Picker[Weekly picker simulation] --> Review[Newest result and settings]
  Review --> Choice{Account source}
  Choice -->|Automatic| Auto[Use selected picker list]
  Choice -->|Manual| Manual[Keep user's chosen list]
  Auto --> Active[Account active list and settings]
  Manual --> Active
  Active --> Worker[Worker checks prices every 5 minutes]
  Worker --> Rules[Signal, whole shares, fees, budget, market hours]
  Rules -->|No order| Wait[Save decision or waiting-state change]
  Rules -->|Order allowed| Broker[Paper or Live IBKR Gateway]
  Broker --> History[Save order, fill, fee, and outcome]
  Wait --> Dashboard[Account dashboard and Decision History]
  History --> Dashboard
  Picker --> Dashboard
```

## Account boundaries

Each configured bot account is identified by its IBKR account ID. Its cash budget, live settings, picker results, order queue, risk state, and history are stored under that account's state folder. The display name is only a label.

The all-account page summarizes accounts. An account's own page controls that account. Paper and Live are separate deployments with separate Gateway logins, ports, credentials, and state roots; the dashboard displays the environment and cannot switch it.

## Picker rules

The automatic picker considers S&P 500 stocks. It uses six monthly tests and keeps a stock only when at least four months are profitable, compounded return is positive, and the most recent month is positive. It ranks passing stocks by compounded return, then applies the agreed tie-break rules. It selects at most five. Same-stock buy-and-hold edge is reported as a diagnostic of active-trading drag, but it is not a qualification or exclusion rule.

The buy/sell settings come from an optimization using the latest one week of hourly prices. Manual stocks also receive settings from the latest one-week simulation, while the picker continues producing a recommendation for review.

## Allocation and orders

The budget is a hard maximum. The bot plans equal base positions using whole shares and estimated costs. Unused money sits in one shared pool. When a normal bounce signal appears, the worker checks active stocks in priority order and can buy one extra whole share for the first eligible stock it can afford. It does not sell that extra share merely to reshuffle priority.

A normal sell keeps the base portion's proceeds reserved for that stock and returns the extra-share portion to the shared pool, subject to the budget ceiling. Orders are regular-session only. The worker checks fresh account state before acting and records fills and commissions reported by IBKR.

## Recovery and notices

When a broker outage is detected, the worker records it. After reconnection, it cancels pre-outage queued orders, confirms cancellation, reads fresh prices and positions, and recalculates. It does not trade while recovery is incomplete. Picker refresh retries follow the weekday/weekend schedule in the plan. One combined email is prepared for Monday at 9:00 AM Eastern.
