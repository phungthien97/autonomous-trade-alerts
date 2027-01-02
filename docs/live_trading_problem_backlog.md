# Live Trading Problem Backlog

Created: 2026-12-29

Evidence baseline: direct read-only inspection of the OVH Paper deployment at
`15.235.62.2:/opt/autonomous-trade-alerts`, account `DUR235447`, around
2026-12-29 17:30 UTC. This included systemd state, worker journals, live state,
capital-plan state, audit events, picker files, a read-only IBKR API connection,
and a direct TCP connectivity check.

## How to use this backlog

- Work on one numbered problem at a time.
- Do not edit the remote deployment directly as the primary fix workflow.
  Reproduce locally, add tests, commit, then deploy deliberately.
- Check off a problem only after its acceptance criteria pass in the Paper
  deployment and the relevant regression tests are committed.
- If a fix changes order behavior, validate first in an after-hours/no-order
  cycle and then in a supervised Paper regular-hours cycle.

Priority meanings:

- **P0 — Critical:** security exposure or trading-state correctness problem.
- **P1 — High:** can cause wrong orders, unmanaged risk, or unsafe operations.
- **P2 — Medium:** design/economic/observability problem that should be fixed
  before real-money use.
- **P3 — Low:** operational hygiene or maintainability issue.

## Quick status summary

| # | Priority | Status | Problem | Current note |
|---:|---|---|---|---|
| 1 | P0 | Done | Public IBKR API exposure | Firewall fixed, persistent, and verified. |
| 2 | P0 | Done | Worker state overwrite | Allocation-time state now survives worker saves; the separate external-control overwrite race is tracked in item 19. |
| 3 | P0 | Done | First-entry protection initialization | Fixed for capital-plan/direct future fills and FTNT/PANW repaired; the queued-entry bypass is tracked in item 18. |
| 4 | P1 | In progress | Allocation first-entry vs top-up bounce logic | Live first-entry path verified; a real top-up deficit has not yet occurred for final validation. |
| 5 | P1 | Done | Capital-plan order counting/cap semantics | Live allocation orders now share the daily counter/cap; queued-order cap bypass is tracked in item 18. |
| 6 | P1 | Done | Remote deployment not reproducible from git | Split source/state/secrets layout deployed from clean git; exact-commit rollback tested. |
| 7 | P1 | In progress | Strategy economics/whipsaw losses | Controlled $10k whole-share Paper baseline is active; offline multi-window matrix evidence is documented; forward validation and operator review are pending. |
| 8 | P1 | Done | Dollar targets conflict with share targets | Fixed-share 800k CAD Paper allocation completed with aligned targets; queue bypass and market-order slippage limits are tracked in items 18 and 27. |
| 9 | P1 | Done | Mixed allocation price-source freshness | Confirmed hourly/minute oracles are separated for normal allocation sizing; queued orders bypass that guard as tracked in item 18. |
| 10 | P2 | Done | Bounce gate before zero-quantity completion | Fixed, deployed, verified, and closed. |
| 11 | P2 | Done | Picker may select negative-edge names | Edge is confirmed diagnostic-only; reporting now labels the policy and cost evidence. |
| 12 | P2 | Done | Misleading currency/equity labels | Native/USD state semantics, dashboard reconciliation, and legacy equity artifact annotations are deployed. |
| 13 | P2 | Done | Audit/event noise and misleading semantics | Explicit causality, duplicate grouping, transition/heartbeat logging, and outage classification are deployed and production-read-path verified. |
| 14 | P2 | Done | IBC auto-accepts incoming API dialogs | Corrected wrapper deployed; controlled restart verified `reject`, localhost API access, untrusted rejection, and worker recovery. |
| 15 | P3 | Done | CRLF deployment scripts | LF is enforced and Linux deployment/status/health tooling is validated. |
| 16 | P3 | Done | Large picker artifacts/no retention control | Compact/detail artifact split, verified VPS migration, and weekly automated retention are implemented. |
| 17 | P2 | Done | Baseline benchmark FX/intraday reporting can mislead | Independent FX preference, broker-FX diagnostics, and preliminary same-session benchmark labeling are deployed and production-verified. |
| 18 | P0 | In progress | Queued outside-RTH orders bypass execution controls | Conservative queue-expiry fix is deployed and the first post-deploy cycle is healthy; natural production expiry evidence is still pending. |
| 19 | P1 | **Complete** | Control-plane writes are serialized/merged | Locking, patch-only config writes, state three-way merge, and consistency fail-closed behavior are deployed. |
| 20 | P1 | Done | New-account budget can seed to full account cash | Approved setup budgets are written before activation; broker modes fail closed when missing; explicit zero is full-exit. Deployed and smoke-verified. |
| 21 | P1 | Done | Paper/live account-type validation is incomplete | Endpoint/account identity now fails closed before order-capable paths; production attestation verified. |
| 22 | P1 | **Complete** | Safety-critical file writes are atomic/recoverable | Central durable writes, backups, corruption incidents, and fault-injection tests are implemented and deployed. |
| 23 | P1 | **Complete** | Manual/maintenance actions can race in-flight orders | Shared maintenance locking, natural worker drain, broker quiescence checks, scoped cancellation drain, and deployment/Gateway coordination are implemented and deployed. |
| 24 | P2 | **Complete** | Finite service timeouts are deployed | Worker/picker/health oneshots now have finite start timeouts; timeout kills write durable evidence and send distinct email alerts; controlled production probe verified recovery. |
| 25 | P2 | **Complete** | Alert cooldowns are account/incident-scoped and success-based | Failed sends no longer start suppression; structured scoped cooldown state and controlled production smoke are deployed. |
| 26 | P1 | Done | Host/dashboard hardening is deployed | SSH password auth is disabled, fail2ban and Tailscale operator identity are deployed; passwordless sudo is removed and service control is narrowly polkit-scoped. |
| 27 | P2 | Done | Hard budget is protected by cost-capped BUY limits | BUYs use cost-aware regular-hours limit orders; adverse movement cancels/retries instead of chasing, with operator-facing limits documented. |
| 28 | P1 | **Complete** | Capital-plan crash recovery is deployed | Stale `running` plans are quarantined for review; retry requires operator review plus zero open broker orders; production probe verified. |
| 29 | P3 | Done | Registry budget display is stale/misleading | Registry setup budgets are explicitly labeled as metadata and never presented as the active hard cap. |
| 30 | P1 | Done | Fee model assumed Tiered while fills are billed Fixed | Conservative Fixed default, billed-fill plan inference, production calibration, and fee double-count correction are deployed and verified. |
| 31 | P0 | Done | Deployment/recovery regression cluster | Deployment drains Gateway health, fails closed on service-control failure, blocks pre-existing/unverifiable open orders, preserves outage start, and serializes capital-plan execution transition. |
| 32 | P0 | Done | Manual order pause invisible to Gateway health | Manual maintenance now writes/restores worker pause coordination correctly; production smoke verified. |
| 33 | P0 | Done | Unverified cancellation reported as cancelled | Cancel uses original order object, preserves truthful submitted state, and keeps broker-reported unfilled quantity. |
| 34 | P0 | Done | Manual/capital loops missed mid-execution disable | Manual/capital order submissions now re-read the atomic trading gate immediately before each order. |
| 35 | P2 | Done | Manual-order state persistence uses merge-based writes | Manual/capital state publication now uses lock-serialized three-way merges, conflict audit evidence, and immediately durable order counters. |
| 36 | P3 | Done | Gateway-health restart serialized with manual maintenance | Recovery confirms zombie probes, defers behind live order maintenance, and uses an explicit bounded breakglass rather than blindly blocking or racing. |
| 37 | P2 | Done | Deployment validation probed Gateway startup too early | Deployment validation now waits for port 4002 during an already-started Gateway recovery instead of immediately failing and pausing the worker. |
| 38 | P3 | Done | Expected non-RTH data gaps left worker service failed | Expected night/weekend/holiday data gaps are successful explicit skips; regular-hours data loss remains fail-closed. |
| 39 | P1 | Done | Forward baseline measurement evidence was non-causal/incomplete | Valuation snapshots now use end-of-cycle timestamps and fresher minute marks without changing trading inputs; open-entry costs and correct account-source provenance are exposed. |
| 40 | P1 | Done | Benchmark endpoint valuation relied on delayed worker marks | Complete independent raw-close endpoint revaluation is now preferred, with transparent worker fallback and explicit non-fill cash limitations. |
| 41 | P1 | In progress | Hourly decision bars lacked freshness enforcement | Feed-lag-aware Paper/Live fail-closed validation is implemented and deployed; regular-session production evidence is pending. |
| 42 | P1 | Done | Early-close sessions are treated as full regular sessions | Reviewed NYSE early-close calendar now drives session gates, measurement close times, freshness expectations, and last-moment real-order checks. |
| 43 | P2 | Done | Gateway/IBC bootstrap used floating unpinned artifacts | Host bootstrap now pins and verifies the exact production Gateway/IBC artifact versions and hashes. |
| 44 | P2 | Done | No recurring operational-state recovery backup | Verified compressed VPS snapshots are cron-scheduled and alert on failure; hash-verified copies are now pulled to the operator laptop by user-level automation. |

Keep this table synchronized whenever a numbered item changes state.

---

## Independent deep-audit refresh — 2026-12-31 19:22 UTC

This refresh was performed after the first deep-audit report because the
repository was actively changing during that audit.

- Local `main` was clean at `529f49f` (`Document baseline evidence gaps and
  maintenance checklist`); the VPS still ran deployed commit `d63dd023daee`.
  Item-13 and item-14 commits were pushed but deliberately not yet deployed.
- The deployed production test suite previously passed with `564 passed`; the
  current local suite, including the pushed item-13/14 preparation tests,
  passed with `585 passed in 13.60s`.
- VPS services were active: `xvfb`, `ibgateway`, `live-worker.timer`,
  `picker-rank.timer`, `picker-artifact-retention.timer`, and the dashboard.
- The latest worker cycle at `2026-12-31T19:20:50.998Z` completed normally
  with zero orders, no actions, no position drift, `invested_usd=0`, and the
  controlled budget still `trading_budget_usd=10000.0`.
- All five controlled baseline positions were flat (`SN`, `CRWD`, `FTNT`,
  `ACN`, `PANW`), the target set was `within_budget` (`9104.10` USD estimated
  completion cost versus the `10000.0` USD budget), queue contents were empty,
  risk was enabled with no open incident, no capital plan existed, and 49
  baseline valuation rows had been recorded.
- The earlier audit probe output `target within_budget False` was rechecked and
  was a probe artifact from reading a non-existent direct `within_budget` key.
  The authoritative target fields are `drift_status=within_budget` and
  `latest_budget_drift.over_budget=false`.
- IBC runtime hardening had not changed: `AcceptIncomingConnectionAction=accept`,
  `ReadOnlyApi=no`, blank `BindAddress`, and `TrustedIPs=127.0.0.1`.
- Fresh host checks still showed `passwordauthentication yes`, fail2ban
  inactive, passwordless sudo for `ubuntu`, and infinite runtime/startup
  timeouts for `live-worker.service` and `picker-rank.service`.

Items 18–29 below are therefore current as of 2026-12-31 19:22 UTC unless
their individual entries say otherwise. This was still before the 16:00 ET
regular close, so the after-close checklist had not legitimately started. The
empty queue is only a temporary runtime condition, not proof that the
queued-execution defect is fixed.

---

## Current after-close maintenance checklist — 2026-12-31

This is the operational sequence for the already-pushed item-13 audit changes
and item-14 IBC hardening preparation. It did not authorize the Gateway restart
by itself; explicit operator approval was required and was obtained separately
before activation.

**Closeout amendment.** Item-14 activation completed successfully at
2026-12-31 23:44 UTC with the corrected wrapper. Remaining verification from
this checklist is item-13 live Decision History review and item-18 regular-session
queue-expiry observation; do not repeat the Gateway restart merely because this
checklist remains as a record of the maintenance procedure.

### Timing constraints

**Important amendment from the deep audit.** The originally prepared item-14
`restart-verify` wrapper was unsafe because it did not wait for an active
`live-worker.service` or back up IBC/Gateway configuration files. The corrected
wrapper is now deployed in commit `f8325a4` with natural worker-idle waiting,
all-clients open-order preflight, timestamped backups, and exact port checking.
Use only that deployed wrapper, and still only after explicit operator approval
for the Gateway restart. Separately, the conservative item-18 expiry fix is
deployed in commit `7b599fa` and the first post-deploy worker cycle succeeded.
The next regular-session open still needs explicit inspection because no
natural parked row had expired in production yet.

- Start only after the regular market close at 16:00 America/New_York.
- The configured Gateway auto-restart window is around 23:45 UTC (18:45 EST).
  Prefer completing any controlled `restart-verify` before 18:15 EST. If that
  window is missed, wait until the normal auto-restart has completed and then
  decide whether controlled verification is still appropriate.
- Do not run the application deployment or Gateway restart while a worker
  service cycle is actively placing orders. After close, ordinary RTH orders
  should not be sent, but still inspect state before proceeding.

### 1. Preflight evidence

On the VPS, record the pre-deployment state:

```bash
bash /opt/autonomous-trade-alerts/deploy/ibgateway/status.sh
systemctl is-active live-worker.timer live-worker.service streamlit-dashboard.service ibgateway.service
test -e /var/lib/autonomous-trade-alerts/paper/live-worker.pause && echo PAUSED || echo NOT_PAUSED
cd /opt/autonomous-trade-alerts && git rev-parse HEAD && git status --porcelain
```

Inspect the baseline files before deployment:

```bash
python3 - <<'PY'
import json
from pathlib import Path
root = Path('/var/lib/autonomous-trade-alerts/paper/accounts/DUR235447/live')
print(json.loads((root / 'baseline_validation.json').read_text()))
cycle = json.loads((root / 'last_cycle.json').read_text())
print({key: cycle.get(key) for key in ('at_utc', 'ok', 'rth_ok', 'price_source', 'orders_today', 'actions')})
PY
```

Expected preflight: baseline metadata still active, no pause file, worker timer
active, worker service normally inactive between one-shot runs, no unexpected
open-order/action evidence, and the checkout clean.

### 2. Deploy the application commit

Resolve and record the exact intended SHA before deploying; do not rely on a
moving branch name in the maintenance record:

```bash
git ls-remote https://github.com/phungthien97/autonomous-trade-alerts.git refs/heads/main
```

Then deploy that exact SHA on the VPS:

```bash
bash /opt/autonomous-trade-alerts/deploy/ibgateway/deploy_paper.sh <exact-sha>
```

The deployment script itself stops app timers briefly, installs systemd units,
runs the VPS tests, starts services, and validates the checkout. It does not
restart Gateway or mutate IBC configuration.

### 3. Post-deployment application verification

Verify the normal deployment contract before any Gateway work:

```bash
cd /opt/autonomous-trade-alerts && git rev-parse HEAD && git status --porcelain
systemctl is-active live-worker.timer streamlit-dashboard.service ibgateway.service
test -e /var/lib/autonomous-trade-alerts/paper/live-worker.pause && echo PAUSED || echo NOT_PAUSED
bash /opt/autonomous-trade-alerts/deploy/ibgateway/status.sh
```

Then wait for the next five-minute worker timer run and confirm the baseline
was not disturbed. Use the `at_utc` timestamp in `last_cycle.json`; an older
successful cycle is not proof of post-deployment health. After market close,
`rth_ok=false` can be normal, but the cycle should not show unexpected orders
or actions:

```bash
python3 - <<'PY'
import json
from pathlib import Path
root = Path('/var/lib/autonomous-trade-alerts/paper/accounts/DUR235447/live')
base = json.loads((root / 'baseline_validation.json').read_text())
cycle = json.loads((root / 'last_cycle.json').read_text())
print('baseline', base.get('status'), base.get('start_at_utc'), base.get('initial_capital_usd'))
print('cycle', {key: cycle.get(key) for key in ('at_utc', 'ok', 'rth_ok', 'price_source', 'orders_today', 'actions')})
print('orders_today', json.loads((root / 'state.json').read_text()).get('orders_today'))
PY
```

Regenerate the item-7 operator report once to prove the evidence chain still
works after deployment:

```bash
cd /opt/autonomous-trade-alerts
/opt/autonomous-trade-alerts-venv/bin/python /opt/autonomous-trade-alerts/scripts/report_item7_baseline.py \
  --state-root /var/lib/autonomous-trade-alerts/paper \
  --account-id DUR235447
```

For item 13 smoke verification, open the dashboard Decision History and confirm
that it loads, shows the grouping/causality explanatory copy, labels legacy
rows as inferred where appropriate, and does not group order/fill/outage rows.
New explicit causal rows may not appear immediately if no capital plan, signal,
or outage occurs; absence of those rows is not a failure.

### 4. Item-14 inspection and separate activation decision

Run the read-only hardening report:

```bash
bash /opt/autonomous-trade-alerts/deploy/ibgateway/apply_ibc_incoming_api_hardening.sh report
```

Review the report under
`/var/lib/autonomous-trade-alerts/paper/ibc_hardening_reports/`. Confirm that
localhost is trusted and note any additional trusted IPs before activation.
Do not treat application deployment as activation: the running Gateway remains
unaffected until restart.

Only if the operator explicitly approves the Gateway restart at that moment,
run:

```bash
CONFIRM_GATEWAY_RESTART=YES bash /opt/autonomous-trade-alerts/deploy/ibgateway/apply_ibc_incoming_api_hardening.sh restart-verify
```

Expected success output ends with `IBC_INCOMING_API_HARDENING_OK`. The wrapper
must verify both localhost API connectivity and rejection of the untrusted
Tailscale-source probe. Do not use `SKIP_UNTRUSTED_PROBE=YES` unless an
equivalent external negative test is deliberately performed and recorded.

### 5. Post-hardening verification

After successful activation:

```bash
systemctl is-active live-worker.timer live-worker.service streamlit-dashboard.service ibgateway.service
test -e /var/lib/autonomous-trade-alerts/paper/live-worker.pause && echo PAUSED || echo NOT_PAUSED
bash /opt/autonomous-trade-alerts/deploy/ibgateway/status.sh
journalctl -u ibgateway.service -n 80 --no-pager
journalctl -u live-worker.service -n 80 --no-pager
```

Confirm that the worker pause file is absent, the timer is active, localhost
API connectivity works, the baseline metadata is unchanged, and the next worker
cycle either completes normally or enters the expected fail-closed recovery
path without stale-order reuse.

### 6. Failure and rollback boundaries

- If the application deployment fails before completion, follow the deployment
  script error output first. Normal application rollback is to deploy the prior
  known-good application commit explicitly, currently `d63dd02` before this
  maintenance window.
- If item-13 smoke verification fails but the trading worker is healthy, keep
  the baseline running and triage the reporting defect; do not roll back
  automatically merely because presentation output is unexpected.
- If `restart-verify` fails, the wrapper intentionally leaves the worker paused
  and `live-worker.timer` stopped for inspection. Do not remove the pause file
  or restart the timer manually before understanding whether localhost API
  access, trusted-IP configuration, or the negative probe failed.
- Reverting `AcceptIncomingConnectionAction` to `accept` is a security rollback,
  not a routine application rollback. It requires explicit operator approval
  even though the public firewall remains the primary network control.

### 7. Close-out documentation

After the maintenance window, update items 13 and 14 with the exact deployed
SHA, report paths, probe results, worker/baseline health, and any deferred
verification. Mark item 14 Done only if the persisted config is hardened,
localhost connectivity works, and the untrusted probe is rejected. Item 13 can
be marked Done only after live Decision History verification confirms the
grouping/causality/outage presentation without disrupting the baseline.

---

## Ranked problem checklist

- [x] **1. P0 — IBKR API port is reachable from the public internet**

  **Problem statement.** The IB Gateway API is listening on all interfaces
  (`*:4002`) on the remote host. A direct TCP connection from the local Windows
  machine to `15.235.62.2:4002` succeeded. Even though the current deployment is
  Paper, the Gateway session is logged in and the API port is not restricted to
  localhost.

  **Evidence.**

  - Remote listener: `*:4002` owned by the Java/IB Gateway process.
  - External TCP probe to `15.235.62.2:4002` succeeded.
  - The successful probe used the laptop's normal Wi-Fi/LAN source address
    (`192.168.18.3`), not its Tailscale address (`100.114.123.53`), so this was
    not Tailscale-only access.
  - `ufw` is inactive on the VPS.
  - The VPS firewall `INPUT` policy is `ACCEPT`; Tailscale's rules accept and
    anti-spoof tailnet traffic but do not block public traffic to port 4002.
  - `/home/ubuntu/Jts/jts.ini` has `TrustedIPs=127.0.0.1`, but
    `/home/ubuntu/ibc/config.ini` has `AcceptIncomingConnectionAction=accept`.
    IBC documentation in that same file recommends `reject` plus explicit
    trusted API IPs because `accept` automatically accepts incoming API
    connection dialogs.
  - Control test after disconnecting Tailscale on the laptop:
    `15.235.62.2:4002` still connected successfully through the normal network,
    while `100.89.255.114:4002` timed out. This confirms that public access does
    not depend on Tailscale.
  - Dashboard port `8501` is correctly localhost-only, unlike the IBKR API port.

  **Why this matters.** Anyone who can reach this port may be able to attempt
  API client interaction with the logged-in Gateway. This is unacceptable for a
  future real-money deployment and is still dangerous operational exposure even
  in Paper.

  **Fix direction.**

  - Restrict port 4002 with host firewall/cloud firewall to localhost or a
    small trusted source set.
  - Prefer localhost-only access plus SSH port forwarding for manual access.
  - Review IBC/Gateway API settings for trusted IPs and API client restrictions.

  **Acceptance criteria.**

  - External connection to `15.235.62.2:4002` fails or times out.
  - `127.0.0.1:4002` on the VPS still works for the worker.
  - IB Gateway, worker timer, dashboard, and health checks remain active.
  - The firewall/security configuration is documented and reproducible.

  **Resolution — 2026-12-29.**

  - Applied IPv4 and IPv6 `DROP` rules scoped specifically to public interface
    `ens3` TCP/4002. localhost and `tailscale0` are not matched by these rules.
  - Installed and enabled `/etc/systemd/system/ibgateway-api-firewall.service`,
    which runs `/usr/local/sbin/ibgateway-api-firewall` at boot.
  - Restarted the firewall service as an idempotence test; exactly one IPv4 and
    one IPv6 rule remained installed.
  - Verification after the fix: public `15.235.62.2:4002` timed out; VPS TCP
    checks to `127.0.0.1:4002` and `100.89.255.114:4002` succeeded; a real
    localhost IBKR API smoke test returned account `DUR235447`; `xvfb`,
    `ibgateway`, `live-worker.timer`, and `streamlit-dashboard` remained active;
    localhost dashboard returned HTTP 200.
  - Reproducible repo artifacts were added under `deploy/ibgateway/`:
    `ibgateway-api-firewall.sh`, `ibgateway-api-firewall.service`, and README
    installation instructions.
  - End-to-end phone/laptop dashboard retest is still recommended after
    re-enabling Tailscale locally, but that access path uses Tailscale Serve to
    localhost dashboard port 8501 and does not use public port 4002.
  - `AcceptIncomingConnectionAction=accept` remains a defense-in-depth concern
    tracked separately in item 14.

---

- [x] **2. P0 — Worker state overwrite can discard allocation-time state updates**

  **Scope note — 2026-12-31 deep audit.** This item remains complete for the originally documented allocation-time race. The broader external dashboard/control overwrite race is separate and remains open in item 19.

  **Problem statement.** The worker loaded `state.json` into memory near the
  start of a cycle. Capital allocation then wrote its own updates to the same
  file. The worker continued with the old in-memory object and wrote it back at
  the end of the cycle. This could discard allocation-time mutations such as
  first-entry fields, rebalance trough updates, and other state written by
  `execute_rebalance_to_equal`. In addition, the worker rebuilt each asset row
  as a fixed new dictionary before saving, which discarded unknown/new keys
  added by the allocation path.

  **Evidence.**

  - `app/live_worker.py` loaded state before allocation (`raw = _load_state(...)`).
  - `execute_scheduled_allocation()` ran later in the same cycle.
  - `app/live/control.py` separately read and wrote `state.json` inside
    `_bounce_ok_map()` and `_sync_state_after_rebalance()`.
  - The worker eventually called `_save_state(paths.state_path, raw)` using the
    stale pre-allocation object.
  - Live evidence before the fix: PANW and FTNT allocation fills occurred on
    2026-12-29, but their state rows had no first-entry fields.
  - Live evidence before the fix: top-level `rebalance_troughs` did not survive
    into per-asset `rebalance_trough` fields; those asset fields were `null`.

  **Why this mattered.** Correct allocation-side logic could not be trusted if
  the worker later overwrote it. This was a root cause for several other
  symptoms and made state behavior nondeterministic and hard to test.

  **Resolution — 2026-12-29.**

  - Repo fix committed locally as `a30babb` (`Preserve allocation state during
    worker cycles`).
  - `execute_scheduled_allocation()` now receives the worker's in-memory state;
    allocation helpers mutate that shared object instead of independently
    loading a second copy.
  - Allocation-path state writes use atomic replace semantics.
  - The worker now merges updates into each existing asset row instead of
    replacing the row with a fixed key set, preserving allocation-time keys.
  - Regression coverage added: `test_worker_preserves_allocation_state_written_during_cycle`.
    The test failed before the fix with a filled allocation still leaving
    `first_entry_filled_at` as `None`, then passed after the fix.
  - Full local test suite after the fix: 433 passed.
  - Deployed the committed `app/live/control.py` and `app/live_worker.py` to the
    VPS on 2026-12-29 around 19:14:53 UTC. Pre-deployment backup:
    `/home/ubuntu/autonomous-trade-backups/state-fix-20261229T191453Z`.
  - Remote memory-broker regression passed using the deployed production code.
  - Correct account-scoped state file verified at
    `/opt/autonomous-trade-alerts/accounts/DUR235447/live/state.json`; the older
    `/opt/autonomous-trade-alerts/state_live/state.json` is stale legacy state
    from Dec 3 and is not evidence for this deployment.
  - Two complete post-deployment Paper worker cycles were observed at
    approximately 19:16:45 UTC and 19:21:55 UTC. Both completed normally with
    `allocation:partial` and no traceback.
  - After the first fixed cycle, top-level `rebalance_troughs` and per-asset
    `rebalance_trough` values matched for SN/CRWD/FTNT/ACN/PANW, proving that
    allocation-time trough fields survived the worker's final save.
  - After the second fixed cycle, CRWD moved 263.34 -> 263.24 and ACN moved
    228.92 -> 228.82 while top-level and per-asset trough values still matched,
    confirming that ratcheting trough updates persist across consecutive cycles.
    SN/FTNT/PANW correctly remained unchanged because their newer prices were
    not lower than their stored troughs.
  - No new real capital-plan buy fill has occurred since deployment, so the
    regression test is the direct proof for preserving future first-entry
    metadata. Existing FTNT/PANW first-entry fields remain `null` because they
    were created before this fix; initialization/backfill is tracked in item 3.
  - This fix covers the worker/allocation state flow. It does not solve the
    broader remote-deployment provenance problem tracked in item 6.

---

- [x] **3. P0 — Capital-plan entries do not reliably initialize first-entry protection**

  **Scope note — 2026-12-31 deep audit.** This item remains complete for capital-plan/direct normal fills and the repaired FTNT/PANW rows. Queued fills can still bypass the same bookkeeping; that separate execution-path defect is open in item 18.

  **Problem statement.** The trailing-sell protection added after the December
  incidents depends on `first_entry_filled_at` and `first_entry_order_id`.
  PANW and FTNT positions were opened by capital-plan orders on 2026-12-29,
  but both fields were `null` in live state. Their peaks were also lower than
  the actual weighted-average fills, which meant trailing-stop thresholds were
  not anchored to the real entry prices.

  **Evidence before the fix.**

  - PANW filled 217 shares at 16:18 UTC (11:18 AM Eastern), average price
    511.70, order `2758`.
  - FTNT filled 533 shares at 17:09 UTC (12:09 PM Eastern), average price
    208.12, order `2772`.
  - Both rows had `first_entry_filled_at: None` and
    `first_entry_order_id: None`.
  - PANW peak was 511.45 despite the 511.70 fill; FTNT peak was 208.02 despite
    the 208.12 fill.
  - A remote memory regression exposed one additional subtle bug: even when
    the allocation initialized peak correctly, the worker could immediately
    raise that peak using the pre-entry/entry-overlapping hourly bar.

  **Why this mattered.** Without first-entry metadata, a new position could be
  evaluated using a pre-entry or entry-overlapping hourly bar. This recreated
  the failure class behind the rapid SN loss on Dec 14. Incorrect peak
  initialization also made trailing stops less protective than intended.

  **Resolution — 2026-12-29.**

  - Repo commits:
    - `c20ba64` — `Initialize first-entry protection from broker fills`
    - `19db0bb` — `Freeze first-entry state on pre-entry bars`
  - Broker order results now carry a best-available first-execution timestamp.
    IBKR execution timestamps are used when present and plausible; otherwise
    the broker-confirmed completion time is used. The timestamp is propagated
    through order execution and written into fill audit events.
  - Capital-plan flat-to-long fills now persist first-entry timestamp/order ID
    and initialize peak from actual weighted-average fill price rather than
    the reference/bar price.
  - Later top-ups do not overwrite an existing first entry. Flat positions
    clear stale first-entry operational state.
  - The worker no longer updates trailing peak/trough state from a bar whose
    start is before or equal to the first fill. A trailing sell remains blocked
    until a completed post-entry bar, as before.
  - Regression coverage includes exact broker fill metadata, allocation
    top-ups, pre-entry peak freeze, post-entry sell permission, audit repair,
    and worker integration.
  - Full local test suite after the final change: 444 passed.
  - Deployed the committed implementation to the Paper VPS. Remote memory
    regression using production code passed, including the exact fill timestamp
    and pre-entry peak freeze.
  - Repaired existing production state conservatively from audit-fill history.
    Pre-repair backup:
    `/home/ubuntu/autonomous-trade-backups/first-entry-20261229T195756Z/state.json.pre-repair`.
  - Repaired values now present in
    `/opt/autonomous-trade-alerts/accounts/DUR235447/live/state.json`:
    - PANW: order `2758`, filled at `2026-12-29T16:18:22.172758+00:00`
      (11:18 AM Eastern), peak 511.70, 217 shares.
    - FTNT: order `2772`, filled at `2026-12-29T17:09:09.449075+00:00`
      (12:09 PM Eastern), peak 208.12, 533 shares.
  - Four complete post-deployment worker cycles were observed at 20:02, 20:07,
    20:12, and 20:17 UTC (3:02–3:17 PM Eastern). There were no tracebacks or
    worker errors. First-entry fields and fill-based peaks survived every
    process restart/cycle.
  - No new real capital-plan buy has occurred after deployment; the direct
    production-code memory regression is the proof for future fills. Existing
    positions are repaired and protected now.

---

- [ ] **4. P1 — Allocation bounce logic must distinguish first entries from held-position top-ups**

  **Problem statement.** Allocation bounce gates previously used one unversioned
  `rebalance_troughs` mechanism for every symbol. That did not implement the
  documented hybrid rule: a flat/new symbol should use the lowest of the last 20
  completed regular-market hourly closes, while a top-up of an already-held
  position should start a fresh trough for the new allocation episode. Plain
  symbol-keyed troughs could also leak across independent capital plans.

  **Evidence before the fix.**

  - `_bounce_ok_map()` seeded missing troughs at the current price, ratcheted
    them downward forever, and did not know whether the symbol was flat or
    already held.
  - Trough keys were plain symbols such as `SN`; they were not versioned by the
    active capital-plan ID and had no timestamp or price-source metadata.
  - Real hourly-data analysis across 117 December allocation-start times showed
    that a truly continuous low passed immediately 100% of the time in the
    sample, making the bounce gate almost meaningless. A fresh low for every
    plan avoided stale lows but often chased prices upward. A rolling 20-hour
    low was the documented compromise for first entries.
  - Example from the current plan start: PANW reference price was about 505.79,
    while its rolling 20-hour low was 493.07 and its rolling bounce threshold
    was about 498.00. The old fresh-trough behavior required about 510.85 and
    eventually filled at 511.70 before the price fell back toward 506.62.
  - Existing design docs already prescribed the hybrid rule in
    `archive/docs/picker_implementation_promptbook.md` lines 182-190 and
    `archive/docs/trading_decision_review.md` lines 89-91.

  **Chosen design.**

  - Flat/new allocation entries use the rolling lowest close of the latest 20
    completed regular-market hourly bars. If fewer than 20 closes exist, the
    entry fails closed and remains retryable.
  - Already-held underweight positions use a fresh persisted top-up trough.
    They do not use the 20-hour first-entry seed.
  - Top-up troughs are versioned by capital-plan ID in
    `rebalance_trough_meta`, with `started_at`, `updated_at`, and
    `price_source`. A different plan ID cannot inherit the prior episode's low.
  - Flat symbols do not keep or consult stale top-up troughs. Ordinary trailing
    sell peaks/troughs are a separate mechanism and are not reset by this fix.
  - Dashboard rebalance previews evaluate the same hybrid gate without mutating
    persistent trough state.

  **Implementation and regression coverage — 2026-12-29.**

  - Commit `909d372` — `Use hybrid bounce gates for capital allocation`.
  - `execute_scheduled_allocation()` now passes the active plan ID and completed
    hourly-close series into the allocation execution path.
  - Capital-plan audit text now distinguishes first-entry waiting, missing
    hourly history, and held-position top-up waiting.
  - Regression tests cover:
    - immediate flat-entry eligibility from a qualifying rolling 20-hour low;
    - insufficient hourly history failing closed as a retryable partial plan;
    - waiting when price is not above the rolling-low bounce threshold;
    - stale top-up troughs being ignored and removed for flat symbols;
    - held positions starting a fresh top-up trough even when the rolling
      first-entry gate would already pass;
    - trough ratcheting and down-then-up triggering within the same plan;
    - a new allocation plan resetting a held-position trough;
    - broker-fetched close history;
    - trough persistence through a worker cycle/save;
    - preview evaluation without state mutation.
  - Full local test suite: **457 passed**.

  **Paper deployment and verification so far.**

  - Deployed the committed `app/live/control.py`, `app/live/budget.py`,
    `app/live/capital_plan_audit.py`, and `app/live_worker.py` to the Paper VPS
    on 2026-12-29 around 21:52 UTC. Pre-deployment backup:
    `/home/ubuntu/autonomous-trade-backups/hybrid-allocation-20261229T215122Z`.
  - Before deployment, remote copies of those four files matched the parent
    commit modulo line endings, so the targeted rollout did not overwrite
    unrelated remote hotfixes.
  - Remote production-code smoke tests passed for both flat first entries and
    held-position fresh troughs. A remote memory-broker worker-integration
    regression also passed: a flat symbol bought through the worker with a
    qualifying 20-hour seed, while a held symbol persisted a fresh plan-scoped
    top-up trough.
  - Production state was deliberately migrated rather than resetting the
    current plan blindly: FTNT trough 206.49 and PANW trough 505.79 were
    adopted as belonging to current plan `56a751f35867438da120ad20617293e7`;
    stale flat-symbol troughs for SN, CRWD, and ACN were cleared. The migration
    records `price_source: legacy_current_plan_migration` and preserves the
    plan creation time as `started_at`.
  - Exact production-data evaluation after deployment, using real IBKR
    positions/prices/history and persist-disabled state, produced:
    - SN: first-entry gate allowed; price 247.14, rolling low 241.81.
    - CRWD: first-entry gate allowed; price 263.13, rolling low 255.03.
    - ACN: first-entry gate allowed; price 230.69, rolling low 223.65.
    - FTNT: held top-up still waiting; price 208.02, adopted trough 206.49.
    - PANW: held top-up still waiting; price 507.74, adopted trough 505.79.
  - Two complete post-deployment Paper worker cycles were observed at
    approximately 21:54 and 21:59 UTC. Both were after-hours/no-order cycles
    (`rth_ok: false`), completed successfully, and had no traceback/error lines.
    The migrated FTNT/PANW top-up trough metadata survived both worker saves,
    and flat SN/CRWD/ACN remained free of stale allocation trough fields.
  - `live-worker.timer`, `streamlit-dashboard`, `ibgateway`, and `xvfb` were
    active after deployment; the dashboard was restarted and returned HTTP 200.
  - Commit `6bf2531` — `Show capital allocation gates in positions table`.
    The worker now stores a read-only `capital_allocation_gate_preview`, and the
    positions table renders the actual active capital-plan gate instead of the
    paused ordinary re-entry trigger. Strategy low/high columns remain labeled
    separately as trailing-strategy memory.
  - Deployed the dashboard/worker observability files to the Paper VPS on
    2026-12-29 around 22:28 UTC. Pre-deployment backup:
    `/home/ubuntu/autonomous-trade-backups/capital-gate-dashboard-20261229T222811Z`.
    Remote SHA-256 hashes matched the committed local files and Python compile
    checks passed.
  - Two additional complete post-deployment after-hours worker cycles were
    observed at approximately 22:29 and 22:34 UTC. Both completed without
    traceback. The state preview was refreshed on the second cycle with
    SN/CRWD/ACN first entries allowed, FTNT/PANW top-ups still waiting for
    `bounce_gate`, and only FTNT/PANW retaining plan-scoped trough metadata.
  - Production dashboard dataflow was exercised directly on the VPS. In CAD it
    produced capital-gate rows such as SN `Capital entry: ready now (trigger >=
    351.87 CAD)`, FTNT `Capital top-up: waiting for >= 300.47 CAD`, and PANW
    `Capital top-up: waiting for >= 735.99 CAD`; the dashboard service returned
    HTTP 200.
  - Commit `c8b7c52` — `Make positions table status phase-aware`. The old raw
    `Why` column was replaced by a controlled `Status` column. It now separates
    the controller/phase (capital allocation, ordinary strategy, exit/rotation,
    broker transition, or safety blocker) from the exact trigger in
    `Next buy/sell`, avoids raw internal strings such as `No signal`, and uses
    market-hours-aware wording instead of claiming a gate is immediately
    executable after hours. Full local suite: **474 passed**.
  - Deployed those dashboard-only files to the Paper VPS on 2026-12-29 around
    23:31 UTC. Pre-deployment backup:
    `/home/ubuntu/autonomous-trade-backups/positions-status-20261229T233150Z`.
    Remote hashes matched, Python compile checks passed, the dashboard service
    restarted successfully, and it returned HTTP 200.
  - Production dashboard dataflow after that deployment produced rows such as
    SN `Capital entry: gate passed; waits for regular-hours execution` with
    status `Capital allocation · first entry · ordinary buys paused`, while
    FTNT/PANW showed `Capital allocation · top-up · ordinary buys paused`.

  **Live verification progress — 2026-12-30.**

  - In the supervised 14:49 UTC Paper capital-allocation cycle, SN, CRWD, and
    ACN were flat and used the rolling 20-completed-hour first-entry gate. Their
    reference prices all exceeded the 1% rolling-low threshold:
    SN 249.30 versus required 244.23; CRWD 274.47 versus required 257.58;
    ACN 229.61 versus required 225.89. The resulting first-entry orders filled.
  - FTNT and PANW were already held when the same allocation gate map was
    evaluated. They did not use the rolling first-entry seed; instead they
    received fresh trough metadata scoped to allocation
    `2b2bab9c21cb40a1975d701650c9cd29`, source
    `broker_intraday_bar_snapshot`, timestamped 2026-12-30T14:49:24Z.
  - FTNT/PANW were above their new fixed-share targets, so the plan sold them
    down rather than topping them up. Consequently, no real top-up buy order was
    needed or submitted. The top-up blocking/triggering order path is still
    proven by regression tests rather than by a live top-up fill.
  - First-entry protection initialized from actual fills for SN, CRWD, and ACN,
    and the target/trough metadata survived the worker save.

  **Remaining acceptance step.** Keep this item open until a real held-position
  top-up deficit naturally occurs in Paper and demonstrates that the buy remains
  blocked before the configured bounce and executes only after it. The narrower
  first-entry half of the acceptance evidence is now satisfied in production.

  This targeted hot deployment still leaves the broader deployment-provenance
  problem tracked in item 6.

---

- [x] **5. P1 — Capital-plan orders bypass daily order accounting/cap semantics**

  **Scope note — 2026-12-31 deep audit.** This item remains complete for capital-plan orders. Queued orders still bypass counters/caps through a different path; that separate defect is open in item 18.

  **Problem statement.** The daily order cap and `orders_today` accounting are
  updated in the ordinary worker order path. Capital-plan orders are submitted
  directly through the allocation control path and do not appear in those
  counters.

  **Evidence.**

  - Two capital-plan buys filled on 2026-12-29: PANW x217 and FTNT x533.
  - `last_cycle.json` still reported `orders_today: 0` and an empty
    `orders_today_by_symbol` object after those fills.
  - `execute_rebalance_to_equal()` places orders directly rather than through
    the ordinary intent execution path.

  **Why this matters.** Either the daily cap is a risk control, in which case
  allocation orders can bypass it, or it is intentionally only for ordinary
  strategy orders, in which case the dashboard/state labels are misleading.
  A partial allocation retrying every five minutes should not have ambiguous
  risk-control semantics.

  **Policy decision.** On 2026-12-30 the user chose one shared per-symbol
  daily cap for automated bot orders rather than separate ordinary/allocation
  budgets. Orders with broker results `filled`, `partial`, `submitted`, or
  `cancelled` count because they reached the wire; `rejected` results keep the
  pre-existing non-counting behavior. The pre-existing exemption for required
  ordinary rebalance sells remains unchanged.

  **Implemented.**

  - Added shared Eastern-day order-counter helpers used by both the ordinary
    worker path and allocation control path.
  - Capital-plan rebalance buys/sells now update `orders_today` and
    `orders_today_by_symbol` immediately after broker submission results.
  - Capital-plan rebalance/reduce orders are skipped with reason `order_cap`
    once that symbol's shared daily cap is reached.
  - Zero/allocation reduce fallback flattening uses the same counted submitter
    instead of bypassing the counter.
  - Hitting the cap opens the same `max_orders` risk incident and risk-alert
    notification path for allocation/control orders.
  - `order_cap` is retryable for a partial allocation, so the plan remains
    visibly incomplete instead of silently disappearing or deferring forever.
  - Dashboard positions now label the column `Orders today`; the caption states
    that ordinary strategy and capital-allocation/reduce orders share the cap.
  - Capital-gate preview/status shows `order_cap` when an otherwise executable
    allocation order is blocked by the shared cap.
  - Rebalance dry-run previews remove cap-blocked orders from the executable
    order list and show them as skipped.
  - The risk-alert wording no longer falsely claims that acknowledging the
    incident resets the daily cap.

  **Verification so far.**

  - Regression coverage includes allocation counting, pre-existing shared-cap
    blocking, repeated partial-allocation retries, reduce counting/blocking,
    dry-run preview filtering, worker integration, dashboard status wording,
    and the existing ordinary per-symbol cap behavior.
  - Full local suite after implementation: **482 passed**.
  - Implementation commits: `a877f91` (`Share daily order cap across allocation
    orders`) and `356287c` (`Refine shared order-cap previews`), plus test
    hygiene commit `4753917`.
  - Deployed targeted files to Paper around 2026-12-30 00:24 UTC, then deployed
    the preview refinement around 00:32 UTC. Pre-copy backups:
    `/home/ubuntu/autonomous-trade-backups/shared-order-cap-20261230T002316Z`
    and `/home/ubuntu/autonomous-trade-backups/shared-order-cap-preview-20261230T003146Z`.
  - Remote SHA-256 hashes matched the committed local files for
    `app/live/control.py`, `app/live/paper_reset.py`,
    `app/live/order_counters.py`, `app/live_worker.py`, and `app/remote/ui.py`.
  - Remote `.venv` compile checks and isolated shared-cap smoke tests passed:
    one allocation buy incremented the shared counter; already-capped rebalance
    and reduce previews produced `order_cap` skips without executable orders.
  - Dashboard restarted successfully and returned HTTP 200.
  - Observed complete post-deployment after-hours/no-order worker cycles at
    about 2026-12-30 00:27 and 00:32 UTC with exit status 0 and no traceback;
    the 00:32 cycle ran after the final preview refinement. They correctly
    remained no-order because `rth_ok` was false.

  **Resolution — 2026-12-30.**

  - In the supervised 14:49 UTC regular-hours Paper allocation cycle, five
    capital-plan orders filled: SELL FTNT x11, SELL PANW x7, BUY SN x444,
    BUY CRWD x404, and BUY ACN x483.
  - Shared production counters immediately became `orders_today: 5` and
    `orders_today_by_symbol: {FTNT: 1, PANW: 1, SN: 1, CRWD: 1, ACN: 1}`,
    proving that allocation orders now use the same daily accounting as the
    ordinary worker path.
  - No symbol approached the daily cap in this live cycle, so there was no real
    cap-blocked row to inspect. Cap blocking and dashboard wording remain
    covered by the committed regression/preview tests.
  - The worker completed successfully, no open orders remained, and broker
    positions matched the fixed targets exactly.

---

- [x] **6. P1 — Remote deployment is not reproducible from git**

  **Problem statement.** The remote host is checked out at an old October commit
  but is running a heavily modified working tree. Core modules are untracked or
  modified. Local/origin `main` is dozens of commits ahead. There is no clean
  git object representing the exact code currently running in Paper.

  **Evidence.**

  - Remote HEAD: `7843652` from 2026-10-26.
  - Local `main` is about 57 commits ahead of that commit.
  - Remote status roughly: 89 modified, 20 deleted, and 72 untracked entries.
  - Important running modules such as account isolation, allocation,
    capital-plan, audit fills, and picker modules are untracked remotely.

  **Why this matters.** We cannot reliably audit, reproduce, roll back, or
  safely deploy fixes. Any direct remote hotfix increases divergence further.

  **Fix direction.**

  - Snapshot the exact remote tree before changing it.
  - Compare remote running files with local `main` and identify which diffs are
    already committed, which are hotfixes, and which are accidental artifacts.
  - Commit the intended baseline, deploy from a clean reference, and remove ad
    hoc backup files from the runtime tree.
  - Use a repeatable deployment process going forward.

  **Acceptance criteria.**

  - The deployed host reports a clean git status at a known commit or a clearly
    versioned release artifact.
  - Local tests correspond to the deployed code.
  - Rollback instructions are documented and tested.


  **Resolution - 2026-12-30.**

  - The corrected pre-migration comparison found no hidden semantic application
    hotfix: after CR/LF normalization, operational `app/`, `deploy/`, `docs/`,
    `scripts/`, and `tests/` files matched current `main`. The genuine problem
    was the contaminated mixed layout, not missing source-code changes.
  - The VPS was migrated to a split layout. GitHub is the source of truth for
    software; the VPS is the source of truth for runtime state and secrets.
    `/opt/autonomous-trade-alerts` is now a disposable clean checkout.
  - Active runtime state is under `/var/lib/autonomous-trade-alerts/paper`;
    secrets/configuration are in `/etc/autonomous-trade-alerts/paper.env` with
    `root:ubuntu` `0640` permissions; dependencies are in the external virtual
    environment `/opt/autonomous-trade-alerts-venv`.
  - Pre-migration backup: `/home/ubuntu/autonomous-trade-backups/item6-layout-20261230T215249Z`.
  - `requirements.lock` now pins the known-good dependency set. Post-migration
    `pip freeze` and the sorted lock file produced the same SHA-256 manifest.
  - `.gitattributes` and a fresh Linux git checkout provide canonical LF files;
    the deployment script also refuses CR bytes in deployment shell/systemd files.
  - The canonical deployment command is
    `bash /opt/autonomous-trade-alerts/deploy/ibgateway/deploy_paper.sh [git-ref]`.
    It stops application units while leaving Gateway/Xvfb running, fetches and
    checks out an exact commit, installs locked dependencies, installs systemd
    units and Gateway helpers, runs the VPS test suite, restarts services,
    validates service/port/dashboard/layout/git state, and writes deployment
    records under the state root.
  - The first two post-migration deployment attempts exposed a final
    bookkeeping bug after services had already passed validation. It was fixed
    and covered by tests in `120d420` and `247268f`; this was precisely the
    kind of deployment-only defect the new repeatable process is intended to
    expose safely.
  - Validation deployment `b3a9b2b` completed with 519 VPS tests passing.
    `/opt/autonomous-trade-alerts` reported exactly that commit and zero
    `git status --porcelain` lines. No `.env`, account registry, account state,
    backup tree, or ad hoc runtime artifact remained in the source checkout.
  - Runtime continuity was preserved: positions remained `FTNT 522`,
    `PANW 210`, and `ACN 483`; SN/CRWD remained flat; open orders remained 0;
    the order count remained 7 with the same per-symbol counts; the allocation
    target-set id remained `03bc077f79fc4498adf4b0640aeec13d`; account-scoped
    state was readable from the new state root.
  - Worker, picker, dashboard, Gateway, firewall, Xvfb, and timers were active.
    Dashboard localhost HTTP validation returned 200. A post-migration worker
    cycle completed successfully outside market hours without new orders.
  - Validation also exposed a pre-existing picker systemd rate-limit design bug:
    successful 15-minute timer starts counted toward `StartLimitBurst=5` in a
    two-hour interval, intermittently suppressing picker checks. The unit now
    uses a 30-minute window so normal timer starts leave room for failure
    restarts, with regression coverage.
  - `deploy/ibgateway/status.sh` exited 0 and correctly reported the commit,
    state root, deployment record, account state, positions, and latest worker
    cycle. The Windows `check_bot.ps1` path now invokes the repaired script.
  - Exact-commit rollback was tested between post-migration commits:
    `b3a9b2b -> 247268f -> b3a9b2b`. Both directions completed successfully,
    ran 519 tests, restarted services, wrote deployment records, and left a
    clean checkout. Pre-migration commits are intentionally unsupported normal
    rollback targets because they encode the old mixed-layout paths.
  - Gateway/IBC host installation remains outside application deployment; this
    item does not claim a full bare-metal host rebuild. Host-bootstrap pinning
    can be improved separately if needed.

---

- [ ] **7. P1 — Historical strategy economics show repeated whipsaw losses**

  **Problem statement.** Independent of implementation defects, the current
  strategy configuration has produced rapid round trips and meaningful losses.
  Tight 1% bands, hourly-bar latency, opening-period gaps, and market orders
  combine poorly.

  **Evidence.**

  - Since rich audit records began around Dec 3, 12 closed flat-to-flat cycles
    net approximately **−$22,433**, with 4 winners and 8 losers.
  - Examples: GNRC −$7,609; PANW −$7,385; CHTR −$4,891; SN −$3,878 in five
    minutes; CRWD −$3,034 in ten minutes; ACN −$2,423 in five minutes.
  - NAV fell from about 924,386 CAD at the early-December peak to about
    886,300–886,600 CAD on Dec 29.

  **Why this matters.** Even perfectly correct code can lose money if the
  trading rule is economically fragile. Implementation fixes alone do not prove
  the strategy should be traded.

  **Fix direction.**

  - Treat this as a strategy-validation problem, not merely a coding bug.
  - Re-test wider buy/sell bands, opening-range exclusions, completed-bar-only
    behavior, and alternative exit policies.
  - Separate true execution slippage from stale-reference market movement in
    reports.
  - Run forward Paper validation after correctness fixes before changing
    parameters again.

  **Decision framework agreed 2026-12-30.**

  - Primary objective: beat ZSP CAD total return, including distributions,
    after costs. ZSP is the passive alternative; it is not the picker's stock
    selection benchmark.
  - Loss constraint: losses need not be zero, but rapid or large whipsaws must
    be controlled. Small controlled losses are acceptable when they are part
    of a measured strategy.
  - Capital accountability: measure the capital assigned to the active
    strategy, including time spent in cash. Do not allow the bot to look good
    merely by avoiding bad periods or missing rallies.
  - Currency measurement: separate strategy performance in USD from investor
    outcome in CAD. Final pass/fail is investor outcome in CAD versus ZSP CAD
    total return; USD results are diagnostics.
  - Validation scale: target a $10,000 real-money-sized account. Because the
    current IBKR API path does not reliably support fractional US equity
    orders, validation uses whole-share sizing. If the eventual funding is CAD
    10,000 rather than USD 10,000, the USD budget will be lower and the sizing
    conclusion must be rechecked.
  - Stock-selection standard: prefer the best cost-adjusted, consistent
    opportunity rather than maximum raw simulated return. Profitability should
    persist across multiple independent windows, avoid unstable/extreme
    parameter choices, limit turnover, and remain positive after estimated
    costs. Own-stock buy-and-hold edge is a diagnostic of whether active
    trading is adding value, not an automatic exclusion rule during the
    current-system baseline.
  - Baseline policy: analyze the current strategy and current five-position
    structure first. Do not change thresholds or picker rules merely because
    preliminary offline analysis suggests wider bands may help.

  **Offline controlled-matrix refresh — 2027-01-01.**

  Method and limitations:

  - Research-only harness: `app/research/strategy_matrix.py`; no production
    trading behavior was changed.
  - Symbols: current baseline slate `SN`, `CRWD`, `FTNT`, `ACN`, `PANW`.
  - Windows: 2025-02-03..2025-06-30, 2025H2, 2026H1, 2026Q3, and 2026Q4.
    Reported trip/loss counts are totals across all five windows and all five
    symbols; returns are unweighted means of the five portfolio-window returns.
  - Capital model: independent equal-dollar whole-share sleeves, $10,000 total
    ($2,000 per symbol), with profits parked rather than compounded. This is an
    approximation of the live fixed-target machinery.
  - Cost model: IBKR Fixed commissions, production-calibrated adverse BUY
    slippage of 6.7276 bps, and a conservative 50 bps adverse SELL slippage
    assumption. Sensitivity was also run at 5 and 25 bps SELL slippage.
  - Rapid-whipsaw duration uses market exposure time inferred from the actual
    session intervals available to the research model: overnight, weekend, and
    full-day holiday closure time is not counted, and shortened sessions end at
    their inferred early close rather than being approximated as 16:00 ET
    sessions. Missing intermediate bars do not close the inferred session,
    although missing first/last bars can still distort session boundaries.
    When bar-open inputs are unavailable, the harness falls back to the live
    round-trip report's regular-session trading-time approximation. Headline
    rapid-whipsaw counts were unchanged by the shortened-session-aware
    correction; across the full grid only one non-headline variant increased
    by one rapid whipsaw in both execution models. Returns and non-duration
    metrics are unchanged.
  - Data/model caveats: decisions use Yahoo regular-hours hourly closes only.
    Yahoo bar-start labels are converted to inferred regular-session bar-end
    decision times in the harness. Yahoo hourly pre-split prices are
    backward-adjusted when the split occurs inside that hourly request, but
    not merely because a later split is known; this request-dependent behavior
    was verified around CRWD's 2026-07-02 4:1 split. Daily bars remain
    backward-adjusted through later splits. The corrected harness therefore
    does not adjust hourly prices a second time and converts pre-split cash
    dividends only for splits that are inside the hourly request. Yahoo's
    hourly `Adj Close` was observed to equal `Close` and therefore cannot be
    used as a dividend-sensitive intraday series. Daily corporate-action data
    are used to credit cash dividends on their ex-dates in matching share
    units; the harness does not wait for payment dates, model cash-in-lieu
    split residuals, or exactly reproduce pre-split whole-share rounding.
  - Shortened-session completion: raw Yahoo hourly data omit the final
    12:30-13:00 ET half hour on the tested early-close sessions. The
    production-cost results below use `--complete-shortened-sessions`, which
    appends an estimated final bar whose close is the Yahoo daily close and
    whose open is approximated by the prior hourly close. Before using the
    daily close, the loader reconciles request-dependent split units by
    reversing the effect of splits that occurred after the hourly request;
    implausibly inconsistent daily/hourly prices are skipped instead of being
    silently injected. Matrix reports expose `session_bar_counts`,
    `nonstandard_session_dates`, `estimated_shortened_session_dates`, and
    `skipped_shortened_session_dates` under `input_data_quality`. In the
    five-window run every expected raw early-close session was completed:
    three dates per symbol in 2025H2 and two per symbol in 2026Q4, with none
    skipped. The open remains an approximation because
    Yahoo hourly data do not provide the actual 12:30 opening print.
  - Production-bar alignment sensitivity: production IBKR `1 hour` bars were
    verified read-only to use a 09:30-10:00 ET opening half hour followed by
    on-the-hour bars, while Yahoo's direct hourly series uses 09:30-10:30 and
    then half-hour-shifted boundaries. The research harness now has an explicit
    `--bar-alignment ibkr_aligned` sensitivity mode that downloads Yahoo
    30-minute bars and aggregates them to the production-aligned boundaries.
    This is not a replacement for the multi-year direct-hourly matrix because
    Yahoo 30-minute history is available only for a recent short window. In
    this mode the observed 12:30 early-close component is present, so the
    direct-hourly synthetic early-close completion is not needed or applied.
    Input snapshots and matrix `input_data_quality` record `bar_alignment`
    plus incomplete/missing/unexpected aggregation components. A read-only
    production comparison for CRWD and FTNT on 2026-12-28 through 2026-12-31
    matched all 56 evaluation bar-start timestamps (28 per symbol). Maximum
    relative close differences were about 0.065%/0.061% and mean relative
    close differences about 0.006%/0.003% for CRWD/FTNT, validating the
    aggregation boundary and close series within normal vendor tolerance.
    Opening prints were less exact (maximum relative differences about
    0.214%/0.506%), so recursive next-open fills remain a vendor-sensitive
    approximation even when the bar boundaries are correct.
  - Execution model: the primary same-close execution model remains a research
    approximation. The report now also includes two next-open sensitivities:
    a first-order repricing of each logged close-mode order at the next hourly
    open, and a recursive simulation in which close-generated orders fill at
    the next hourly open and the resulting cash, share, cost-basis, exit, and
    re-entry state evolves recursively. Recursive buy quantity is recomputed
    from available cash at the fill open; peak/trough signal state remains
    close-based; signals are not revalidated at the open; and an order signaled
    at the final close of a session is assumed to fill at the next session's
    first Yahoo hourly open. That is deliberately a sensitivity model, not an
    exact production model: apart from the optional static hard-stop
    sensitivity below, it does not reproduce live queue expiry and
    recalculation, worker decision latency, intrabar movement after the open,
    opening auctions, partial fills, liquidity constraints, or broker-specific
    market-order behavior. For contiguous intraday bars, the inferred close
    time and the next bar-open timestamp are effectively the same instant, so
    the model mainly measures close-versus-next-print movement plus overnight
    opening gaps rather than a multi-minute execution delay.
  - Intrabar hard-stop sensitivity: the loader and input snapshots now retain
    Yahoo hourly high/low values. With `--intrabar-hard-stops`, recursive
    next-open simulations for hard-stop variants treat the static stop from
    entry as a resting intraday stop-market order: a bar low at or below the
    stop triggers it, a gap-through open uses the open as the reference fill,
    and otherwise the stop price is used before applying adverse slippage and
    commissions. Reports count close-confirmed, intraday-recovery, and
    gap-through-open stop exits separately. This is still not a full
    intraday-path simulation. Hourly
    bars do not reveal exact event times, so the recorded stop timestamp is the
    bar end (an upper-bound duration) and rapid-whipsaw counts involving those
    stops are lower-bound classifications, and time-in-market for a stopped
    bar remains a full-bar upper bound. Trailing and breakeven exits remain
    close-generated; they are not intrabar trailing-stop simulations. The
    estimated final early-close bar uses only its estimated open/close as a
    narrow high/low range, so intrabar sensitivity can undercount stop touches
    on those synthetic bars.

  Reproducibility artifacts:

  - `research/item7_current_config.json` captures the current per-symbol
    baseline thresholds used by `current_symbol_settings`.
  - `research/item7_variants.json` captures the custom grid/refinement variant
    superset, including the hard-stop and breakeven-stop research controls.
  - The multi-window aggregate runner is `app/research/strategy_study.py`.
    Example production-cost reproduction command:

    ```bash
    python -m app.research.strategy_study \
      --symbols SN,CRWD,FTNT,ACN,PANW \
      --window 2025feb_h1:2025-02-03:2025-06-30 \
      --window 2025h2:2025-07-01:2025-12-31 \
      --window 2026h1:2026-01-02:2026-06-30 \
      --window 2026q3:2026-07-01:2026-09-30 \
      --window 2026q4:2026-10-01:2026-12-31 \
      --config research/item7_current_config.json \
      --variants current_symbol_settings,uniform_1_2 \
      --variant-spec research/item7_variants.json \
      --budget-usd 10000 --sleeve-count 5 \
      --buy-slippage-bps 6.7276 --sell-slippage-bps 50 \
      --corporate-actions --complete-shortened-sessions --intrabar-hard-stops \
      --outdir /tmp/item7-production-cost-study
    ```

    The runner writes per-window matrix JSON/CSV files, `summary.json`,
    `summary.csv`, `variant_summary.json`, `variant_summary.csv`,
    `manifest.json`, and `inputs/<window>_<symbol>.json` snapshots. Each input
    snapshot records the complete effective model input consumed by the
    simulator: seed closes, evaluation closes/opens/highs/lows, raw Yahoo bar-start
    timestamps, inferred bar-end decision timestamps, shortened-session
    estimated/skipped dates, and the corporate-action amounts in simulator
    units. The manifest records a SHA-256 hash for each snapshot. Yahoo
    downloads are still external inputs on the original run, but a study can
    be replayed without new downloads by adding
    `--use-input-snapshots <prior-outdir>/inputs` while keeping the same
    symbols, windows, variants, budget, and cost arguments. The exact-input
    close-only-stop versus intrabar-stop comparison below was produced by
    replaying the same snapshots once without and once with
    `--intrabar-hard-stops`; rows for variants without hard stops were
    identical, confirming that the sensitivity is isolated to those variants.
  - `research/item7_alignment_sensitivity/` preserves the exact recent-window
    input snapshots and aggregate variant summaries for the bar-alignment
    sensitivity below. This preservation is important because Yahoo 30-minute
    history expires after roughly 60 days. The `yahoo_inputs` and
    `ibkr_aligned_inputs` directories contain SHA-256-manifested snapshots for
    the same 2026-11-26 through 2026-12-31 evaluation window. Replaying the
    preserved IBKR-aligned inputs with the documented window, variants, budget,
    and cost arguments reproduced `ibkr_aligned_variant_summary.json` exactly
    (42/42 rows). Example replay command:

    ```bash
    python -m app.research.strategy_study \
      --symbols SN,CRWD,FTNT,ACN,PANW \
      --window recent_alignment:2026-11-26:2026-12-31 \
      --config research/item7_current_config.json \
      --variants current_symbol_settings,uniform_1_2,uniform_3_5_open30,uniform_3_5_open60,uniform_3_5_open30_confirm2 \
      --variant-spec research/item7_variants.json \
      --budget-usd 10000 --sleeve-count 5 \
      --buy-slippage-bps 6.7276 --sell-slippage-bps 50 \
      --corporate-actions --complete-shortened-sessions --intrabar-hard-stops \
      --use-input-snapshots research/item7_alignment_sensitivity/ibkr_aligned_inputs \
      --outdir /tmp/item7-alignment-replay
    ```

    Substitute `yahoo_inputs` and `yahoo_variant_summary.json` to replay the
    direct-Yahoo-hourly input side. The alignment mode flag is not needed when
    replaying snapshots because the snapshots already carry their immutable
    `bar_alignment` metadata.

  Primary same-close production-cost results:

  | Variant | Mean window return | Mean own-B/H edge | Round trips | Rapid whipsaws | Large losses | Portfolio drawdown mean/worst |
  |---|---:|---:|---:|---:|---:|---:|
  | Current per-symbol settings | **-7.73%** | **-24.57%** | 802 | **107** | 88 | **22.0% / 30.7%** |
  | Uniform 3% buy / 5% sell, 2 confirmations | **+9.22%** | -7.63% | 205 | 3 | 88 | 14.2% / 25.0% |
  | Same + research-only 2% hard stop from entry | **+9.13%** | -7.71% | 241 | 15 | **59** | **12.6% / 23.3%** |
  | Same + 2.25% hard stop | +8.91% | -7.93% | 235 | 14 | 73 | 13.1% / 23.6% |
  | Same + 3% breakeven stop | +8.80% | -8.04% | 212 | 3 | 86 | 14.1% / 24.7% |
  | Uniform 3% buy / 4% sell, 2 confirmations | +9.20% | -7.64% | 245 | 6 | 87 | 12.0% / 23.4% |
  | Own-symbol buy-and-hold | +16.84% | — | — | — | — | 17.2% / 28.5% |

  Recursive next-open execution sensitivity at the same production-cost
  assumptions. “Delta” is the recursive mean window return minus the primary
  same-close mean window return:

  | Variant | Close mean return / edge | Recursive next-open mean return / edge | Delta | Recursive round trips | Recursive rapid whipsaws / large losses |
  |---|---:|---:|---:|---:|---:|
  | Current per-symbol settings | -7.73% / -24.57% | **-7.98% / -24.83%** | -0.25 pp | 802 | **100 / 90** |
  | Uniform 3% buy / 5% sell, 2 confirmations | +9.22% / -7.63% | **+9.00% / -7.85%** | -0.22 pp | 205 | 3 / 89 |
  | Same + research-only 2% hard stop from entry | +9.13% / -7.71% | **+9.05% / -7.80%** | -0.08 pp | 243 | **17 / 59** |
  | Same + 2.25% hard stop | +8.91% / -7.93% | +9.18% / -7.67% | +0.27 pp | 236 | 16 / 70 |
  | Same + 2.5% hard stop | +9.34% / -7.51% | +9.66% / -7.18% | +0.32 pp | 230 | 13 / 75 |
  | Uniform 3% buy / 4% sell, 2 confirmations | +9.20% / -7.64% | +9.12% / -7.73% | -0.08 pp | 244 | 6 / 85 |

  Intrabar hard-stop sensitivity using the same snapshots and production-cost
  assumptions. “Stops” are counted as close-confirmed when the bar close was
  also at/below the stop, versus intraday-recovery exits where the low touched
  the stop but the close recovered above it. Rapid-whipsaw counts involving
  intrabar stops are lower bounds because exact intrabar times are unknown.

  | Variant | Close-only-stop recursive return / edge | Intrabar-stop recursive return / edge | Round trips | Stops (confirmed / recovery) | Rapid / large losses | Recursive drawdown mean / worst |
  |---|---:|---:|---:|---:|---:|---:|
  | Uniform 3% buy / 5% sell, 2 confirmations | +9.00% / -7.85% | **+9.00% / -7.85%** | 205 | 0 / 0 | 3 / 89 | 14.2% / 24.7% |
  | Same + 1.75% hard stop | +8.07% / -8.77% | **+2.46% / -14.38%** | 305 | 117 / 112 | **46 / 16** | 11.9% / 20.4% |
  | Same + 2% hard stop | +9.05% / -7.80% | **+2.32% / -14.53%** | 293 | 106 / 107 | **33 / 20** | 12.7% / 21.3% |
  | Same + 2.25% hard stop | +9.18% / -7.67% | **+3.31% / -13.53%** | 280 | 88 / 105 | **26 / 21** | 12.6% / 19.8% |
  | Same + 2.5% hard stop | +9.66% / -7.18% | **+4.66% / -12.19%** | 264 | 83 / 88 | **19 / 34** | 12.5% / 20.6% |

  Two terminal unfilled orders occurred across the full 39-variant recursive
  run: one for the 3%/4% confirm-2 variant and one for its 3% breakeven-stop
  counterpart. The headline variants otherwise ended with no unfilled
  recursive orders. Terminal unfilled intents are reported separately rather
  than silently treated as filled.

  Recursive intrabar cost sensitivity using the same snapshots. The no-stop
  3%/5% confirm-2 variant returned +12.29%, +10.71%, and +9.00% at 5, 25,
  and 50 bps SELL slippage, respectively. The hard-stop rows below compare
  close-only-stop versus intrabar-stop recursive simulations at the same cost:

  | SELL slippage | 2% hard stop close-only return / large losses | 2% hard stop intrabar return / large losses | 2.5% hard stop close-only return / large losses | 2.5% hard stop intrabar return / large losses |
  |---:|---:|---:|---:|---:|
  | 5 bps | +12.92% / 47 | **+6.94% / 15** | +13.43% / 55 | **+9.23% / 17** |
  | 25 bps | +11.15% / 52 | **+4.90% / 15** | +11.90% / 67 | **+7.18% / 18** |
  | 50 bps | +9.05% / 59 | **+2.32% / 20** | +9.66% / 75 | **+4.66% / 34** |

  Thus the intrabar churn cost is not merely an artifact of the conservative
  50 bps assumption: even at 5 bps, the 2%/2.5% stops give up about 6.0/4.2
  points of mean recursive return while substantially reducing large-loss
  frequency.

  Cost sensitivity for the two main wide-band variants. These rows use the
  same-close research approximation and do **not** include intrabar stop
  triggers; interpret the hard-stop column together with the intrabar
  sensitivity above:

  | SELL slippage | 3%/5%+confirm2 mean return / large losses | +2% hard stop mean return / large losses |
  |---:|---:|---:|
  | 5 bps | +12.66% / 82 | +12.95% / **42** |
  | 25 bps | +10.98% / 86 | +11.15% / **49** |
  | 50 bps | +9.22% / 88 | +9.13% / **59** |

  Production-bar alignment sensitivity using the preserved 2026-11-26 through
  2026-12-31 inputs. These are single-window portfolio returns, not the
  multi-window means above, and the window was generally favorable; the purpose
  is measurement sensitivity rather than validation. Both input modes had 162
  evaluation bars per symbol, and the IBKR-aligned aggregation had no
  incomplete, missing, or unexpected components. The comparison is not a
  perfectly isolated bar-boundary experiment because the direct-hourly input
  uses estimated final early-close bars while the aligned input observes the
  12:30 early-close component; both modes covered those sessions without
  skips. Rows use recursive next-open execution with production-cost
  assumptions:

  | Variant | Direct Yahoo hourly return / mean own-B/H edge | IBKR-aligned return / mean own-B/H edge | Recursive edge delta | Recursive round trips Yahoo / IBKR |
  |---|---:|---:|---:|---:|
  | Current per-symbol settings | +14.73% / -9.08% | **+18.56% / -5.72%** | **+3.36 pp** | 40 / 39 |
  | Uniform 1% buy / 2% sell | +13.22% / -10.59% | **+18.32% / -5.96%** | **+4.63 pp** | 40 / 40 |
  | Uniform 3% buy / 5% sell, 2 confirmations | +17.75% / -6.06% | **+17.07% / -7.21%** | **-1.15 pp** | 11 / 12 |
  | Same + 2% hard stop, intrabar sensitivity | +19.13% / -4.68% | **+17.52% / -6.76%** | **-2.08 pp** | 13 / 15 |

  Across all 42 variants in this preserved sensitivity run, the recursive-edge
  delta from direct Yahoo hourly bars to IBKR-aligned bars was nonzero for
  every variant. The mean/median delta was +0.62/+1.06 percentage points, but
  the range was wide (-5.49 to +4.79 points). Recursive portfolio-return deltas
  had mean/median values of +1.09/+1.53 points and ranged from -5.02 to +5.26
  points. Recursive round-trip counts changed by a median of +1 and ranged
  from -2 to +2. Despite those material measurement differences, **zero of 42
  variants had positive mean own-symbol buy-and-hold edge in either bar
  alignment**. This increases uncertainty in the exact multi-year magnitudes,
  but does not overturn the central negative-edge conclusion. Because Yahoo
  30-minute history is short-lived, the sensitivity cannot currently be
  retroactively applied to the older multi-year windows without another
  production-aligned historical data source.

  Interpretation:

  - The current mixed/tight production settings are dominated in this sample:
    much lower return than both buy-and-hold and wide-band variants, higher
    portfolio drawdown than buy-and-hold, roughly four times the round trips of
    the wide-band variant, and repeated rapid whipsaws.
  - Wider bands robustly reduce turnover and rapid whipsaws and improve
    absolute research returns, confirming the earlier directional evidence.
    They also reduce portfolio drawdown versus own-symbol buy-and-hold, but
    still sacrifice raw upside: even the best wide variants have negative mean
    own-buy-and-hold edge. The main 3%/5%+confirm2 variant was positive in only
    three of five windows, so this is not regime-proof validation.
  - Without intrabar stop modeling, recursive next-open execution changed
    mean returns only modestly, but it did change path-dependent risk counts
    slightly because fills alter later state. Current settings moved from
    `-7.73%` to `-7.98%`; the 3%/5% confirm-2 variant from `+9.22%` to
    `+9.00%`; and the 2% hard-stop variant from `+9.13%` to `+9.05%`.
    Recursive next-open edge remained materially negative: `-24.83%`, `-7.85%`,
    and `-7.80%`, respectively. Across all 39 tested variants, none had
    positive recursive mean own-buy-and-hold edge and none was positive in
    more than three of the five windows. Some wider hard-stop variants improved
    modestly under next-open fills before intrabar modeling (for example, the
    2.5% hard stop moved from `+9.34%` to `+9.66%`), but this was regime/path
    noise rather than validation: even that variant's recursive mean edge
    remained `-7.18%` before intrabar stops and worsened to `-12.19%` with
    them.
  - The older first-order estimate remains useful as a gross timing-exposure
    diagnostic and broadly agreed with the close-only-stop recursive means:
    it estimated
    `-8.14%`, `+8.91%`, and `+9.31%` for the same three headline variants.
    The next-open cost was not uniformly adverse because prices sometimes
    rebound after sell-trigger bars, improving delayed sell fills. Net effects
    partly cancel: across the five windows, adverse/favorable next-open
    movement was about `$1,773/$1,566` for current settings, `$468/$315` for
    3%/5% confirm-2, and `$412/$501` for the 2% hard-stop variant.
    Lower-turnover variants therefore also reduce gross execution-timing
    exposure. The recursive simulation is the better path-dependent evidence,
    but still not an exact production execution model. The central
    negative-edge conclusion is unchanged.
  - Intrabar hard-stop sensitivity materially weakens the case for tight
    broker-native stops in this hourly strategy. Roughly half of the 2% stops
    were intraday-recovery exits (107 recovery versus 106 close-confirmed), so
    the close-only model had missed many noise-triggered exits. The 2% stop
    still reduced large recursive cycles from 59 to 20, but round trips rose
    from 243 to 293, lower-bound rapid whipsaws rose from 17 to 33, mean
    recursive return fell from +9.05% to +2.32%, and mean recursive own-B/H
    edge worsened from -7.80% to -14.53%. Wider 2.25%/2.5% stops reduced the
    churn cost but still lost several points of mean recursive return and
    remained materially negative versus own-symbol buy-and-hold. Worst
    recursive portfolio drawdown improved modestly (for example, 23.1% to
    21.3% for the 2% stop), while mean drawdown was roughly unchanged. Order-log
    detail at the 50 bps production-cost assumption shows why the protection is
    expensive and still incomplete: all 213 intrabar stop cycles were losses,
    with median/average losses of about `$46/$50` on a `$2,000` sleeve; 33
    stops filled at a bar open already through the stop; and all 20 remaining
    large-loss cycles were themselves stop exits, with the worst about `$207`
    after a severe gap-through open. In this sample the stops therefore behaved
    like costly partial insurance rather than a source of positive
    active-trading edge, and they cannot enforce the 3% large-loss boundary
    through gaps. The same directional churn cost persisted at 5 and 25 bps
    SELL slippage, so it is not an artifact of the conservative 50 bps
    assumption.
  - Completing the omitted early-close half hours changed the production-cost
    results only modestly after correct split-unit reconciliation: current
    settings moved from -7.67% to -7.73%, the 3%/5% confirm-2 variant was
    unchanged at +9.22%, and the 2% hard-stop variant moved from +9.15% to
    +9.13%. Round-trip and risk counts were almost unchanged. This improves
    session coverage without altering the qualitative conclusions, but the
    final early-close open remains estimated rather than observed hourly data.
  - The corrected bar-end timestamp semantics expose a separate limitation of
    the opening-exclusion variants. Direct Yahoo hourly bars have their first
    regular-session decision close at about 10:30 ET, so neither a 30-minute
    nor a 60-minute opening exclusion binds in that input. Even with
    production-aligned bars, the first decision close is at 10:00 ET, so a
    30-minute exclusion still does not bind; only the 60-minute exclusion
    becomes binding. Matrix output now exposes `opening_exclusion_binding`,
    `opening_exclusion_binding_symbol_count`, and
    `opening_exclusion_nonbinding_symbol_count` so this cannot be mistaken for
    evidence silently. In the preserved recent sensitivity window, the
    IBKR-aligned 60-minute exclusion changed the uniform 3%/5% recursive
    result only modestly versus the nonbinding 30-minute row (return +18.74%
    to +18.51%; mean own-B/H edge -5.54% to -5.77%). The `open30` rows should
    therefore still be interpreted as duplicates of their non-opening-exclusion
    counterparts, not as evidence about opening-range avoidance.
  - Correcting for cash dividends and split-adjusted price units had only a
    modest effect here: mean returns rose by roughly 0.05–0.13 percentage
    points for the headline variants, own-symbol buy-and-hold rose from
    +16.71% to +16.84%, and mean active-trading edge remained materially
    negative. The correction improves measurement accuracy but does not change
    the qualitative conclusions.
  - The cross-window robustness evidence is weaker than the headline mean
    returns. In the primary same-close tested 39-variant superset, no variant was positive in more
    than three of the five windows. The best-return variant also changed in
    every window (`b4_s2_c2`, `b4_s3_c1`, `b3_s4_c2`, `b2_s5_c1`, and
    `b3_s5_c2_hard1p75`, respectively). The positive mean results are therefore
    partly concentrated in favorable regimes rather than proof of a stable
    active-trading edge.
  - The research-only hard stop from entry remains a loss-control tradeoff,
    not a validated improvement. In the same-close approximation it appeared
    to reduce large losses with little return cost, but that approximation was
    materially optimistic because it could not see intraday stop touches.
    Under the intrabar sensitivity it still reduced large recursive losses
    substantially, yet increased churn/whipsaws, gave up several points of mean
    recursive return, and did not improve mean drawdown materially. A wider
    2.25%-2.5% stop reduced the churn cost but diluted protection. This is
    **not** live behavior and would require a carefully reviewed design,
    implementation, and operator approval after the controlled baseline; the
    current evidence does not justify treating it as a free risk reduction.
  - Breakeven-stop and tighter trailing-exit variants did not provide a free
    improvement: breakeven stops changed large-loss counts little, while tight
    trailing exits reduced some large losses only at the cost of materially
    higher turnover/whipsaws and lower returns.
  - No tested parameter family satisfies the strict Stage-1 loss constraints
    or proves positive active-trading edge. In particular, hourly close-only
    exits cannot reliably bound losses through opening gaps or fast intraday
    moves. Broker-native or timelier intraday stops can reduce large-cycle
    frequency, but the new sensitivity shows that they may do so by converting
    intraday noise into repeated realized losses. Any future design must
    evaluate that insurance cost explicitly rather than assuming tighter exits
    are inherently superior.
  - Per the agreed baseline policy, these results do **not** authorize changing
    production thresholds during the active controlled baseline. They are
    evidence for the post-baseline operator review.

  Remaining research-harness assessment after the intrabar refresh:

  - No additional hourly-only refinement can resolve exact opening-range
    exclusion, worker decision latency, opening auctions, intrabar sequencing,
    liquidity/partial fills, or trailing-stop path behavior. Those questions
    need finer-resolution data or forward production evidence, not more hourly
    curve fitting.
  - The matrix remains an independent equal-dollar sleeve approximation rather
    than a full reproduction of live shared-cash, allocation-target, queue,
    and worker orchestration. Use it for controlled parameter sensitivity, not
    as an exact prediction of the forward baseline.
  - Yahoo input revisions/adjustments, corporate-action approximations,
    synthetic early-close bars, the short in-sample window set, and multiple
    variant comparisons remain important caveats. The next decisive evidence
    is therefore the controlled forward baseline rather than additional
    offline parameter expansion.

  **Measured baseline plan.**

  - Reset the Paper experiment before the next regular session after
    2026-12-30: archive existing state/audit history, flatten current bot
    positions, clear queued orders, and start a clean $10,000 whole-share
    baseline. The expected first baseline session is 2026-12-31, subject to
    the NYSE calendar and successful pre-open validation.
  - Stage 1 safety gate: the first 10 regular trading sessions after reset.
    Expected completion is around 2027-01-14 if the baseline starts
    2026-12-31; the exact date is recorded in the baseline metadata.
  - Stage 2 economic validation: the following 30 regular trading sessions.
    If the baseline starts 2026-12-31, the current NYSE calendar places session
    40 on 2027-03-01; exact completion depends on market holidays and any
    halted/invalid sessions.
  - Benchmark timing: ZSP total return is measured from the first available
    trading day's distribution-adjusted open through the final adjusted close.
    Yahoo does not provide an adjusted open directly, so the raw open is scaled
    by that day's `Adj Close / Close` factor. If the bot reset executes
    materially after the open, this is an approximation rather than exact
    intraday timing and must be disclosed in the report.
  - Stage 1 hard-fail rules:
    - rapid whipsaw loss: any round trip closed within two trading hours with
      loss greater than 1% of that position's intended sleeve value (about
      $20 on a $2,000 sleeve);
    - large single-cycle loss: any round-trip loss greater than 3% of that
      sleeve (about $60 on a $2,000 sleeve);
    - aggregate loss: total signal-only net loss greater than 2% of assigned
      strategy capital (about $200 on $10,000);
    - provenance failure: any fill missing decision/order-reference metadata,
      or any decision made from an unconfirmed/forming bar.
  - Stage 2 pass rule: measured investor outcome in CAD, including cash time,
    must beat ZSP CAD total return after costs while satisfying the loss and
    provenance constraints. Fewer than five closed ordinary signal cycles
    across the portfolio makes the result inconclusive rather than a pass.
    Five or more cycles is only the minimum activity requirement for this
    stage gate; it is not statistical proof by itself.
  - Negative-edge reporting: report total performance and performance
    excluding negative-own-buy-hold-edge names side by side. This diagnoses
    whether active trading adds value without silently rewriting the baseline.

  **Operator review checklist.**

  - The human decision contract is this section: objective, constraints,
    stage gates, hard-fail thresholds, benchmark timing, and unresolved items.
  - The machine-readable baseline contract is
    `accounts/<account>/live/baseline_validation.json` in the Paper state root.
    It records the actual baseline start, capital, symbols, sleeve count, and
    configured stage lengths.
  - After deployment, generate the consolidated review report on the VPS with:

    ```bash
    /opt/autonomous-trade-alerts-venv/bin/python /opt/autonomous-trade-alerts/scripts/report_item7_baseline.py \
      --state-root /var/lib/autonomous-trade-alerts/paper \
      --account-id DUR235447
    ```

  - Read `<state-root>/baseline_reports/item7/latest.json`. Primary fields:
    `stage1.status` and `stage1.hard_fail_reasons`; `stage2.status`,
    `stage2.economic_verdict`, `stage2.closed_ordinary_signal_cycles`, and
    later `stage2.beats_zsp_cad_after_estimated_conversion`;
    `roundtrips.all_summary`; `whole_share_efficiency`; `valuation`;
    `negative_edge_diagnostics`; and `benchmark`.
  - Raw evidence remains in `accounts/<account>/live/audit/events.jsonl` and
    `accounts/<account>/live/baseline_value.csv`; the JSON report is a
    reproducible interpretation layer, not a replacement for the raw audit.

  **Acceptance criteria.**

  - This written forward-test plan is kept current with exact start/end dates
    and success/failure thresholds.
  - The bot reports round-trip P&L, decision-reference P&L,
    decision-to-order market movement, order-reference-to-fill execution gap,
    actual commissions, and estimated/modelled cost separately.
  - Queued orders preserve the same price-oracle provenance as immediately
    submitted orders.
  - Baseline reports show whole-share cash-use efficiency and cases where a
    signal could not buy even one share.
  - A ZSP CAD total-return comparison exists and includes benchmark
    distributions rather than using price return alone.
  - An offline strategy-matrix runner can compare current and wider bands,
    multi-close entry confirmation, minimum holding periods, and cooldowns
    using whole-share fee-aware sleeves. It can parameterize opening-entry
    exclusions and must report whether those exclusions actually bind, but
    true opening-range validation requires finer-resolution data than the
    current hourly matrix. Its results are research
    evidence only: it uses hourly reference prices and the shared
    fee/slippage model. Its recursive next-open sensitivity approximates
    close-versus-next-open execution and can optionally evaluate static
    entry-relative hard stops from hourly lows, but does not reproduce live
    queueing, exact opening auctions, worker latency, intrabar trailing-stop
    paths, partial fills, liquidity constraints, or episodic broker-specific
    decision-to-fill market movement.
  - No real-money enablement occurs without a passing forward-test review.

---

- [x] **8. P1 — Conflicting dollar-based and share-based allocation targets**

  **Scope note — 2026-12-31 deep audit.** Fixed-share target alignment is complete for the normal allocation path. Queued orders can bypass budget checks (item 18), and market orders cannot provide an absolute final fill-cost guarantee (item 27).

  **Problem statement.** The capital plan allocates fixed dollar amounts per
  sleeve, while the ordinary worker state uses whole-share `base_target_shares`
  calculated at a different time and under different price inputs. These two
  target models do not always agree.

  **Evidence.**

  - Current capital-plan target is about $111,379 per sleeve.
  - FTNT has 533 shares, while `base_target_shares` is 539. The live dollar
    deficit is closer to 1–2 shares, not 6.
  - PANW has 217 shares, while `base_target_shares` is 220.

  **Why this matters.** After the capital plan completes, ordinary top-up logic
  can continue chasing a different share target, causing over- or
  under-allocation relative to the user-approved dollar plan.

  **Chosen design.** Fixed whole-share targets are authoritative. The entered
  CAD/USD amount is a hard budget and approximate initial allocation. During a
  regular-hours allocation execution the budget is converted once, atomically,
  into whole-share targets using one dedicated fresh broker-quote snapshot.
  Later price movement does not retarget shares. Capital-plan orders, ordinary
  base top-ups, required allocation sells, base/extra accounting, previews, and
  dashboard target displays all consume the same versioned target set.

  **Implementation status.**

  - Target-set provenance includes target-set ID, source, allocation ID,
    amount/currency, budget, reference prices, price source/timestamps,
    estimated cost, unallocated cash, account currency, FX rate, and creation
    time.
  - Missing target prices abort the whole generation attempt and retry; they
    no longer leave a mixed partially updated target state.
  - If current prices later make the fixed target set exceed the hard budget,
    allocation buys pause until prices fall or the user explicitly approves the
    current estimated cost. Approval is bounded to that cost only.
  - Picker share counts are now presented as estimates; the live target set is
    authoritative.
  - Scheduled capital allocation uses the same complete internally consistent
    snapshot for target conversion, gates, drift evaluation, and order sizing.
    The preferred broker source is a mutually timestamped completed one-minute
    RTH bar snapshot, with exact source and bar timestamps persisted; complete
    live quotes remain a fallback when that bar snapshot is unavailable.
  - The Paper deployment is hot-patched with the implementation. The legacy
    dynamic-dollar plan was cancelled before the next open, and a corrected
    800,000 CAD allocation (`2b2bab9c21cb40a1975d701650c9cd29`) is scheduled
    under the fixed-share model.
  - Local regression coverage includes atomic retry, capital-plan execution,
    partial fills, required-sell cleanup, dry-run non-mutation, hard-budget
    drift approval, first-cycle price-source consistency, worker integration,
    and dashboard copy.

  **Resolution — 2026-12-30.**

  - Early regular-hours worker cycles exposed an operational edge case: before
    the first completed current-session hourly bar exists, the ordinary price
    book is empty even though allocation targets can use completed one-minute
    bars. Commits `2b47a1d` and `246772c` allow allocation-only early-RTH cycles
    and avoid treating the predictable hourly warmup as a broker outage.
  - At 14:49 UTC the corrected 800,000 CAD allocation created one authoritative
    target set `03bc077f79fc4498adf4b0640aeec13d` from a mutually timestamped
    completed one-minute broker snapshot at 14:33 UTC. The snapshot was delayed
    because this Paper account lacks real-time market-data subscriptions; the
    exact source and timestamp were persisted.
  - Fixed targets were SN 444, CRWD 404, FTNT 522, ACN 483, and PANW 210.
    Estimated target cost was 554,002.47 USD against a 554,985.81 USD budget,
    leaving about 983.34 USD unallocated; latest hard-budget drift stayed
    within budget.
  - The plan completed in one cycle. It sold FTNT x11 and PANW x7 down to
    target, then bought SN x444, CRWD x404, and ACN x483. All five orders
    filled; no open orders remained.
  - Broker positions after the cycle exactly matched the target set. State rows
    all shared the same target-set ID and allocation signature, had zero
    required sells, and had no pending top-ups. Base/extra accounting recorded
    the same base share counts and an extra cash pool of about 1,363.44 USD.
  - The five allocation orders were counted in the shared daily order counters,
    providing the live cross-check required with item 5.
  - Full local suite after the early-RTH operational fix: **500 passed**.

  **Acceptance criteria.**

  - One target model is documented and enforced consistently — satisfied by the
    persisted target set and aligned worker/base-extra rows.
  - Capital-plan completion and ordinary top-up state agree — satisfied in the
    completed Paper allocation; no contradictory top-up target remained.
  - Tests cover price movement between target calculation and execution —
    satisfied by committed regression coverage.

---

- [x] **9. P1 — Allocation uses mixed price sources without a unified freshness contract**

  **Scope note — 2026-12-31 deep audit.** The normal allocation sizing path now has the intended oracle separation/freshness behavior. Queued orders do not re-run those checks before execution; that separate defect is open in item 18.

  **Problem statement.** Allocation pricing could use broker portfolio marks for
  held symbols and completed hourly bars for flat symbols. These inputs have
  different timestamp and freshness semantics, but they were treated as a single
  price map. Separately, IBKR's still-forming hourly/minute bars could be
  mistaken for complete bars because wall-clock completion does not mean the
  delayed feed has finished delivering the bar.

  **Original evidence.**

  - `_broker_prices()` first used broker/portfolio prices when available.
  - For missing symbols, it fell back to `latest_hourly_closes()`.
  - Capital-plan results recorded a price but not enough source/freshness
    metadata to compare decisions consistently.

  **Live failure evidence.** Before the fix, Paper sold all 444 SN at about
  16:00 UTC using the still-forming 15:00 UTC hourly bar, then sold all 404
  CRWD at about 17:00 UTC using the still-forming 16:00 UTC hourly bar. The
  audit rows hardcoded `bar_complete: true`; delayed Paper data had not actually
  finished those bars. The resulting flat SN/CRWD state was left unchanged for
  observation rather than manually repaired.

  **Resolution — 2026-12-30.**

  - Established three explicit price domains:
    - confirmed one-minute broker bars for allocation sizing, target-completion
      risk, hard-budget evaluation, execution references, manual rebalance, and
      reduce-to-budget;
    - confirmed regular-hours hourly bars for ordinary trailing buy/sell
      strategy decisions;
    - broker portfolio/account marks for valuation/display only.
  - A current-session bar is treated as complete only when the feed has advanced
    into a later bar. Wall-clock time alone is no longer sufficient, and the
    opening 09:30-10:00 ET half-hour bar is handled by the next bar start.
  - Allocation snapshots are atomic: every symbol must share the same confirmed
    minute-bar start or the whole snapshot fails closed. There is no portfolio
    mark, stale state price, Yahoo, or streaming-quote fallback in allocation
    sizing.
  - Paper explicitly accepts delayed minute bars up to 30 minutes after bar
    end. Other/real-money modes use a strict five-minute policy and therefore
    fail closed if delayed allocation data is present.
  - Worker rows, allocation gates, target sets, order intents, order audit rows,
    and fill audit rows now carry source, bar start/end, capture time, age,
    confirmation method, and delay classification.
  - Dashboard health and allocation/reduce previews surface the confirmed
    minute snapshot and explicitly label delayed Paper minute data, including
    approximate age.
  - Slippage calibration now uses only real-time-like confirmed-minute execution
    references. Delayed Paper references, stale references, hourly decision
    references, portfolio marks, test price-book references, and older
    unlabelled legacy fills are excluded so market movement during the data
    delay is not misclassified as broker execution slippage.
  - The existing fixed-share target set remains grandfathered rather than
    being regenerated merely because the oracle contract changed.

  **Paper validation — 2026-12-30.**

  - Deployment backup: `/home/ubuntu/autonomous-trade-backups/price-oracle-deploy-20261230T170655Z`.
  - At 17:12 UTC the worker still used the confirmed 15:00 UTC hourly bar
    because the delayed feed had not yet confirmed 16:00. At 17:17 UTC it
    adopted the 16:00 UTC hourly bar only after the feed had advanced into the
    17:00 hour. This directly validates the completion rule.
  - Allocation snapshots used one common confirmed minute timestamp for all
    symbols, for example 17:06 UTC with `confirmation_method=later_bar_present`,
    `data_delay_class=delayed_accepted`, and observed age about 15.7 minutes.
  - Worker decision rows showed distinct hourly decision provenance and minute
    execution references rather than one blurred price.
  - Read-only manual rebalance and reduce-to-budget dry runs both used only
    `ibkr_confirmed_minute_trade_close`; no portfolio-mark or state fallback
    appeared.
  - Recent legacy/delayed Paper fills measure as `None` for execution-slippage
    calibration and therefore cannot contaminate the normal slippage estimate.
  - Full test suite after deployment: **515 passed locally** and **515 passed
    on the Paper VPS**.

  **Residual real-money constraint.** Paper currently accepts delayed data by
  explicit user decision. That is visible and auditable, but it is not a
  real-money freshness policy. Before real-money use, market-data freshness and
  subscription status must be reviewed again; strict mode is designed to fail
  closed rather than trade real money on delayed allocation data.

  **Acceptance criteria.**

  - Every allocation decision records price source and timestamp — satisfied.
  - All symbols in the same plan use a consistent freshness policy — satisfied.
  - Tests cover held versus flat symbols and stale/missing price cases —
    satisfied by committed regression coverage.

---

- [x] **10. P2 — Bounce gate is evaluated before zero-quantity completion**

  **Problem statement.** In `plan_rebalance_to_equal`, the code checks the
  bounce gate before calculating whether the dollar deficit is large enough to
  buy one whole share. A nearly complete sleeve can therefore remain stuck as
  `bounce_gate` even when no additional share is needed or affordable.

  **Evidence.**

  - `app/live/budget.py` checks `if not gate.get(sym, False)` before computing
    `deficit` and `buy_shares`.
  - Current FTNT/PANW gaps are small relative to their sleeve targets.

  **Why this matters.** Plans can remain in `partial` longer than necessary and
  ordinary buys can remain blocked even though the allocation is economically
  complete within whole-share rounding.

  **Fix direction.**

  - Compute whole-share deficit first.
  - Treat `zero_quantity` or within-one-share deficits as complete/non-blocking
    before applying the bounce gate.
  - Define an explicit completion tolerance in dollars or percent if desired.

  **Acceptance criteria.**

  - A sleeve with deficit below one share does not keep a plan partial.
  - A sleeve with a real whole-share deficit still respects the bounce gate.
  - Tests cover both cases.

  **Resolution — 2026-12-29.**

  - Commit `cb3a7eb` — `Complete sub-share allocation deficits before bounce
    checks`.
  - `plan_rebalance_to_equal` now computes the whole-share deficit before
    applying the bounce gate. A remaining deficit too small to buy one share is
    classified as `zero_quantity`; a real whole-share deficit still fails
    closed behind `bounce_gate` or the more specific entry-gate reason.
  - Regression coverage added at both levels:
    - direct rebalance planning: sub-one-share deficit returns
      `zero_quantity` even when the gate is false, while a real deficit still
      returns `bounce_gate`;
    - scheduled allocation integration: a nearly complete held position
      completes the capital plan without submitting an impossible fractional
      order.
  - Full local test suite: **476 passed**.
  - Deployed `app/live/budget.py` to the Paper VPS on 2026-12-29 around
    23:40 UTC. Pre-deployment backup:
    `/home/ubuntu/autonomous-trade-backups/zero-quantity-20261229T234005Z`.
    Remote SHA-256 matched the committed file and Python compile checks passed.
  - Remote production-code smoke test passed for both required cases:
    sub-one-share deficit -> `zero_quantity`; whole-share deficit ->
    `bounce_gate`.
  - A complete post-deployment Paper worker cycle was observed at
    approximately 23:41 UTC. It was correctly an after-hours/no-order cycle,
    completed successfully, and had no traceback. This deployment does not
    change item 4's remaining regular-hours supervision requirement.

---

- [x] **11. P2 — Picker can select names where the strategy underperforms buy-and-hold**

  **Scope note — 2026-12-31 deep audit.** Code and reporting now make the negative-edge diagnostic-only policy explicit. The active production selection artifact inspected on the VPS (`run_id=20261226_054501`) predates that metadata and has no explicit edge-policy field, so the next forward picker artifact should still be checked as operational confirmation; this does not reopen the implemented policy fix.

  **Problem statement.** Current picker rules require positive strategy return
  but do not require positive edge versus buy-and-hold. As a result, several
  selected names have negative edge in the picker’s own latest-month metrics.

  **Evidence from the latest selection.**

  - CRWD edge about −3.6%.
  - FTNT edge about −10.8%.
  - PANW edge about −5.6%.
  - SN and ACN have positive edge.

  **Research review — 2026-12-31.**

  - This behavior was already an explicit picker-design decision: the picker
    plan says same-stock buy-and-hold comparisons remain visible but are not
    qualification rules. The selector tests also intentionally allow a
    high-return negative-edge candidate while excluding negative absolute
    returns.
  - Positive edge is not synonymous with a good opportunity. It often means
    the stock declined and the active strategy avoided part of that decline.
    For example, latest-run ACN had only about +3.2% strategy return but
    +5.5% edge because same-stock buy-and-hold was about −2.3%.
  - Negative edge is not synonymous with a bad stock. In a strong uptrend,
    the strategy can make a large absolute profit while trailing passive
    exposure. Latest-run FTNT made about +28.8% in the strategy simulation
    versus +39.6% buy-and-hold; PANW made about +20.4% versus +26.0%.
  - A hard latest-positive-edge gate would therefore have removed some of the
    strongest absolute-return candidates. In the latest run, the selected
    five averaged about 14.0% latest-month strategy return, while the
    positive-edge-gated replacement five averaged only about 5.1%.
  - Exploratory forward counterfactuals over four short weekly periods also
    did not support a hard positive-edge gate. That sample is too small for
    statistical proof, but it provides no reason to override the documented
    absolute-return policy.
  - Negative edge has different causes. CRWD had about 11 latest-month round
    trips and roughly 5.9% estimated cost drag, so turnover/whipsaw costs are
    central. FTNT and PANW had only about 3 round trips, roughly 1.8% cost
    drag, and about 90% time in market, so their negative edge mainly reflects
    opportunity cost from selling and re-entering during strong uptrends.
  - The item-7 strategy matrix points to trading-rule design as the more
    promising lever: on the five current symbols in the July-December research
    window, current settings produced about 23.1% return, −27.8% mean edge,
    254 round trips, and 23 rapid whipsaws, while a uniform 3%/5% variant with
    two entry confirmations produced about 43.3% return, −7.6% mean edge, 71
    round trips, and zero rapid whipsaws. This is directional research evidence,
    not yet production validation.
  - Exact edge magnitudes are currently conservative because the latest picker
    simulations inherited an approximately 50 bps sell-slippage assumption
    from a small pre-fix sample. The direction of the evidence is useful, but
    exact edge values should not be treated as precise.

  **Decision — diagnostic-only edge policy.**

  Same-stock buy-and-hold edge remains a diagnostic of active-trading drag,
  not a picker qualification, exclusion, or ranking gate. The picker continues
  to select for positive, repeatable, cost-adjusted absolute strategy returns.
  Negative-edge evidence should primarily inform item-7 strategy validation
  and later turnover/entry/exit research. Revisit a gate or penalty only if
  forward evidence shows that a specific rule improves cost-adjusted absolute
  returns, not merely because positive edge sounds desirable.

  **Implemented reporting clarification.**

  - The picker email now labels edge explicitly as diagnostic and states that
    it is not a selection gate.
  - Ranking JSON now carries machine-readable `edge_policy` metadata with
    `selection_gate: false` and `role: diagnostic_only`.
  - The Monday account report now states the diagnostic-only policy, shows
    selected-candidate edge explicitly, and correctly looks up latest-month
    fee/slippage details from the full ranked rows instead of reporting zero
    because compact selected rows omit monthly details.
  - Architecture documentation now states that same-stock buy-and-hold edge is
    diagnostic but not a qualification or exclusion rule.
  - The stale selector-test comment that implied negative-edge names were
    excluded was corrected; the test behavior itself already documented the
    intended diagnostic-only policy.

  **Acceptance criteria.**

  - Selection policy is explicitly documented — satisfied.
  - Picker reports label edge as diagnostic-only rather than implying an
    edge pass/fail gate — satisfied.
  - Tests cover negative-edge candidates and the clarified reporting —
    satisfied.

---

- [x] **12. P2 — Currency labels and legacy equity artifacts are misleading**

  **Problem statement.** Several fields use `_usd` names even when they contain
  native account-currency amounts, often CAD. Separately, legacy `equity.csv`
  rows represent per-sleeve accounting artifacts rather than clean account NAV.

  **Evidence.**

  - Account `DUR235447` is CAD-denominated.
  - `cash_usd` and `gross_position_value_usd` often contain CAD-native values.
  - `trading_budget_usd` is genuinely USD, while `spendable_usd` is a converted
    USD figure.
  - `account_nav.csv` is the useful account-level equity series; legacy
    `equity.csv` has different semantics.

  **Why this matters.** Operators can easily misread cash, equity, budget, and
  exposure. This increases the chance of incorrect manual intervention.

  **Fix direction.**

  - Introduce accurately named native/USD fields while preserving backward
    compatibility.
  - Label dashboard values explicitly as CAD, USD, or converted USD.
  - Deprecate or clearly annotate legacy per-symbol equity artifacts.

  **Acceptance criteria.**

  - Dashboard and state labels unambiguously identify currency.
  - A sample CAD-account reconciliation can be followed without insider
    knowledge.
  - Tests cover CAD base currency conversion and display semantics.

  **Resolution - 2026-12-31.**

  - Explicit native-currency aliases are now written and exposed alongside the
    backward-compatible legacy fields: `cash_native`,
    `available_funds_native`, `spendable_native`, `broker_equity_native`,
    `gross_position_value_native`, and `accrued_cash_native`.
  - Live state and dashboard status include machine-readable
    `currency_field_semantics` identifying true USD fields, native account
    fields, legacy `_usd` fields that actually contain native account-currency
    amounts, and the differing meanings of `account_nav.csv` and `equity.csv`.
  - The dashboard uses the explicit native fields for broker account values
    and shows the reconciliation `Account total ≈ Cash + In stocks + Accrued
    interest`, labelled with both native and display currencies. Wallet fields
    remain explicitly stored in USD for US-share sizing.
  - Legacy `equity.csv` is annotated as a per-sleeve diagnostic artifact, not
    account NAV, including in the daily summary text. `account_nav.csv`
    remains the account-level native-currency equity series.
  - Deployed commit `ec949f1`; local and VPS suites passed 553 tests. A
    deployed CAD-account status readback separated native CAD broker values
    from converted USD sizing, for example `cash_native`/legacy cash
    413,200.10 CAD, `broker_equity_native` 898,488.24 CAD, and
    `spendable_usd` 286,499.29 USD at that pre-reset inspection time.

---

- [x] **13. P2 — Audit/event semantics are noisy or misleading — CLOSED**

  **Problem statement.** Some audit events do not accurately describe their
  cause, and high-frequency repeated events make important events harder to
  find.

  **Evidence.**

  - On Dec 3, tiny FX-driven budget changes were repeatedly logged as
    `User changed the account budget` even though they appear system-generated.
  - `capital_plan_result` is written every five minutes while a partial plan
    waits, producing hundreds of repetitive rows.
  - Overnight IBKR/Gateway restart windows produce regular outage events; many
    are expected but not distinguished clearly from abnormal outages.

  **Why this matters.** The audit log should support incident reconstruction.
  Misleading actor labels and repetitive noise make real problems harder to
  diagnose.

  **Fix direction.**

  - Record actor/cause explicitly: user, scheduler, FX revaluation, picker
    apply, worker retry, or system recovery.
  - Coalesce repeated unchanged `capital_plan_result` events or log only state
    transitions plus periodic heartbeats.
  - Classify expected maintenance outages separately from unexpected outages.

  **Implementation status — 2026-12-31.**

  Implementation is deployed as part of commit `7b599fa` (including original
  implementation commit `cc05ae6`). The first post-deploy worker cycle
  completed successfully, but forward production noise/causality evidence is
  still being collected. The audit remains append-only; historical rows are
  not rewritten.

  - `AuditLog` now accepts additive top-level `actor`, `cause`, and
    `initiated_by` metadata. Worker/control/executor/outage/picker/reset audit
    writers propagate explicit causality for user clicks, scheduled capital-plan
    execution and retry, picker application, strategy execution, recovery, and
    allocation-target creation. Payload `source` still means Manual/Automatic
    stock-list source and is not overloaded for causality.
  - Worker-generated allocation budget writes no longer say `User changed the
    account budget`; they now identify capital-plan execution, retry, or FX
    conversion and carry allocation context where available. Direct user wallet,
    rebalance, and reduce actions remain user-caused.
  - Decision History groups only consecutive exact duplicates of the noisy
    status events `capital_plan_result`, `queued`, and `waiting`. Orders, fills,
    cancels, budget/settings changes, picker events, and outage events are never
    grouped. Grouped rows expose occurrence counts and first/last occurrence
    times. Legacy causality is labelled as inferred rather than certain.
  - `capital_plan_result` write volume is reduced at the source: the worker now
    writes transitions and a two-hour heartbeat instead of unchanged five-minute
    repetitions. The signature is stored in live state; if that state is lost,
    the worst case is one extra audit row.
  - Outage starts are classified provisionally at write time, while recovery
    rows carry final timing-aware classification. Expected overnight/non-RTH
    data gaps, regular-session warmup, and the configured Gateway restart window
    are distinct from abnormal position drift, extended/trading-hours price
    outages, and broker failures needing review. Classification is presentation
    and reporting metadata only; fail-closed outage detection, cancellation,
    and recovery behavior are unchanged.

  **Validation so far.**

  - Focused regression coverage was added for audit metadata round-trips,
    read-side grouping boundaries, legacy inference, outage classification,
    capital-plan transition/heartbeat suppression, and worker budget causality.
  - Final local suite result: 585 tests passed. `git diff --check` was clean.
    Two transient Windows temp-file replace failures appeared in unrelated
    atomic-write tests during intermediate full-suite runs; the isolated tests
    and subsequent complete suite passed. Production deployment runs on Linux.
  - Read-only validation against the archived pre-reset production audit
    (1,465 rows through the flatten events) reduced Decision History to 495
    grouped rows. Raw `capital_plan_result` rows numbered 622, but only 94
    grouped rows remained visible. All 80 legacy budget rows near capital-plan
    evidence were labelled as inferred worker causality, which is a heuristic
    presentation rather than proof of historical intent. The 25 outages were
    classified as 11 expected overnight/non-RTH data gaps, 6 broker-connectivity
    events needing review, 4 expected configured Gateway-restart windows, 3
    abnormal position-drift events, and 1 expected regular-session warmup.
  - No strategy, picker-selection, sizing, ordering, or item-#7 pass/fail
    measurement semantics were changed. VPS deployment completed in commit
    `7b599fa`; the deployment suite passed `589` tests and the first
    post-deploy worker cycle was healthy.

  **Production closeout evidence — 2027-01-01.** The exact production
  Decision History read path (`load_decision_history`) was run read-only over
  SSH against the live account audit. Post-deployment rows showed explicit,
  non-inferred causality: the controlled capital-plan recovery result was
  `Worker / Capital plan crash recovery / initiated by User`; the subsequent
  cancellation was `User / Capital plan cancelled`; and the overnight outage
  was `Worker / Broker/data outage` with display class `Expected —
  overnight/non-trading-hours market data unavailable`. Pre-deployment rows
  remained visibly labelled as inferred rather than falsely certain. There
  were no repeated five-minute `capital_plan_result` rows after the controlled
  recovery result and cancellation. This validates the live dashboard read
  path and forward metadata. No new active partial capital plan existed, so
  long-duration heartbeat behavior has not been naturally observed; the
  source-side transition/heartbeat rule and grouping boundaries are covered
  by regression tests. On that evidence the operator-facing noise/causality
  objectives are met without further production mutation.

  **Acceptance criteria.**

  - Historical events can answer who/what caused a budget or plan change.
  - Repeated unchanged partial-plan cycles do not dominate the audit log.
  - Expected and abnormal outages are visibly distinct.

---

- [x] **14. P2 — IBC automatically accepts incoming API connection dialogs**

  **Problem statement.** The public firewall exposure in item 1 is fixed, but
  IBC is still configured to accept incoming API connection dialogs
  automatically. If the API port is ever exposed again through misconfiguration,
  a future Live deployment, or an untrusted device on an allowed network, this
  setting weakens the Gateway's trusted-IP protection.

  **Evidence.**

  - `/home/ubuntu/ibc/config.ini` currently has
    `AcceptIncomingConnectionAction=accept`.
  - Comments in that same configuration file recommend `reject` and explicit
    trusted API client IPs as the more secure configuration.
  - `/home/ubuntu/Jts/jts.ini` currently has `TrustedIPs=127.0.0.1`.

  **Why this matters.** Firewall rules are the primary network control, but
  application-level rejection is important defense in depth. The local worker
  connects from `127.0.0.1`, which is already trusted, so automatic acceptance
  of arbitrary incoming API dialogs should not be necessary.

  **Fix direction.**

  - Change `AcceptIncomingConnectionAction` to `reject` in the IBC config.
  - Restart Gateway/IBC only during an approved maintenance window because this
    briefly interrupts API connectivity.
  - If direct API access from Tailscale devices is intentionally needed,
    explicitly configure those client IPs as trusted rather than auto-accepting
    all unknown clients.
  - Add the setting to the hardening script/configuration so it persists across
    host rebuilds.

  **Preparation — 2026-12-31.**

  - Added a testable inspection/mutation tool,
    `scripts/report_ibc_api_hardening.py`, backed by `app/ibc_hardening.py`.
    It reports only non-secret security settings, is dry-run by default, and
    preserves intentional extra trusted IPs rather than silently removing them.
  - Added `deploy/ibgateway/apply_ibc_incoming_api_hardening.sh` with separate
    `report`, `execute`, and explicitly confirmed `restart-verify` modes. The
    restart mode pauses the worker, restarts Gateway only after
    `CONFIRM_GATEWAY_RESTART=YES`, verifies localhost API connectivity, and
    negative-probes the VPS Tailscale IP as an untrusted source.
  - Updated the legacy host-hardening script and Gateway/IBC bootstrap script so
    future use writes `AcceptIncomingConnectionAction=reject` instead of
    re-enabling auto-accept.
  - The operator status board now displays the IBC dialog action and Gateway
    trusted-IP setting without printing credentials.
  - The deployment runbook documents that no Tailscale API client IP is
    intentionally trusted today; direct worker/dashboard access does not need
    one. Any future exception must be exact-IP and explicitly documented.

  **Deep-audit caveat — 2026-12-31.**

  The originally prepared wrapper was unsafe in its initial form because it
  did not wait for an already-running `live-worker.service` or create backups.
  The narrow correction is now deployed: wait for the service to finish
  naturally, check all-clients open orders, create timestamped backups, and fail
  closed. Use only the deployed corrected wrapper for `restart-verify`. Broader
  manual-action ordering safety was subsequently closed in item 23.

  **Resolution — controlled activation, 2026-12-31 23:47 UTC.**

  The corrected wrapper was executed only after explicit operator approval.
  The controlled activation began later than the preferred 18:15 EST cutoff,
  at 23:43 UTC, but completed successfully before the documented 23:45 UTC
  auto-restart window and remained stable in post-checks through 23:47 UTC.

  - Open-order preflight connected read-only as client `1` and returned
    `open_order_count=0` before any mutation.
  - Timestamped backup:
    `/var/lib/autonomous-trade-alerts/paper/ibc_hardening_reports/backups/20261231T234337Z.nMmNXP`.
    The backup directory was mode `700`; copied files and `SHA256SUMS` were
    mode `600`; both checksums verified `OK` afterward.
  - The mutation changed only `/home/ubuntu/ibc/config.ini`:
    `AcceptIncomingConnectionAction=accept` became `reject`. `jts.ini` already
    had `TrustedIPs=127.0.0.1` and no additional trusted IPs.
  - Gateway restarted successfully. The exact port-4002 listener came up.
    Localhost probe client `68` connected and saw one managed account. The
    non-local Tailscale-address probe client `69` timed out and was recorded
    as rejected. Report:
    `/var/lib/autonomous-trade-alerts/paper/ibc_hardening_reports/20261231T234406Z.json`.
  - After activation: Gateway and Xvfb active, worker timer active, worker
    service inactive/result `success` between one-shot runs, pause file absent,
    and one exact API listener present.
  - The first post-activation worker cycle at `2026-12-31T23:44:40Z`
    completed successfully outside RTH with no actions, no skip, no position
    drift, queue empty, positions unchanged (`CRWD=7`, `FTNT=9`), and
    `orders_today=2`.
  - The item-7 operator report regenerated successfully at
    `2026-12-31T23:47:42Z`; Stage 1 was `in_progress(1/10)` and Stage 2
    `not_started(0/30)`.
  - Item 14 is therefore closed. Item 23 initially remained open for the
    broader manual dashboard/maintenance ordering-safety class and is now also
    closed below.

  **Acceptance criteria.**

  - IBC config persists `AcceptIncomingConnectionAction=reject` after restart.
  - Local worker API connectivity continues to function.
  - An untrusted/non-local API connection is not silently accepted.
  - The operational runbook documents any intentionally trusted Tailscale client
    IPs.

---

- [x] **15. P3 — Deployment shell scripts have CRLF line endings and some tools are broken**

  **Problem statement.** Deployment shell scripts in the repo and on the remote
  host use CRLF line endings. `status.sh` fails with shell syntax errors when
  run directly on Linux.

  **Evidence.**

  - Remote `deploy/ibgateway/*.sh` files are reported as CRLF scripts.
  - `status.sh` is CRLF and crashes on the remote host.
  - There is no `.gitattributes` enforcing shell-script line endings.

  **Why this matters.** Operational tools should work when needed during an
  incident. Line-ending inconsistency also creates noisy git diffs.

  **Fix direction.**

  - Normalize `.sh` files to LF.
  - Add `.gitattributes` rules for shell scripts and other text file types.
  - Re-deploy or re-copy scripts using a method that preserves LF.

  **Acceptance criteria.**

  - `status.sh` and health/deploy scripts run on Linux without CRLF errors.
  - Git no longer shows line-ending-only churn for these files.


  **Resolution - 2026-12-30.**

  - `.gitattributes` now enforces LF for Python, shell, systemd, markdown,
    lock, and other Linux deployment text files while preserving CRLF only for
    Windows `.bat`/`.ps1` files.
  - The contaminated Windows-copied remote checkout was replaced with a fresh
    Linux git checkout, so deployed files are canonical LF rather than
    line-ending-converted copies.
  - Deployment validation scans deployment shell/systemd/helper files and fails
    if any CR byte is present.
  - Post-migration inspection found zero CR bytes in remote
    `deploy/ibgateway/*.sh`, installed worker units, `/home/ubuntu/ibc/gateway-health.sh`,
    and `/usr/local/sbin/ibgateway-api-firewall`.
  - `bash /opt/autonomous-trade-alerts/deploy/ibgateway/status.sh` exited 0 and
    produced the full service/deployment/account status report. A manual
    `gateway-health.sh` run also exited 0 with `status=OK` and did not restart
    the healthy Gateway.
  - The clean checkout reports zero `git status --porcelain` lines, so there is
    no line-ending-only churn on the deployed host.

---

- [x] **16. P3 — Picker ranking artifacts are very large and retention is uncontrolled**

  **Problem statement.** Weekly picker ranking files are now tens of megabytes
  each. Retention/pruning is not obvious.

  **Evidence.**

  - Recent files in `accounts/DUR235447/picker/ranking_runs/` are roughly
    63–70 MB each.
  - Multiple weekly files are retained on the VPS.

  **Why this matters.** This is not urgent, but unbounded growth can eventually
  create disk pressure and makes backups/transfers slower.

  **Fix direction.**

  - Compress old ranking artifacts or store large monthly detail separately
    from compact selection summaries.
  - Define retention and pruning policy.
  - Keep enough detail for audit while avoiding unbounded growth.

  **Resolution - 2026-12-31.**

  - New ranking runs write two artifacts: a compact operational
    `<run_id>.json` summary and a byte-exact gzip full-detail archive
    `<run_id>.detail.json.gz`.
  - The compact summary preserves selection gates, monthly returns, settings,
    fees/slippage, round-trip counts, skip reasons, selected rows, and ranking
    metadata. It omits only verbose list-valued simulated `orders` and
    `reasons`; those remain in the compressed full-detail archive.
  - Migration of legacy full JSON reports was dry-run reviewed and then
    explicitly executed. Execution writes and verifies the gzip detail archive
    against the exact original bytes before replacing the operational JSON
    with the compact summary.
  - The VPS migration completed 9/9 reports with 9/9 detail hashes verified
    and reduced `ranking_runs` from 263,812,608 bytes to 24,194,498 bytes.
    A post-migration dry-run reported zero planned actions and zero errors.
  - Retention policy: keep the newest 13 compact reports uncompressed for
    operator use; compress older compact summaries as `<run_id>.json.gz`;
    retain full detail archives for 730 days and compact archives for 1825
    days. Never prune artifacts referenced by the active or pending selection,
    and never prune the latest report.
  - `picker-artifact-retention.timer` automates the policy weekly on Monday at
    18:00 America/New_York using `--all-accounts --execute`; it writes
    aggregate reports under `picker_artifact_reports/item16/all-accounts/`.
  - Manual use of `scripts/report_picker_artifact_retention.py` remains
    dry-run by default and requires explicit `--execute` before mutating
    artifacts.

  **Acceptance criteria.**

  - Ranking artifact size is bounded or compressed.
  - Retention policy is documented and automated.
  - Selection audit remains reproducible.

---

- [x] **17. P2 — Baseline benchmark FX/intraday reporting can mislead — CLOSED**

  **Problem statement.** The item-#7 report chain successfully generates, but
  two measurement-reporting issues can mislead the operator before the forward
  test is complete: the USD/CAD conversion rate used in baseline valuation
  snapshots appears stale/frozen, and same-session benchmark comparisons are
  presented without an explicit incomplete-session warning.

  **Evidence — 2026-12-31 baseline inspection.**

  - The first 40 post-reset `baseline_value.csv` snapshots, from
    2026-12-31T15:16:18Z through 2026-12-31T18:34:58Z, all recorded exactly
    `usd_cad_rate=1.4428301`. The state field `fx_rate_at_utc` advanced every
    worker cycle even though the rate value never changed, so that timestamp is
    a retrieval/sample timestamp rather than proof of a fresh market FX rate.
  - Live state repeatedly reported `fx_rates={'BASE': 1.0, 'CAD': 1.0, 'USD':
    1.4428301}`. An independent Yahoo `USDCAD=X` daily snapshot around the same
    time showed approximately `1.445` (itself an incomplete same-day value),
    roughly a 0.15% difference from the broker-ledger value. That difference is
    material relative to the modelled conversion-cost overlay.
  - `compare_baseline_to_zsp()` uses independent Yahoo FX data only when the
    baseline snapshot FX fields are missing. Because the stale broker-ledger
    values are present, the fallback does not correct them.
  - The report generated at 2026-12-31T18:35Z correctly showed Stage 2 as
    `not_due`, but the raw benchmark section already displayed
    `beats_zsp_cad=True` and a positive excess return while the portfolio was
    entirely cash and the first trading session was still in progress. The
    benchmark end row was the same calendar day, so Yahoo's current-session
    data may be incomplete or revised before the close.

  **Why this matters.** Item #7 explicitly requires measuring investor outcome
  in CAD with cash-time accountability and USD/CAD separation. A frozen broker
  ledger conversion rate can materially distort the CAD investor result even
  when USD trading P&L is correct. Separately, an incomplete-session benchmark
  comparison can look like a pass/fail result even though the formal Stage 2
  verdict is not due.

  **Fix direction.**

  - Keep raw `baseline_value.csv` append-only; do not rewrite historical rows.
  - In the report interpretation layer, prefer an independently fetched
    USD/CAD series for investor-outcome comparison when available. Report the
    broker-ledger rate separately as a diagnostic instead of treating it as a
    fresh market rate merely because it exists.
  - Record FX source, as-of date, and fallback behavior explicitly.
  - Mark same-day/incomplete benchmark and FX comparisons as preliminary.
    Avoid unqualified `beats_zsp_cad` presentation until the relevant session
    is complete; Stage 2's formal `economic_verdict` should remain the
    authoritative decision field.
  - Do not change strategy, picker, sizing, ordering, or trading gates for this
    measurement-reporting fix.

  **Acceptance criteria.**

  - The baseline report distinguishes USD strategy performance, broker-ledger
    conversion data, and independent market USD/CAD investor-outcome data.
  - Stale or missing broker FX cannot silently determine the final CAD result
    when independent FX data is available.
  - Incomplete same-session benchmark comparisons are visibly labelled as
    preliminary and cannot be confused with a completed forward-test verdict.
  - Regression tests cover stale broker FX with independent FX fallback and
    incomplete-session labelling.

  **Implementation update — closed and deployed.** Raw
  `baseline_value.csv` rows remain append-only and unchanged. The report
  interpretation layer now prefers an independently fetched Yahoo `USDCAD=X`
  pair whenever both ends are available, even when broker-ledger FX fields are
  present. Broker-ledger rates remain visible as diagnostics with their
  snapshot timestamps rather than silently determining investor-outcome CAD.
  The report records FX source, as-of dates, independent rates, broker rates,
  fallback reason, and end-data completeness. If independent FX is incomplete
  or unavailable, broker fallback is explicitly labelled stale-suspect.

  Raw same-session comparisons are also separated from completed verdicts.
  Before the relevant regular-session close, the report emits only
  `excess_vs_zsp_cad_preliminary` / `beats_zsp_cad_preliminary` plus explicit
  reasons; unqualified `beats_zsp_cad` appears only when benchmark and FX end
  data are complete. The consolidated Stage 2 decision treats a missing
  unqualified comparison as `benchmark_incomplete_or_preliminary` rather than
  an incorrect fail, and the operator report prints a preliminary excess label.

  Regression coverage includes independent-FX preference over frozen broker
  rates, broker fallback labelling, same-session preliminary/complete
  transitions, and Stage 2 behavior when the raw comparison is preliminary.
  Local and VPS full suites passed 662 tests. Production is deployed at
  `7697b93a186b4b0546db8bd554f793dbe749e9f6`. A fresh production report at
  `2027-01-01T18:55:34Z` used source `independent_yfinance_usdcad`, showed
  independent start/end rates separately from broker rates, printed
  `zsp_excess_preliminary`, and contained no unqualified `beats_zsp_cad`
  while the FX end row was still forming. Stage 2 remained `not_due`.

  **Follow-up hardening — 2027-01-02.** A later production report exposed a
  remaining date-anchoring defect: historical post-close worker artifacts were
  stored at UTC timestamps on 2027-01-01 even though they belonged to the
  2026-12-31 New York session. The benchmark layer keyed snapshots by UTC
  date, so the latest end date became the New Year holiday; Yahoo's holiday FX
  row was non-finite, independent FX was considered incomplete, and the report
  fell back to the stale-suspect broker ledger despite valid 2026-12-31 market
  data. Commit `38e47959a11b74f497d9446ec3b79cfa5c73db91` now keys benchmark
  valuation snapshots by their America/New_York regular-session date, excludes
  pre/post-close rows, ignores non-finite market-data rows, and exposes
  snapshot-selection diagnostics. Raw `baseline_value.csv` rows remain
  append-only and unchanged.

  Regression coverage includes non-finite holiday rows, bracketed-price end
  selection, and the exact post-midnight-UTC/holiday shape. Local and VPS full
  suites passed 742 tests. Production is deployed at the same commit with a
  clean checkout; dashboard HTTP 200, Gateway/dashboard/worker/Gateway-health
  units active, worker oneshot `Result=success`, no pause file, queue empty,
  positions unchanged (`CRWD=7`, `FTNT=9`, other controlled symbols zero),
  and order counters unchanged.

  A regenerated production report at `2027-01-02T03:14:07Z` used independent
  Yahoo FX rather than broker fallback, selected the 2026-12-31 regular-session
  endpoint `2026-12-31T20:58:09Z`, excluded 96 non-regular-session rows while
  retaining 68 regular-session rows, and marked benchmark/FX end data complete.
  The raw first-session excess versus ZSP was positive, but Stage 1 remains
  `in_progress (1/10)`, Stage 2 remains `not_started`/`not_due`, and this raw
  single-session comparison is not a forward-test pass.

---

- [ ] **18. P0 — Queued outside-RTH orders bypass execution controls and bookkeeping**

  **Problem statement.** Parked outside-regular-hours intents are flushed at the next regular-session open through a shortcut that does not pass through ordinary order sizing, hard-budget, order-cap, first-entry, or reconciliation logic.

  **Evidence.**

  - Before the local fix, `run_live_once()` flushed the queue before allocation-drift evaluation and before the per-symbol execution/accounting path.
  - Before the local fix, `flush_pending_queue()` cleared the whole queue up front and called `execute_intent()` directly. `_queue_gate` did not enforce the per-symbol daily cap, hard-budget drift, minute-oracle availability, current affordability, target membership, or stale-signal age.
  - Production-logic probe against the exact deployed commit: a parked 9-share buy produced `actions ['queue:AAA:filled']`, broker position `{'AAA': 9.0}`, `orders_today 0 {}`, and `first_entry None None`. A second probe showed `invested 1080.0`, `drift_status over_budget_pending_review`, and `over_budget True`; the over-budget state was detected only after the buy had executed.
  - A removed-symbol probe parked an `AAA` buy, then removed `AAA` from the active/configured book. The queued buy still executed, producing broker position `{'AAA': 2.0}` while the saved book contained only `BBB`; the worker then reported the position as unexplained drift.
  - A valid queued fill in `AAA` followed by a direct fill in `BBB` advanced the final position checkpoint without the queued shares entering the saved-share baseline, producing false `unexplained_position_drift` for the legitimate queued fill.
  - Archived production audit history had 432 `queued` rows but only 9 unique symbol/side/bar keys; 424 were duplicates of one old AAPL intent. No proof was found that a queue-originated production fill has already caused loss. This is latent but directly reproducible.
  - Fresh 2026-12-31 19:22 UTC state: queue empty, all controlled positions flat, target set within budget. That is temporary; new overnight first-entry signals can repopulate the queue.

  **Why this matters.** This one path can violate hard budget control, daily order caps, first-entry trailing protection, allocation target membership, minute-oracle fail-closed sizing, and accurate position reconciliation. A stale order can reopen a pruned symbol as an unmanaged position, and clearing the queue before execution can lose remaining intents after a crash.

  **Interim operational mitigation.** Before deployment, “queue currently empty” was not sufficient protection because the queue could repopulate after the close. The conservative expiry fix is now deployed, so manual queue clearing should not be necessary solely to prevent stale queued-order execution. Until item closure, still inspect the queue and audit before and after the next regular-session open and treat any `queue:<symbol>:filled` action as an incident.

  **Implementation update — 2026-12-31 after the 19:22 UTC refresh.**

  A conservative fix has been implemented and deployed to Paper. The old
  `flush_pending_queue()` execution shortcut has been removed. At the first
  regular-hours worker cycle, `expire_pending_queue()` now audits every parked
  row as `queue_dropped` with reason `stale_outside_rth_intent`, clears the
  queue, and never reconstructs or submits the stale intent. The ordinary
  per-symbol loop then recalculates decisions fresh in the same cycle, so any
  real order must pass the normal target, budget, minute-oracle, order-cap,
  first-entry, and reconciliation paths. Regression coverage now includes
  oversized queued buys, removed symbols, queued sells, counter/first-entry
  bookkeeping, preservation of provenance in expiry audit rows, and a fresh
  recalculated order after expiry. Full local suite: `589 passed in 14.53s`;
  the VPS deployment suite also passed with `589 passed in 13.57s`.

  **Deployment evidence — 2026-12-31 21:09 UTC.** The normal Paper deployment
  script deployed exact commit `7b599faf52cefe3da9c7a32f960d97d340581001` at
  `2026-12-31T21:05:16Z`, replacing `d63dd023daee`. The remote checkout was
  clean; dashboard, Gateway, Xvfb, firewall service, and worker timer were
  active. Static production inspection found `expire_pending_queue` references
  and no remaining `flush_pending_queue` reference in `app/live_worker.py` or
  `app/live/executor.py`. The first post-deploy worker cycle at
  `2026-12-31T21:08:22Z` completed successfully outside RTH with no actions,
  no skip, no position drift, queue empty, `orders_today=2`, and existing
  positions unchanged (`CRWD=7`, `FTNT=9`). Those positions were ordinary
  direct fills before deployment with first-entry metadata initialized
  (`CRWD` order `2868`, `FTNT` order `2870`). Because the queue was empty,
  no natural parked production row has expired yet; this item therefore
  remains in progress pending regular-session production evidence.

  **Carry-forward verification — 2027-01-01.** Later deployments, including
  fee-model commit `77a01372315dfc573922a2e22e5e0b207caa9fad`, still contain
  the same expiry implementation. A fresh production check after that
  deployment showed queue `{'intents': []}`, positions unchanged, order
  counters unchanged, and no worker pause file. The only post-deploy worker
  failure was the expected New Year holiday/non-RTH `no_prices` data gap. No
  queue-expiry evidence exists yet because no parked row existed.

  **Read-only verification procedure — prepared 2027-01-02.**

  The deployed `scripts/verify_regular_session_open.py` collector gathers
  queue, expiry-audit, worker-cycle, outage, position/order-counter, risk,
  baseline-metadata, and operations evidence without connecting to the broker
  or mutating trading state. It writes only timestamped evidence artifacts
  under the explicitly supplied `--out-dir`.

  On the VPS, run it shortly before the next regular-session open (expected
  2027-01-04 14:30 UTC, subject to the NYSE calendar):

  ```bash
  cd /opt/autonomous-trade-alerts
  /opt/autonomous-trade-alerts-venv/bin/python scripts/verify_regular_session_open.py \
    --state-root /var/lib/autonomous-trade-alerts/paper \
    --account-id DUR235447 \
    --label preopen \
    --out-dir /var/lib/autonomous-trade-alerts/paper/verification/regular-session-open
  ```

  Run it again promptly after the first data-bearing regular-hours worker
  cycle. The worker timer runs every five minutes, but the first cycle after
  the 14:30 UTC open is still in the hourly-data warmup/delay window. On a
  normal open the first confirmed opening-hour bar may appear at roughly
  15:15 UTC with delayed Paper data, and the conservative warmup window can
  extend to about 15:45 UTC. Start checking around 15:15 UTC, then retry
  every 5-10 minutes if the report still says
  `waiting_for_regular_data_cycle`:

  ```bash
  cd /opt/autonomous-trade-alerts
  /opt/autonomous-trade-alerts-venv/bin/python scripts/verify_regular_session_open.py \
    --state-root /var/lib/autonomous-trade-alerts/paper \
    --account-id DUR235447 \
    --label postopen \
    --out-dir /var/lib/autonomous-trade-alerts/paper/verification/regular-session-open
  ```

  Inspect the printed summary plus
  `verification/regular-session-open/latest-preopen.json` and
  `latest-postopen.json` under the Paper state root. Interpretation:

  - `expiry_evidence_ok`: positive closure evidence — at least one
    `queue_dropped` audit row has payload reason `stale_outside_rth_intent`
    or a latest-cycle `queue:<symbol>:expired` action exists, and the queue is
    empty.
  - `no_parked_queue_evidence`: the queue was already empty and no natural
    parked row expired; item 18 remains evidence-blocked rather than closed.
  - `waiting_for_regular_data_cycle`: wait for a regular-hours cycle with
    broker market data; this is not negative evidence.
  - `review_required_queue_still_present` or `review_required_file_errors`:
    inspect manually before drawing conclusions.
  - `incident_queue_fill_detected`: a `queue:<symbol>:filled` action is
    present. Preserve artifacts, pause the worker, and investigate before
    further trading.
  - `incident_stale_decision_fill_detected`: a fill inside the current regular
    session used a prior-session decision-price bar. This is durable audit
    evidence of a stale/queued decision even if a later worker cycle has
    already overwritten the latest-cycle action list. Treat it with the same
    incident response. A conservative first response is:

    ```bash
    touch /var/lib/autonomous-trade-alerts/paper/live-worker.pause
    systemctl stop live-worker.timer
    ```

  The default audit lookback is 72 hours so weekend opens are covered. Run
  the post-open snapshot promptly because direct `queue:<symbol>:filled`
  detection uses the latest-cycle action list, which later cycles can
  overwrite. The audit's `queue_dropped` rows are the durable positive expiry
  evidence, and prior-session decision-bar fill analysis provides additional
  durable stale-fill evidence. A 2027-01-02 deployment smoke run wrote only
  the evidence artifacts and left the live
  queue/state/cycle/outage/risk/baseline/audit file hashes unchanged.

  After the scheduled artifact collection, summarize the timestamped evidence
  with the read-only analyzer:

  ```bash
  cd /opt/autonomous-trade-alerts
  /opt/autonomous-trade-alerts-venv/bin/python scripts/analyze_regular_session_open_evidence.py \
    --artifact-dir /var/lib/autonomous-trade-alerts/paper/verification/regular-session-open \
    --out /var/lib/autonomous-trade-alerts/paper/verification/session-open-analysis-latest.json
  ```

  `positive_queue_and_freshness_evidence` is the clean paired item-18/item-41
  outcome. `queue_expiry_evidence_waiting_for_freshness` or
  `freshness_evidence_no_queue_expiry` means one half has positive evidence
  and the other remains inconclusive. `regular_cycle_observed_waiting_for_evidence`
  and `waiting_for_regular_data_cycle` require more time or artifacts rather
  than incident response. Treat `review_required_evidence` as a manual-review
  stop and any `incident_*` status as a trading incident using the response
  above. The analyzer only reads timestamped artifacts; it excludes rolling
  `latest-*.json` copies and its own `session-open-analysis-*` outputs.

  The strengthened detector is deployed at
  `a905cacb4b8f5487e98c9035a06a6b04157528d1`. The SSH client connection was
  reset while the deployment output was streaming, so the remote completion
  line was not observed live; however the deployment-completion record was
  written at `2027-01-02T05:45:22Z`, the checkout was clean at the exact
  commit, services/timers recovered, no pause file existed, dashboard HTTP
  was 200, and a deliberately rerun VPS suite passed `776 passed in 18.17s`.
  A post-deployment rehearsal artifact at `20270102T144237Z-rehearsal-v2.json`
  correctly printed `stale_decision_fills=0`, remained
  `waiting_for_regular_data_cycle` outside RTH, and exited 0 without mutating
  trading state.

  The collector was extended at
  `5c2757416330eeafe780711369d9df83b5e4e6da` so the same artifacts also carry
  the item-41 hourly freshness summary, including policy, expected bar end,
  per-symbol freshness status/problems, fresh regular-cycle evidence,
  stale-rejection evidence, and explicitly visible missing metadata. The
  extended collector deployed cleanly with `813 passed` on the VPS. A
  rehearsal artifact at `20270102T163017Z-rehearsal-freshness.json` correctly
  remained `waiting_for_regular_data_cycle` outside RTH and printed
  `hourly_freshness=missing` because the weekend cycle had no broker data.

  To avoid depending on manual availability at the open, a read-only tmux
  collector was started on the VPS at `2027-01-02T16:33:28Z` as session
  `regular-open-verify-20270104`. It sleeps until the relevant times and then
  runs only the verification collector, writing artifacts under the Paper
  state root at `verification/regular-session-open/` for labels `preopen`
  (14:20 UTC), `postopen-1515`, `postopen-1525`, `postopen-1545`,
  `postopen-1610`, `postopen-1625`, and `postopen-1710`. Its log is
  `collect-20270104.log` in the same directory. It does not connect to the
  broker, inspect broker orders, pause the worker, or mutate trading state;
  the manual commands above remain the fallback if the VPS or tmux session is
  restarted. A second read-only tmux session, `regular-open-analysis-20270104`,
  is scheduled for 17:15 UTC to run the evidence analyzer and write
  `verification/session-open-analysis-<timestamp>.json` plus
  `verification/session-open-analysis-latest.json`; its log is
  `verification/analyze-regular-open-20270104.log`. The analyzer scheduler was
  added after deployment commit `4c0d2455a84872a85d6034be8647e9793d903cc2`,
  whose VPS suite passed `818 passed`; the rehearsal analysis correctly
  reported `waiting_for_regular_data_cycle` from the weekend artifacts.

  Because tmux is not durable across a host reboot, date-guarded user-crontab
  fallbacks were added after the tmux schedulers. The cron service is active.
  At 14:10 UTC on January 4,
  `verification/cron-collect-regular-open-20270104.sh` starts the same
  collector if it is not already holding its lock; at 17:12 UTC,
  `verification/cron-analyze-regular-open-20270104.sh` starts the same
  analyzer if needed. Both wrappers exit unless the UTC date is exactly
  `2027-01-04`, so the annually matching cron time is inert after this use.
  The wrong-date wrapper path was smoke-tested with exit 0; shell syntax
  passed; the installed entries are visible in `crontab -l` under the comment
  `regular-open-verification-20270104`. This backup scheduling mechanism is
  read-only with respect to trading state in the same sense as the underlying
  collector/analyzer.

  For the item-7 baseline half of the same review, continue using the
  existing report command documented in item 7; it is intentionally separate
  because it writes the baseline report artifact and can perform benchmark
  interpretation work unrelated to queue expiry.

  **Fix direction.** The implemented conservative direction is to delete direct execution of parked intents and recalculate fresh decisions at the open. Any future attempt to restore executable queued orders must be treated as a new design review: it would need expiry, current-book membership, affordability, target membership, minute-oracle freshness, hard-budget drift, daily-cap enforcement, ordinary post-fill bookkeeping, and crash-safe consumption before submission.

  **Acceptance criteria.** No code path reconstructs or submits persisted queued intents. Regression tests cover oversized queued buys, queued sells, removed-symbol buys, stale intent expiry, counter/first-entry bookkeeping, provenance preservation, and fresh recalculated orders after expiry. Any fresh recalculated order must update counters, first-entry state, audit, and reconciliation exactly like an ordinary order. Closure additionally requires deployment to the VPS and production evidence that parked rows expire without order submission.

---

- [x] **19. P1 — Control-plane writes can be overwritten by a running worker — CLOSED**

  **Problem statement.** The item-#2 fix covered allocation writes sharing the worker's in-memory state, but external dashboard/control writes can still race stale whole-object worker saves.

  **Evidence.** A controlled probe printed `before True 5`, `midcycle_file False 2`, and `after True 5 clobbered True`: the mid-cycle external change to `trading_enabled=False` and `daily_order_cap=2` was overwritten back to `True` and `5`. The worker loads config/state near cycle start; control helpers independently rewrite them; the worker later writes accumulated state and, when `use_account_cash` is enabled, rewrites config to mirror NAV. Emergency pause is partially mitigated by the separate risk file, but config/risk can diverge and budget/cap/symbol/strategy edits can genuinely be lost.

  **Fix direction.** Serialize mutations behind a lock/versioned transaction or make the worker consume explicit control commands. Move volatile NAV mirrors out of user-controlled config. Before final save, reload/merge control fields or fail loudly on version conflict.

  **Implementation update — closed and deployed.**

  Commit `1d4fabf` (`Serialize live control-plane mutations`) implements the
  control-plane repair on top of item-22 durable writes:

  - `app/atomic.py` now provides a small cross-process `FileLock` using
    `flock` on Linux and byte-range locking on Windows.
  - `app/live/control_plane.py` maps config/state/risk mutations for one
    account onto the same `.control-plane.lock` critical section and provides
    transactional JSON-object updates.
  - `update_live_config()` rereads the current config inside that lock before
    applying a narrow mutation. Worker startup now patches only `mode`, and
    the routine NAV mirror patches only `total_cash`; neither rewrites the
    worker's stale whole config object.
  - Picker apply/remove, dashboard budget/cap edits, maintenance resets, and
    allocation-change state updates use transactional load/mutate/write paths
    rather than stale whole-object config/state rewrites.
  - The worker captures a base copy of `state.json` at cycle load and performs
    a serialized three-way merge before the final state write. Independent
    operator and worker changes are merged. True leaf conflicts are resolved
    explicitly — operator control fields such as the budget echo and target
    drift approval win; worker safety/runtime fields otherwise win — and are
    recorded as `control_plane_write_conflict` audit events rather than
    silently disappearing.
  - The worker rereads config/risk at the last order-capable point. A disable
    or lower cap made while the cycle was calculating or waiting therefore
    blocks a not-yet-submitted order and writes `control_gate_blocked_order`.
  - Risk enable/disable/auto-stop transitions now update the sibling config
    inside the same control-plane lock. If legacy state or a crash leaves
    config and risk disagreeing, the next worker cycle forces both sides off,
    audits `control_plane_divergence`, and requires explicit operator
    re-enable; it never resolves a divergence upward into enabled trading.

  Regression coverage proves the original reproducer shape: a mid-cycle
  `trading_enabled=False`, `daily_order_cap=2`, budget `800`, and added
  symbol/threshold edit all survive a worker cycle whose NAV mirror still
  writes; the not-yet-submitted buy is blocked; state keeps the operator
  budget echo. Additional tests cover cross-process lock exclusion, three-way
  independent merges/conflict resolution, config/risk divergence fail-closed
  behavior, and risk auto-disable consistency. The full local suite passed
  with `618 passed in 20.05s`.

  Deployment evidence: exact commit `1d4fabfdc6d252b27ca782e1c3ea4d45a18bf65f`
  was deployed at approximately `2027-01-01T03:05Z`. The VPS deployment suite
  passed `618 passed in 16.40s`; the checkout was clean. Dashboard, Gateway,
  Xvfb, API firewall, and worker timer were active. The first post-deploy
  worker cycle at `2027-01-01T03:06:17.514807+00:00` completed with
  `ok=True`, no actions, no skip/error, no integrity incident, no outage, no
  pause file, unchanged positions (`CRWD=7`, `FTNT=9`), unchanged order
  counters (`orders_today=2`), consistent config/risk/last-cycle enablement
  (`True/True/True`), `.control-plane.lock` present, and zero temporary files.
  This closes item 19. Broker-order draining around manual rebalance/reduce
  and maintenance was subsequently closed in item 23.

  **Acceptance criteria.** Regression tests prove mid-cycle budget/cap/trading/symbol edits survive or are visibly rejected as conflicts; config and risk cannot diverge silently; routine worker NAV/state writes do not rewrite unrelated controls.

---

- [x] **20. P1 — New-account budget can seed to full account cash instead of the approved budget**

  **Problem statement.** Account setup validates and stores `budget_usd` in the registry but does not write that approved budget into live config. If live `trading_budget_usd` is missing/null, the worker seeds it from full account `spendable_usd`.

  **Evidence.** `add_bot_account()` creates registry/account directories but no budgeted live config. Worker first-run logic sets `config.trading_budget_usd = snapshot.spendable_usd` when the field is `None`. Narrow production-code probe: `before_budget None`, then `seeded trading_budget_usd=5000.00 from spendable_usd`, then `after_budget 5000.0`. The current controlled account is mitigated by explicit `trading_budget_usd=10000.0`; this is a future-account/config-loss hazard. Related accounting expressions still sometimes use `trading_budget_usd or total_cash`, conflating explicit zero with missing and potentially treating native-currency NAV as USD.

  **Fix direction.** Write the approved registry budget before activation; treat a missing live budget as a setup error in broker modes; remove or strictly migration-gate auto-seeding; define one contract for `None`, explicit zero, native cash, and USD budget.

  **Implementation and deployment evidence — closed 2027-01-01.**
  Commit `600f736` (`Bind approved account budgets before activation`) is deployed
  on the Paper VPS. `add_bot_account()` now writes the operator-approved registry
  `budget_usd` into the new account's live config before the registry save, and
  removes partially created account state if a later setup step fails. The
  worker no longer seeds `trading_budget_usd` from whole-account
  `spendable_usd`: order-enabled `broker_paper`/`live` configurations fail closed
  both at worker startup and before any broker-order cycle when the explicit
  budget is `None`. Legacy `total_cash` fallback is confined to non-ordering
  simulation paths through a helper that preserves explicit zero as zero.

  Explicit-zero semantics were corrected through allocation targeting and buy
  sizing: zero is not replaced by `total_cash`, zero-budget target sets target
  zero shares, and held active positions receive required full-exit quantities
  even when buy reference prices are unavailable. The residual
  `effective_buy_pool(None, ...)` whole-account-cash fallback was removed; the
  helper now requires an explicit numeric budget, and the remote money view no
  longer presents whole-account cash as deployable when the explicit budget is
  missing. The broader registry-versus-live display relabeling remains item 29.

  Regression coverage includes new-account registry/live equality, rollback
  after a failed registry write, picker-apply budget preservation, missing
  budget fail-closed behavior in both account-cash and fixed-book broker
  configurations, worker startup refusal before broker connection, explicit-zero
  full exit, zero-budget target generation without buy prices, and numeric-zero
  buy-pool behavior. The full suite passed locally with `598 passed in 13.78s`
  and again in the deployed VPS checkout with `598 passed in 13.64s`.

  Production verification: the VPS checkout is clean at exact commit
  `600f7360526c51eb12cdaf6b083ca66f69fa4b49`; dashboard, Gateway, Xvfb, API
  firewall, and worker timer are active; the worker service is inactive only
  between normal oneshot cycles. The first post-deploy worker cycle at
  `2027-01-01T01:15:13.649060+00:00` completed with `ok=True`, no actions, no
  skip, no pause file, and unchanged positions (`CRWD=7`, `FTNT=9`), order
  counters (`orders_today=2`; `CRWD=1`, `FTNT=1`), queue length zero, and live
  budget `10000.0`. Static inspection of the deployed worker/budget/config code
  found zero remaining full-spendable auto-seed references. A non-invasive VPS
  smoke test in a temporary state root created a test account with approved
  budget `1234.0` and printed `registry_budget=1234.0 live_budget=1234.0
  broker_modes_fail_closed=True`; it did not touch the real registry, account
  state, broker, or orders.

  **Acceptance criteria.** New-account integration tests prove registry/live budgets match before activation; missing/null budget fails closed; explicit zero means zero/full-exit everywhere.

---

- [x] **21. P1 — Paper/live account-type validation is incomplete**

  **Problem statement.** Paper/live separation depends heavily on environment variables, port conventions, and the Gateway login. The connected account type is not independently validated before order submission.

  **Evidence.** Current separation evidence is good (`BOT_DEPLOYMENT=paper`, localhost port 4002, no live confirmation, `DU...` Paper account), and no current misconfiguration was found. However, a nominal `broker_paper` worker is not hard-proven to be connected to a paper account; a bad `IB_PORT` or Gateway login could bypass the intended boundary.

  **Fix direction.** At startup validate expected account ID, account type/paper flag when exposed by the API, deployment mode, host, and port as one consistency check. Fail closed before market-data/order paths on mismatch and write a non-secret attestation to audit/state.

  **Implementation and deployment evidence — closed 2027-01-01.**
  Commit `88073fc` (`Validate IBKR deployment identity before trading`) is deployed
  on the Paper VPS. The new broker connection policy requires a localhost API
  endpoint, requires port `4002` for Paper and port `4001` for Live, validates
  the configured endpoint before opening the socket, then validates managed
  account membership and expected account identity immediately after connection
  and before any market-data or order call. Validated broker instances pin that
  account identity so a later account override or mutation cannot silently
  switch order scope. Order-capable worker startup, dashboard Save &
  rebalance/Reduce execution, and the baseline-reset script all use the
  validated constructor. `live_dry_run` now follows its existing Live deployment
  classification and defaults to the Live endpoint rather than the Paper port.

  IBKR does **not** expose a definitive paper-account boolean through the API.
  A read-only production probe of the Paper Gateway returned managed account
  `DUR235447` and `AccountType=INDIVIDUAL`, showing that `AccountType` is the
  legal account structure rather than a paper/live flag. The attestation
  records that legal structure, but the paper/live guard is the strict endpoint
  contract plus the fail-closed DU paper-account ID-family convention: Paper
  requires a `DU` account ID and Live rejects one. This is deliberately
  conservative; an unusual but legitimate non-DU paper account would fail
  closed rather than be trusted.

  Successful validation writes atomic non-secret state to
  `ibkr_connection_attestation.json`; failures write the same attestation when
  the failure is known and write `last_cycle.error=ibkr_connection_policy_failed`
  without marking a transient outage. Regression coverage includes port/host
  mismatches, missing/unmanaged accounts, non-DU accounts in Paper, DU accounts
  in Live, failure before socket connection on wrong port, failure before
  market data on wrong account family, Live's default port `4001`, explicit
  deployment-environment requirements for order paths, constructor attestation,
  and rejection of post-validation account switching. The full suite passed
  locally with `607 passed in 14.25s` and in the deployed VPS checkout with
  `607 passed in 13.22s`.

  Production verification: the VPS checkout is clean at exact commit
  `88073fc4a6f8c6b58201571c43961352b56e24c2`; dashboard, Gateway, Xvfb, API
  firewall, and worker timer are active; the worker service is inactive only
  between normal oneshot cycles. The first post-deploy worker cycle at
  `2027-01-01T02:15:51.046228+00:00` completed with `ok=True`, no actions, no
  skip/error, no pause file, queue length zero, unchanged positions
  (`CRWD=7`, `FTNT=9`), and unchanged order counters (`orders_today=2`). Its
  attestation reported `ok=true`, `deployment=paper`, `mode=broker_paper`,
  `host=127.0.0.1`, `port=4002`, `expected_port=4002`,
  `account_id=DUR235447`, `account_id_family=paper_du_prefix`,
  `managed_account_count=1`, `account_type=INDIVIDUAL`, and no errors. The
  same concise attestation is visible in `last_cycle.ibkr_connection`.

  **Acceptance criteria.** Paper mode cannot submit through a live account even with a manually wrong port; live mode requires explicit confirmation plus matching live account identity/type; regression tests cover mismatched combinations.

---

- [x] **22. P1 — Safety-critical file writes are not uniformly atomic or recoverable — CLOSED**

  **Problem statement.** Some allocation-control writes are atomic, but important runtime files still use direct writes or whole-file rewrites.

  **Evidence.** Worker final `_save_state()`, `save_live_config()`, `RiskController._write()`, alert cooldown writes, and `AuditLog.prune()` use direct `write_text`/rewrite patterns rather than one uniform write-temp/fsync/atomic-replace protocol. A crash or power loss can truncate/corrupt active files. Invalid JSON generally makes the worker fail closed, but recovery becomes manual and avoidable.

  **Fix direction.** Use one durable atomic-write helper everywhere, retain last-known-good backups, and define fail-closed corrupted-file behavior with operator alerts.

  **Implementation update — closed and deployed.**

  `app/atomic.py` is now the single durable replacement protocol for regular
  application state files: a unique same-directory temporary file is written,
  flushed, file-fsynced, atomically renamed with retry, and followed by a
  best-effort directory fsync on POSIX. `write_json_atomic()` and
  `write_text_atomic()` can retain a single-generation `<name>.bak` copy of the
  pre-write active file. Backups are operator recovery evidence only; the
  application does not silently treat stale backups as authoritative state.

  The direct-write/rewrite paths identified in this item were converted:
  worker state and `last_cycle`, live config, risk state, capital plan,
  execution queue, active selection, allocation target state, outage marker,
  idempotency records, alert cooldown state, audit pruning, picker/manual
  artifacts, reports, deployment markers, calibration metadata, and related
  maintenance scripts. Audit append/prune operations also fsync their file and
  directory before reporting success. `app/ibc_hardening.py` remains a
  separate maintenance-script writer because it mutates host configuration and
  reports rather than trading state; regular application JSON writers no
  longer use ad hoc temp/rename implementations.

  Corrupt safety-critical `config.json`, `state.json`, or `risk.json` now
  fails closed before broker startup/order paths. Item 28 later extended the
  same validation to `capital_plan.json` so a malformed allocation cannot
  silently disappear. The worker writes an
  atomic `integrity_incident.json`, appends `state_integrity_failure`, marks
  the account outage, records `state_integrity_failure` in `last_cycle`, and
  sends a risk alert. It does not overwrite, delete, quarantine, or silently
  restore the corrupt file; operator repair/review remains mandatory.

  Fault-injection coverage proves that replacing the active file after a
  simulated pre-rename interruption raises while preserving the previous
  byte-for-byte active JSON and cleaning temporary files. Backup tests prove
  the previous complete JSON generation is retained. Audit-prune injection
  proves the original JSONL remains intact after interruption, and a later
  successful prune retains the pre-prune backup. Parameterized worker tests
  cover corrupt config/state/risk and verify the visible incident, outage,
  audit row, risk alert, and nonzero worker exit. The full suite passed
  locally with `613 passed in 16.61s`.

  Deployment evidence: implementation commit `9a8f5730359ffe7b6ac3d4eb5de4e153d407de32`
  was deployed at approximately `2027-01-01T02:44Z`. The VPS deployment suite
  passed `613 passed in 16.02s`; the checkout was clean at the exact target.
  Dashboard, Gateway, Xvfb, API firewall, and worker timer were active. The
  first post-deploy worker cycle at `2027-01-01T02:46:10.258986+00:00`
  completed with `ok=True`, no actions, no skip/error, no integrity incident,
  no outage, unchanged positions (`CRWD=7`, `FTNT=9`), unchanged order
  counters (`orders_today=2`), and zero leftover temporary files.
  `state.json.bak` and `config.json.bak` were created after their post-deploy
  writes; `risk.json.bak` remained absent because the already-valid risk file
  had not needed a post-deploy mutation. This closes item 22. Control-plane
  logical lost updates remain separate under item 19: atomic durability does
  not by itself serialize stale in-memory writers.

  **Acceptance criteria.** Fault-injection tests prove interrupted writes never activate partial JSON; corrupt state/config/risk causes a visible fail-closed incident rather than silent defaults; audit pruning is atomic and tested.

---

- [x] **23. P1 — Manual and maintenance actions can race or interrupt in-flight broker orders**

  **Problem statement.** Manual rebalance/reduce/full-exit flows stop the worker but do not prove broker orders are drained and stable before placing new orders. Before the local preflight correction, the prepared item-14 wrapper stopped only the worker timer, not an already-running worker service.

  **Evidence.** `_pause_live_worker()` stops both timer and service, but termination can interrupt order placement/waiting and leave broker-side outcome uncertain; manual planning proceeds from positions without an explicit open-order drain/verification step. Before the local preflight correction, `apply_ibc_incoming_api_hardening.sh` executed `sudo systemctl stop live-worker.timer` but did not stop/wait for `live-worker.service` before restarting Gateway, and it did not create timestamped backups of `config.ini`/`jts.ini` before mutation. No current production incident from this race was found.

  **Fix direction.** After stopping the worker, list/cancel/retire scoped bot open orders, verify terminal state and stable positions, then proceed. Consider a shared maintenance lock for dashboard, deployment, and Gateway automation. The item-14 wrapper correction implemented locally is narrower: wait for the service rather than kill it, verify no open orders before restart, and back up configs before mutation.

  **Implementation update — narrow item-14 preflight, deployed.**

  The hardening wrapper now stops the worker timer, waits for any active
  `live-worker.service` cycle to finish naturally for up to `WORKER_WAIT_SECONDS`
  (default 600), and refuses maintenance rather than killing a cycle inside
  broker/order logic. After the service is idle, `scripts/check_ibkr_open_orders.py`
  performs a read-only all-clients `reqAllOpenOrders` preflight and the wrapper
  fails closed if the broker cannot be queried or any open order remains. Both
  `execute` and `restart-verify` now create timestamped permission-restricted
  backups of `config.ini` and `jts.ini` with SHA-256 manifests before mutation.
  The port wait uses an exact `ss` listener filter for the configured API port
  instead of a broad substring match. A real read-only VPS probe using
  `reqAllOpenOrders` connected successfully and returned zero open orders during
  implementation. Local verification: focused tests `21 passed`; full suite
  `591 passed in 13.91s`; `bash -n` passed.

  Deployment evidence: commit `f8325a4ad40aea74200577e51861b4d21a981573` was
  deployed at `2026-12-31T22:24:19Z`, replacing `7b599fa`. The VPS deployment
  suite passed `591 passed in 13.01s`; the checkout was clean; dashboard,
  Gateway, firewall, and worker timer were active. Remote `bash -n` passed.
  The deployed open-order probe connected with read-only client `94` and
  returned `open_order_count=0`. The non-mutating hardening report still
  correctly showed `needs_hardening`, `AcceptIncomingConnectionAction=accept`,
  and `TrustedIPs=['127.0.0.1']` because runtime activation has not yet been
  approved/performed. The first post-deploy worker cycle at
  `2026-12-31T22:24:15Z` completed successfully outside RTH with no actions,
  no skip, no position drift, queue empty, and positions unchanged
  (`CRWD=7`, `FTNT=9`). This does **not** close item 23: manual dashboard
  rebalance/reduce/full-exit flows still need their own termination-during-order
  tests, stable-position verification, and ideally a shared maintenance lock.

  **Implementation update — shared maintenance ordering safety, deployed.**

  Manual dashboard rebalance/reduce/full-exit execution now uses the canonical
  deployment maintenance lock at `<state-root>/.maintenance.lock` before
  touching worker or broker state. It stops only `live-worker.timer`, waits for
  any already-running `live-worker.service` oneshot to finish naturally, and
  never terminates the service inside broker/order logic. Before planning or
  submitting manual orders, the broker must prove zero open orders, positions
  must remain stable across a short settle window, and open orders are checked
  again after that window. Failure writes a `manual_maintenance_blocked` audit
  row with cause `manual_order_drain_blocked` and refuses before order
  submission. If broker state cannot be proven stable, the worker timer remains
  stopped for operator inspection; after a successful quiescence check, the
  normal `finally` path restarts the timer when the manual action finishes.
  Ambiguous open orders are not blindly cancelled by dashboard manual actions
  because IBKR does not provide reliable bot-versus-manual ownership metadata;
  refusing is the fail-closed behavior.

  Shared maintenance coordination is now used consistently:

  - dashboard/manual order-capable actions use the Python `FileLock` form of
    the deployment lock;
  - the item-14 Gateway hardening wrapper uses POSIX `flock` on the same lock
    file for both configuration mutation and `restart-verify`;
  - the Paper deployment script acquires the same lock, stops the worker timer,
    waits for the worker service to become naturally idle, and no longer stops
    `live-worker.service` as part of deployment;
  - the baseline-reset maintenance script uses the same lock and worker-drain
    helper;
  - scoped baseline-reset cancellation now waits until cancelled orders
    disappear from open-order state and verifies stable positions before
    flattening, while leaving unrelated out-of-scope orders untouched.

  Regression coverage proves an active worker is never terminated and no manual
  order is submitted while it remains active; open broker orders block manual
  execution and produce the expected audit row; position changes and orders
  appearing during the settle window fail closed; scoped cancellation waits for
  terminal drain visibility; unrelated open orders are not cancelled; and the
  root maintenance lock serializes concurrent actions. Local full suite:
  `639 passed in 21.62s`.

  Deployment evidence: implementation commits `cf1a107` and `e56d3bb` were
  deployed as exact commit `e56d3bb113e2fba5f8bfcbfed8defb6688f8df7d`. The VPS
  deployment suite passed `639 passed in 17.60s`; the checkout was clean at the
  exact target; dashboard, Gateway, Xvfb, API firewall, and worker timer were
  active; both deployment shell scripts passed `bash -n`; static deployed-code
  inspection found the maintenance module, deployment drain helper, and shared
  Gateway lock. A live read-only all-clients broker probe returned
  `open_order_count=0`. A real VPS lock-interoperability probe held the lock
  with shell `flock`, proved Python `FileLock` acquisition was blocked, and then
  acquired successfully after shell release. The first post-deploy worker
  cycle at `2027-01-01T03:37:23.207051+00:00` completed with `ok=True`, no
  actions, no error/skip, empty queue, positions unchanged (`CRWD=7`,
  `FTNT=9`), and order counters unchanged (`orders_today=2`, `CRWD=1`,
  `FTNT=1`). The deployment of this exact commit necessarily used the prior
  deployment script, so the new deployment-drain path was static/test verified
  rather than naturally exercised; the worker was confirmed inactive before
  deployment. Future deployments use the corrected script. This closes item 23.

  **Acceptance criteria.** Termination-during-order tests prove manual flow refuses to continue until broker order state is known/stable; item-14 cannot restart Gateway while the worker service is active; config backups exist before every mutation.

---

- [x] **24. P2 — Worker and picker services lack finite execution timeouts**

  **Problem statement.** Key oneshot services can hang indefinitely, suppressing future timer activations without a clear failure.

  **Evidence — fresh 2026-12-31 check.** `live-worker.service` and `picker-rank.service` both report `TimeoutStartUSec=infinity` and `RuntimeMaxUSec=infinity`. Normal inactivity between timer runs is expected; the concern is a process that never exits.

  **Resolution — deployed 2027-01-01 UTC.** The deployed systemd units now use finite workload-appropriate oneshot start timeouts: `live-worker.service` 15 minutes, `picker-rank.service` 6 hours, `picker-summary.service` and `picker-artifact-retention.service` 15 minutes, and `gateway-health.service` 5 minutes. Because systemd reports `RuntimeMaxSec` as ineffective for `Type=oneshot`, `TimeoutStartSec` is the intentional effective bound. Each unit also has an `ExecStopPost` hook invoking `/opt/autonomous-trade-alerts/scripts/report_service_timeout.py` by absolute path with the production state root. The reporter no-ops for ordinary non-timeout failures, records timeout evidence in `service_timeouts.jsonl`, sends a distinct `[OPS] ... killed by systemd timeout` email in production, preserves the evidence record if email fails, and records email delivery outcome in the ops row.

  **Verification.** Local full suite passed 644 tests; VPS deployment suite passed 644 tests. Production unit inspection at application commit `690ff3148e2391af6ad7cd0870f64b4b08ef843f` confirmed the five intended timeout values, absolute reporter paths, successful latest unit results, and no unexpected production `service_timeouts.jsonl` rows. A transient controlled `item24-timeout-probe.service` with `Type=oneshot`, `TimeoutStartSec=3s`, and `--no-email` was deliberately made to sleep past its timeout. First activation produced `Result=timeout`, killed the process, and wrote durable evidence containing `result=timeout`, `exec_main_status=TERM`, `email_sent=false`, and `reported=true`; a second activation then completed with `Result=success` and `ActiveState=inactive`, proving the timeout did not suppress future activations. The transient unit, script, marker, and temporary state root were removed after verification. Normal application services and timers were healthy after the probe.

  **Remaining operational note.** Normal long picker ranking remains bounded at six hours rather than infinite. If legitimate future workloads approach that bound, raise it deliberately with evidence rather than restoring infinity.

---

- [x] **25. P2 — Alert cooldowns are mis-scoped and written before send success**

  **Problem statement.** Alert throttling can suppress critical events even when the first email never reached the operator, and cooldown state is not reliably account-scoped.

  **Evidence.** `_cooldown_blocks()` wrote the timestamp before `send_live_event_email()` was attempted. Missing credentials or SMTP/network failure could therefore suppress the event for six hours. The default path was legacy `ROOT/state_live/alert_cooldown.json`, not the account-scoped path. Fresh VPS evidence before the fix: the account-scoped file was dated 2026-12-01 while the legacy root-level file was updated 2026-12-31 15:51. Cooldown keys were per kind rather than account/symbol/incident.

  **Resolution — deployed 2027-01-01 UTC.** Cooldown state is now a versioned structured document keyed by deployment, account, alert kind, and incident identity. A cooldown timestamp is recorded only after the email sender returns success; a false return or SMTP/network exception leaves no suppression timestamp, so the next cycle can retry. Risk incidents use explicit stable identities for daily order caps per symbol, reject storms per symbol, short positions per symbol, position drift, state-integrity failures per corrupted file kind, and interrupted capital plans per allocation ID; the body headline remains a backward-compatible fallback. Worker and dashboard control paths pass the account-scoped `LivePaths.alert_cooldown_path` explicitly, so the legacy root-level cooldown file is not used by production order-capable paths. Legacy flat kind-to-timestamp JSON is deliberately ignored rather than imported because it lacks account/incident identity; it is overwritten only after a future successful scoped send, while the old root-level file is left inert as historical state.

  **Verification.** Local full suite passed 649 tests; VPS deployment suite passed 649 tests. Production is deployed at `b41f3ac7fde9c41583364cbc4245c160f99f120b`. A controlled no-real-email smoke probe on the VPS verified that two failed sends both attempted delivery and wrote no cooldown file; after switching the injected sender to success, repeat disconnect and same-incident risk alerts were suppressed while a distinct incident and a distinct account still sent. The resulting temporary schema had version 2 with entries for `default`, `daily-order-cap-crwd`, and `reject-storm-crwd` across `DUR235447`/`DUOTHER`; the temporary state root was removed. The legacy production root file remained untouched, and the first post-deploy worker cycle at `2027-01-01T04:23:48.653271+00:00` completed successfully with no actions/errors; worker result was success and the timer remained active.

---

- [x] **26. P1 — Host and dashboard hardening are not live-money ready — CLOSED**

  **Problem statement.** The API firewall fix is real, but surrounding host/control-plane security still has unnecessary exposure for a machine that can control trading.

  **Evidence — fresh 2026-12-31 check.** SSH listens publicly with `passwordauthentication yes`; fail2ban is inactive; `ubuntu` can run all sudo commands without a password. The dashboard is correctly localhost-only behind Tailscale Serve, but the Streamlit application itself does not appear to enforce application-level operator identity before exposing trading controls. No evidence of compromise was found.

  **Fix direction.** Disable SSH password authentication after confirming key access or restrict SSH to Tailscale/admin sources; enable fail2ban or equivalent network controls; reduce passwordless sudo scope; add dashboard authentication/identity validation and stronger confirmation for order-affecting actions.

  **Acceptance criteria.** Public password SSH login fails while key access works; dashboard trading controls require authenticated operator identity recorded in audit; sudo/service permissions are documented and minimized.

  **Implementation update — partial, operator-approved scope.** SSH password
  and keyboard-interactive authentication are disabled, public-key
  authentication remains enabled, and fail2ban is active with an SSH jail.
  Both the original operator key and the backup key were re-tested
  successfully after the change, while a password-only client probe failed
  with only `publickey` advertised. The sshd pre-change backup is recorded in
  `docs/host_access_hardening.md`; `deploy/ibgateway/harden_host_access.sh`
  now provides reproducible report/apply helper behavior. The Streamlit
  backend remains localhost-only behind Tailscale Serve; direct tailnet access
  to `100.89.255.114:8501` fails to connect. Tailscale-authenticated operator
  identity is now required and checked against a server-side allowlist, the
  production dashboard displayed the authenticated operator caption through
  the Serve path, and a deployed-code temporary-state probe proved
  `operator_identity` is centrally attached to audit rows when a request
  context is bound. Deployment commit `a6c8b20c91ac477cd0142fc0c86f1a33d2944b3d`
  passed 656 VPS tests.

  **Resolution — sudo/service minimization deployed and verified 2027-01-01
  UTC.** The remaining broad passwordless-sudo residual is closed. Recurring
  application service control now uses `/etc/polkit-1/rules.d/51-autonomous-trade-alerts.rules`,
  which permits only `start`/`stop`/`restart` for exact application units:
  `ibgateway.service`, `streamlit-dashboard.service`, the three picker
  services, and the Gateway/worker/picker timers. The rule intentionally does
  not delegate unit-file enable/disable, daemon reload, property changes,
  `xvfb.service`, `ibgateway-api-firewall.service`, `live-worker.service`, or
  unrelated system units. Root-owned systemd units, the polkit rule, and
  `/usr/local/sbin/ibgateway-api-firewall` are now a reviewed host contract:
  normal deployment verifies content/owner/mode and fails closed rather than
  rewriting them. ubuntu-owned Gateway/operator helper scripts are refreshed
  by normal deployment without root.

  The transition removed only the exact cloud-init rule
  `ubuntu ALL=(ALL) NOPASSWD:ALL` after validating the replacement path. The
  sudoers backup is `/var/backups/autonomous-trade-alerts-sudo-reduction/90-cloud-init-users.20270101T212659Z`,
  and the host marker is `/var/lib/autonomous-trade-alerts/paper/sudo-reduction.json`.
  Post-change verification showed `sudo -n true` denied, original-key SSH
  still working, backup-key SSH still working, a password-only client probe
  failing with only `publickey`, exact picker-timer stop/start succeeding,
  and unprivileged `systemctl daemon-reload` still denied. A full deployment
  of `feec71bb20bb15b20877bfeb431259bc2c6d7d27` completed after sudo removal
  with 689 VPS tests. The follow-on operational-helper/documentation
  deployment of `5defccd238f34d93773e2fdbb67f9c950fcaec98` also completed
  after sudo removal with 689 VPS tests and updated the ubuntu-owned operator
  helper copies.

  Normal operations were then verified: unprivileged
  `systemctl restart streamlit-dashboard.service` succeeded through the exact
  restart delegation and the dashboard returned HTTP 200; Gateway health was
  `status=OK`; fail2ban and sshd remained active; all app services/timers
  were active; the worker timer remained active with no pause file. The first
  post-deployment worker activation at `2027-01-01T21:39:59Z` executed and
  reached the expected New Year/non-RTH `no_prices` fail-closed path rather
  than a permission error. Positions remained unchanged (`CRWD=7`, `FTNT=9`,
  zero shares elsewhere), the queue remained empty, and order counters stayed
  at `orders_today=2` with `CRWD=1` and `FTNT=1`.

  Rollback inside the supported post-sudo-reduction boundary was also
  production-verified after the initial closeout: `5defccd` rolled back to
  `feec71b` with 689 VPS tests passing, then rolled forward to `5defccd` with
  689 VPS tests passing. The post-roll-forward worker activation at
  `2027-01-01T22:32:50Z` again reached the expected holiday/non-RTH
  `no_prices` path; dashboard HTTP was 200, all app services/timers were
  active, the pause file was absent, positions remained `CRWD=7` and `FTNT=9`,
  the queue remained empty, and order counters remained unchanged. Commits
  before `feec71b` are now an explicit rollback boundary because their
  recovery/deployment scripts expect the removed sudo model.

  The host-control tradeoff is explicit and documented in
  `docs/host_access_hardening.md` and `deploy/ibgateway/README.md`: future
  changes to root-owned host artifacts, host packages, host migrations, or
  root-owned environment files require an approved external host-admin path
  such as the provider console/recovery process. The email-secret rotation
  helper now fails before prompting for secrets when that path is unavailable.
  Routine application deployment, rollback, Gateway recovery, dashboard
  operation, picker timers, and worker timers no longer require sudo.

---

- [x] **27. P2 — Hard budget is an estimate under market orders, not an absolute fill-cost guarantee — CLOSED**

  **Problem statement.** Fixed-share targets and hard-budget drift checks are ex-ante controls. Market orders cannot guarantee final fill cost under gaps, halts, or abnormal slippage.

  **Evidence.** Drift evaluation conservatively estimates completion cost including modeled fees/slippage, but target quantity remains fixed in shares. Adverse movement after the minute-oracle snapshot or while orders work can make actual cost exceed the estimate. This is a design limitation, not proof of a current wrong fill; item 18 is worse because it bypasses even the ex-ante check.

  **Fix direction.** Document the distinction clearly or strengthen execution with budget headroom, maximum acceptable cost, or limit-price protection. Record estimated versus actual slippage and feed it into future budget decisions.

  **Acceptance criteria.** Operator-facing language matches the real guarantee; if an absolute cap is intended, adverse-fill simulations prove orders cannot exceed approved cost or are rejected/cancelled instead.

  **Resolution — deployed and verified 2027-01-01 UTC.** BUY execution no
  longer uses uncapped market orders in the normal worker or rebalance/
  capital-allocation paths. BUY sizing now reserves modeled commission-like
  fees and the configured slippage budget before selecting quantity. The
  approved per-order modeled cost is converted into a cent-denominated
  regular-hours DAY limit price. If market movement exceeds that modeled cost
  cap, the order is allowed to cancel instead of chasing the fill. A missing,
  invalid, or unsupported BUY limit fails closed as rejected before broker
  submission; SELL risk-reducing orders remain market orders.

  The IBKR adapter constructs real `LimitOrder` objects with `DAY` TIF and
  `outsideRth=False`, while preserving the existing terminal-status wait,
  timeout cancellation, partial-fill cancellation, commission capture, and
  account pinning behavior. The broker gateway applies the same mode and
  live-confirmation restrictions to limit orders as it already did to market
  orders. Rebalance cash clamping now uses modeled all-in cost rather than raw
  notional, so modeled fees/slippage are not silently outside the cash clamp.
  Incomplete allocation orders are visible: adverse cost-cap cancellations and
  partials remain retryable (`cost_cap_unfilled` / `order_incomplete`), while
  broker rejections become review-blocking `order_rejected` rows instead of
  allowing a capital plan to report completion falsely.

  Audit rows now carry `order_type`, `limit_price`, and
  `approved_cost_cap_usd` alongside reference-price provenance. Expected versus
  actual fill prices remain available to the weekly slippage calibration loop.
  The dashboard allocation section explains the exact guarantee: the limit
  strictly caps gross share cost, but fee-inclusive cost remains model-based
  because venue fees/rebates and billed commissions can differ from estimates.
  No literal absolute fee-inclusive guarantee is claimed.

  Regression coverage includes cost-aware fractional/whole-share sizing,
  strict modeled cost at the calculated limit, planner provenance, fail-closed
  missing limits, adverse-price cancellation, favorable fills within limit,
  SELL market behavior, IBKR limit-order construction and terminal handling,
  gateway mode restrictions, audit provenance, rebalance all-in cash clamping,
  capital-plan retry after cost-cap cancellation, and review blocking after
  broker rejection. Local full suite passed `677 passed in 22.36s`; the VPS
  deployment suite passed `677 passed in 19.43s`.

  Production verification at exact deployed commit
  `d5fe86795ab4cbbb684cd738c4ce226853cc3f39` found a clean checkout, active
  dashboard/Gateway/worker timer, dashboard HTTP 200, no worker pause file,
  unchanged positions (`CRWD=7`, `FTNT=9`), unchanged order counters
  (`orders_today=2`), an empty queue, and zero open broker orders through a
  read-only all-clients probe. A non-invasive deployed-code smoke test planned
  a protected BUY (`qty=4`, `limit=100.05`,
  `approved_cost_cap_usd=400.55106925`), proved an adverse in-memory move
  cancelled without a position, and constructed an IBKR `LimitOrder` with
  `tif=DAY` and `outsideRth=False`. The post-deploy worker's `no_prices`
  failure occurred on the New Year's Day holiday with no regular-session
  prices and is the documented expected non-RTH data-unavailability class,
  not evidence of an execution regression. This closes item 27.

---

- [x] **28. P1 — Capital plan can become permanently stuck in `running` — CLOSED**

  **Problem statement.** A capital plan is marked `running` before execution. Python exceptions become `deferred`, but SIGKILL, power loss, or process termination can bypass that handler. No janitor/reset path was found.

  **Evidence.** `execute_scheduled_allocation()` executes only `scheduled`/`partial`; `cancel_capital_plan()` cancels only `pending`/`partial`/`deferred`. A narrow local probe with status `running` printed `execute_result None` and `status_after_cancel_attempt running`. No current production plan is stuck; this is a crash-recovery defect.

  **Fix direction.** Add a lease/heartbeat or startup janitor that quarantines stale running plans into a reviewed deferred state. Record enough metadata to distinguish never-started, partially submitted, and unknown broker outcome; require operator review before retry because orders may already have reached the broker.

  **Implementation update — closed and deployed.**

  Capital-plan execution now stamps a unique execution attempt, start time,
  last progress time, and phase before broker/order work. The phase is saved
  again immediately before the order-capable rebalance/reduce call, and
  terminal Python outcomes record completion, waiting, blocking review, or
  exception review phases. Because the production worker is a single oneshot
  service, a plan already marked `running` when a new worker invocation starts
  means the prior invocation did not reach its terminal handler. The startup
  janitor therefore quarantines it to `deferred` before budget validation,
  broker startup, market-data use, or any order-capable path. Direct
  `run_live_once()` invocation performs the same idempotent check for test and
  maintenance callers.

  Recovery metadata distinguishes:

  - `never_started` — the attempt stopped before the order-execution phase;
  - `submitted_order_evidence` — capital-execution order audit rows exist;
  - `unknown_no_recorded_order_evidence` — the order phase began but no order
    row was recorded, so broker outcome cannot be excluded;
  - `unknown_legacy_running` / `unknown_audit_unreadable` — metadata needed
    for a narrower classification is unavailable.

  The quarantined plan records the attempt ID, timestamps, classification,
  explanatory detail, recorded order-event count, and recorded order IDs. A
  `capital_plan_result` audit row with cause `capital_plan_recovery` is
  written and a risk alert is sent. The plan never retries automatically.
  `capital_plan.json` is also included in fail-closed integrity validation so
  malformed allocation state cannot silently vanish.

  The dashboard now explains a transient `running` state, displays recovery
  classification/order evidence for deferred plans, and exposes explicit
  reviewed retry/cancel controls. Retry requires the operator checkbox, a
  broker open-order verification, and zero currently open broker orders. The
  IBKR adapter prefers the all-clients `reqAllOpenOrders` snapshot rather than
  only current-client `openTrades`, and cancel verification understands those
  rows. An approved retry does not replay stale order rows: it requeues the
  plan as `partial` so the worker calculates a fresh plan from current broker
  positions and prices. Cancellation remains available and now uses honest
  post-review language rather than claiming a deferred interrupted plan was
  cancelled before execution.

  Crash-injection coverage uses `KeyboardInterrupt` before and during the
  order phase, proving the plan remains visibly `running` only until the
  janitor quarantines it. Tests cover never-started, no-recorded-evidence,
  and submitted-order-evidence classifications; prove deferred plans are not
  automatically executed; verify retry refusal without operator affirmation,
  without broker verification, or with open orders; verify successful reviewed
  retry audit/state; and verify the main startup janitor runs even when the
  worker later fails closed for a missing budget. Local full suite:
  `628 passed in 22.06s`.

  Production verification used a controlled non-order probe outside market
  hours after implementation commit `84b4e5ab4c42d4ffbfd8e2abc627438f5018f316`
  was deployed. The probe created a `$1` paper plan already marked `running`
  with phase `execution_in_progress`; because the status was `running`, it was
  not executable even if recovery had failed. The manually started oneshot
  worker quarantined it within about one second at
  `2027-01-01T03:22:10.176248+00:00`, produced classification
  `unknown_no_recorded_order_evidence`, wrote exactly one matching
  `capital_plan_recovery` audit row, and completed the cycle at
  `2027-01-01T03:22:10.669428+00:00` with `ok=True`, no error/skip/actions.
  Positions remained `CRWD=7`, `FTNT=9`; `orders_today` remained `2`; no probe
  order events existed; zero temporary files remained. The probe was then
  cancelled through the normal control path and produced one cancellation
  audit row. This was a controlled crash-recovery probe, not a natural
  production crash.

  Final implementation commit `ca9e44462e3e05a741bfb814b2e63b49b5f02e44`
  (which only clarified post-review cancellation wording) was deployed after
  the probe. The VPS deployment suite passed `628 passed in 17.16s`; the
  checkout was clean at the exact target; dashboard, Gateway, API firewall,
  and worker timer were active; static deployed-code inspection confirmed the
  startup janitor, dashboard retry control, and all-client open-order lookup.
  The first post-final-deploy worker cycle at `2027-01-01T03:27:13.775516+00:00` completed
  with `ok=True`, no error/skip/actions, unchanged positions/order counters,
  and no active capital plan. This closes item 28.

  **Acceptance criteria.** Crash-injection tests leave no invisible permanent running plan; recovery never blindly duplicates potentially submitted orders; dashboard exposes a safe reviewed retry/cancel path.

---

- [x] **29. P3 — Registry budget display is stale and can mislead operators — CLOSED**

  **Problem statement.** The account registry still displays the original large account budget while the controlled live hard budget is $10k. This is not currently a sizing bug, but it is misleading operational metadata.

  **Evidence.** Fresh VPS registry value for `DUR235447` is approximately `561209.7437` USD; live config `trading_budget_usd` is `10000.0`. Main inspected trading paths prefer live `trading_budget_usd`, so wrong current sizing is not claimed. `status.sh` and multi-account summaries can nevertheless suggest the larger budget is active.

  **Fix direction.** Synchronize registry budget deliberately when live budget changes, or relabel it as setup/historical metadata. Operator displays should identify the authoritative live hard budget and currency explicitly.

  **Acceptance criteria.** No operator-facing summary presents stale setup budget as the active hard cap; tests cover registry/live disagreement presentation.

  **Implementation update — closed and deployed.** Registry `budget_usd` is
  now treated as setup metadata rather than silently fallback-active state.
  `load_bot_accounts_status()` exposes the authoritative live hard budget,
  setup budget, source, and match/mismatch flag separately. If live config has
  no numeric `trading_budget_usd`, the active budget is reported as not
  configured instead of presenting the registry value as current. The
  multi-account dashboard now says **Active live hard budget** and shows the
  registry value only with the explicit caption that it is setup metadata and
  not the active hard cap. `status.sh` independently prints the active live
  hard budget and labels the registry value as not active.

  Regression coverage tests live/registry disagreement, matching budgets, and
  missing-live-budget presentation. Local full suite passed 658 tests; VPS
  deployment suite passed 658 tests. Production is deployed at
  `2ff508471b8133d056620d2b80d97cb8a06e5561`. Fresh VPS output showed
  `active budget: $10,000.00 USD live hard budget` and
  `registry setup budget: 561209.7437235705 (setup metadata only; not active)`;
  the deployed dashboard summary helper produced
  `Active live hard budget $10,000.00 USD` plus the setup-metadata caption.
  No registry values were rewritten and no trading semantics changed.

---

- [x] **30. P1 — Fee model assumed Tiered commissions while production fills are billed Fixed — CLOSED**

  **Problem statement.** The shared IBKR fee model defaulted to the Tiered
  commission schedule because Tiered is often cheaper for small accounts.
  Production-paper billed fills show the connected account is actually being
  charged under the Fixed schedule. Underestimating small-order commissions
  weakens the item-27 cost cap and distorts item-7 forward economics.

  **Evidence.** The Dec-31 CRWD fill for seven shares recorded commission
  `1.000021`; the Fixed model predicts exactly USD `1.000021` non-slippage
  cost (USD 1.00 minimum plus CAT), while the Tiered model predicts about
  USD `0.351678`. The FTNT fill for nine shares recorded `1.000027`, again
  exactly matching Fixed (`1.00 + 9 × CAT`) rather than Tiered (about
  `0.352084`). This is a two-fill exact signature, not a rounding artifact.

  **Implementation update — closed and deployed.**

  - `default_ibkr_us_stock_schedule()` now starts from conservative IBKR Pro
    Fixed rather than desired-plan Tiered. Explicit Tiered remains available
    through the published-schedule helper.
  - Weekly fill calibration now compares terminal fill billed cost with both
    published plans. At least two distinct terminal fills must unambiguously
    agree before persisting a Tiered classification; missing, mixed, or
    ambiguous evidence keeps/defaults to Fixed. Partial tranches are excluded
    because order-level commission minimums cannot be inferred reliably from
    one partial execution.
  - Calibration persists `commission_plan`, source, vote counts, and mean
    absolute model error in `state_picker/slippage_calibration.json`.
  - Allocation sell accounting no longer double-counts modeled non-slippage
    fees through the fee breakdown's `total` field. Production IBKR paths use
    actual billed commission when present; this corrects the fallback/model
    path and prevents reserve/pool accounting errors.
  - The weekly report and dashboard cost-protection explanation now expose
    the active commission model rather than hiding it as a generic assumption.

  **Validation and production evidence.**

  - Local full suite: `685 passed in 22.52s`.
  - Deployment commit `77a01372315dfc573922a2e22e5e0b207caa9fad`; VPS suite:
    `685 passed in 18.56s`; checkout clean at the exact commit.
  - A pre-deployment read-only copy of the production audit inferred `fixed`
    from exactly two terminal fills with mean absolute error approximately
    zero. After deployment, production calibration wrote
    `commission_plan=fixed`, `commission_plan_source=inferred_from_billed_fills`,
    `commission_inference_fill_count=2`, `commission_fixed_fill_count=2`,
    `commission_tiered_fill_count=0`, and mean absolute error about zero at
    `2027-01-01T20:18:05Z`.
  - Deployed-code smoke evidence with the production state root showed the
    active default plan as `fixed` before and after calibration and produced
    a valid cost-capped BUY calculation.
  - Dashboard HTTP remained 200; Gateway/dashboard and the worker timer were
    active; the pause file was absent; positions remained `CRWD=7`, `FTNT=9`;
    order counters remained `orders_today=2`; the queue remained empty.
  - The first post-deploy worker invocation exited on `no_prices` during the
    New Year holiday/non-RTH data gap. This is the already-classified expected
    data-unavailability behavior, not evidence of a fee-model execution
    regression; no order was submitted.

  **Acceptance criteria.** Production billed commission evidence reconciles
  with the active model; unknown or conflicting evidence remains conservative;
  cost protection, picker simulations, and forward measurement use the same
  evidence-based commission classification; modeled sell fees are not
  double-counted.

---

## 2027-01-01 independent audit addendum

These entries were found after the original numbered backlog was closed. They
are numbered here so future audits do not lose them.

- [x] **31. P0 — Deployment/recovery regression cluster — CLOSED**

  **Findings.** Routine deployment did not drain the Gateway health timer
  before stopping the worker timer, so the health helper could immediately
  restart the worker during deployment. The deployment script also suppressed
  some service-stop failures. Worker startup did not consistently fail closed
  when pre-existing broker open orders or malformed open-order rows were
  present. Repeated outage cycles moved `started_at_utc` forward, erasing the
  true outage duration. Capital-plan execution could read a scheduled row
  before a concurrent cancel committed and then overwrite that cancel.

  **Resolution.** Commit `ded3696` (`Close independent audit recovery gaps`)
  is deployed. Deployment now fails closed if controlled units cannot be
  stopped, drains Gateway health before app service control, enforces the
  documented post-sudo rollback boundary before mutation, fails worker cycles
  before fresh decisions when open-order state is present or unverifiable,
  preserves outage start while refreshing `last_seen_at_utc`, and serializes
  the capital-plan read/check/mark-running transition. Production evidence:
  cross-boundary rollback was refused before mutation; a repeat deployment
  completed with the new drain sequence; the corrected production outage start
  `2027-01-01T05:04:12.894755+00:00` remained fixed while `last_seen_at_utc`
  advanced through post-fix no-price cycles.

- [x] **32. P0 — Manual order pause was invisible to Gateway health — CLOSED**

  **Finding.** Dashboard manual order actions stopped `live-worker.timer` but
  did not write `live-worker.pause`. Gateway health could therefore observe a
  healthy Gateway and restart the worker timer while manual order maintenance
  was still in progress. The IBC hardening wrapper also suppressed a worker
  timer stop failure.

  **Resolution.** Commit `a81f8a5` (`Coordinate manual order pauses with
  Gateway health`) is deployed. Manual order maintenance now writes a pause
  file before stopping the timer, preserves a pre-existing operator pause,
  removes only a pause file it created, and restarts the timer only when it
  was active beforehand. The hardening wrapper refuses maintenance if the
  timer cannot be stopped. A controlled production smoke test showed
  `active/failed/no-pause -> inactive/failed/pause -> active/failed/no-pause`
  for timer/service/pause state; no order state changed.

- [x] **33. P0 — Unverified order cancellation could be reported as cancelled — CLOSED**

  **Findings.** The IBKR adapter tried to cancel a just-submitted order by
  looking it up in open-order state first; visibility lag could silently skip
  the cancel. If the order still reported `Submitted` after the cancel wait,
  the adapter rewrote the result to `cancelled` anyway. Partial-order cancel
  handling also rewrote the broker-reported unfilled quantity to zero. This
  could hide an actually open order from audit semantics, although the later
  end-of-cycle open-order check was a partial backstop.

  **Resolution.** Commit `82a8596` (`Fail closed on unverified cancels and
  mid-order disables`) is deployed. Timeout cancellation now uses the original
  order object whenever possible, preserves truthful `submitted` status when
  cancellation is not broker-confirmed, waits after partial-cancel requests,
  and preserves broker-reported unfilled quantity. Regression tests cover
  successful cancellation, visibility lag, unconfirmed cancellation, and
  partial-fill unfilled-quantity evidence.

- [x] **34. P0 — Manual/capital order loops did not recheck disable during execution — CLOSED**

  **Finding.** The ordinary worker rechecked the trading-enabled gate before
  new signal orders, but manual rebalance/reduce and capital-plan order loops
  checked it only at action start. A disable issued while an earlier broker
  order was executing would not prevent later orders in the same maintenance
  sequence.

  **Resolution.** Commit `82a8596` is deployed. Rebalance sells, rebalance
  buys, and reduce flatten submissions now re-read the atomic config/risk
  gate immediately before each broker order. A mid-sequence disable raises
  fail-closed, writes `control_gate_blocked_order`, and leaves already
  submitted orders visible in audit. Regression coverage proves a reduce that
  becomes disabled after its first fill does not submit the second order.

- [x] **35. P2 — Manual-order state persistence still uses full-object writes — CLOSED**

  **Finding.** Several manual/capital control paths persisted accumulated
  `state.json` objects through `_write_state()` rather than patch-based
  transactions or a three-way merge. The critical trading-disable bypass was
  already closed in item 34, and the maintenance lock plus worker drain
  prevents concurrent worker/manual order execution. Remaining exposure was
  narrower: overlapping dashboard/control edits during a long manual action
  could lose non-order state edits such as allocation-target approval
  metadata, and manual order counters were not necessarily durable until the
  action finished.

  **Resolution.** Commits `fef6f59` (`Merge manual-order state writes with
  concurrent controls`) and `09eb7c0` (`Serialize first-entry repair state
  writes`) are deployed as part of production commit
  `07aa8af647e9303c2cd92ecaddd2b4c177839a6e`.

  - Manual rebalance/reduce paths now create a `MergedStateWriter` from an
    explicit base snapshot before order execution.
  - Every manual state publication serializes on the account control-plane
    lock, re-reads current disk state, performs a recursive three-way merge,
    and writes only the merged result. Independent operator edits survive;
    same-leaf conflicts have explicit operator/worker precedence and are
    audited as `control_plane_write_conflict` rather than silently dropped.
  - The merged result is folded back into the long-lived in-memory state and
    becomes the next checkpoint, so repeated publications during a long manual
    action do not reintroduce already-resolved stale fields.
  - Worker final-state publication uses the same three-way merge and writes
    worker-side `control_plane_write_conflict` audit evidence when true leaf
    conflicts occur.
  - Counted manual order statuses publish the order counter immediately after
    each broker result rather than waiting for final manual synchronization.
    Regression coverage proves the counter is already present on disk at that
    point, so a later process crash does not erase the fact that an order
    reached the wire.
  - The allocation first-entry repair path now uses the same lock/merge
    protocol instead of a standalone full-object write. The merge helper also
    correctly treats keys deleted by the worker as deletions rather than
    resurrecting stale keys such as `allocation_target_error`.
  - Manual budget mirroring uses a transactional state patch, and direct
    full-object manual-order state writes were removed from the active
    rebalance/reduce paths.

  **Validation and production evidence.**

  - Local targeted concurrency/first-entry/deployment tests passed, including
    concurrent worker/operator mutation, deletion semantics, true-conflict
    audit evidence, repeated manual publication, immediate order-counter
    durability, and serialized first-entry repair.
  - VPS deployment suite at `07aa8af`: `704 passed in 19.77s`.
  - VPS checkout was clean at exact commit
    `07aa8af647e9303c2cd92ecaddd2b4c177839a6e`; the deployment marker advanced
    to that commit.
  - Gateway and worker/dashboard/picker/Gateway-health timers were active;
    the worker pause file was absent; the Streamlit dashboard process was
    active. No positions or orders were changed by deployment.
  - The first post-deployment worker activation reached the IBKR path but
    exited with `no_prices` during the overnight/weekend data-unavailable
    window. This is the already-classified expected non-RTH behavior, not a
    manual-state regression; no order was submitted.
  - No natural production manual rebalance/reduce has occurred since this
    deployment. Production behavioral evidence is therefore the deployed
    regression suite plus service/worker health, not a claim that a real
    concurrent manual order has already occurred.

- [x] **36. P3 — Gateway-health automatic restart is not serialized with manual maintenance — CLOSED**

  **Finding.** `gateway-health.sh` honored the worker pause file when deciding
  whether to restart the worker, but it did not acquire the shared
  maintenance lock before restarting an unhealthy Gateway. In principle it
  could restart Gateway while a manual order action was using a broker
  connection.

  **Design resolution.** Automatic recovery should neither blindly ignore
  order-capable maintenance nor block forever behind it. Commit `b47ac80`
  (`Serialize Gateway recovery with manual maintenance`) implements the
  bounded policy:

  - A port-up API failure is confirmed with a second probe before it is
    treated as restart-worthy, reducing the chance that a transient busy
    probe kills a useful Gateway/manual broker session.
  - Before restarting, health attempts a nonblocking acquisition of the same
    deployment maintenance lock used by dashboard manual order actions,
    deployment, baseline reset, and IBC hardening.
  - If the lock is free, health holds it through restart and reverification,
    so manual order maintenance cannot begin halfway through Gateway
    recovery.
  - If the lock is held, restart is deferred and the health log/operator
    email explicitly report `restart_skipped_maintenance=1`. A live lock
    holder means an actual process is still in maintenance because POSIX
    locks release on process death.
  - If maintenance remains locked beyond the bounded 30-minute grace, health
    treats it as potentially wedged and proceeds as an explicit breakglass,
    reported as `restart_forced_after_maintenance_grace=1`. This preserves
    eventual unattended recovery without immediately disrupting a normal
    broker-order sequence.

  **Validation and production evidence.**

  - Local full suite: `707 passed in 22.25s`.
  - POSIX shell/flock semantics were verified on the VPS: a lock acquired
    through the same `exec 9<>file; flock -n 9` pattern blocks a Python
    `fcntl` lock attempt while the shell is alive and releases afterward.
  - A non-production harness copied the candidate script on the VPS, replaced
    service/API/sleep commands with fakes, and held the real maintenance
    lock. First run produced `restart_skipped_maintenance=1` and did not
    request `restart ibgateway.service`; with zero grace it produced
    `restart_forced_after_maintenance_grace=1` and did request the fake
    restart. This exercised the new branch without touching production
    Gateway, worker, or orders.
  - Deployment commit `b47ac800951f08e2319b800b2af4250b3d59bf42`; VPS suite:
    `707 passed in 19.82s`; checkout clean at the exact commit.
  - A real post-deployment healthy-path manual run exited 0 and logged
    `status=OK port4002=1 api_ok=1 ... restart_skipped_maintenance=0
    restart_forced_after_maintenance_grace=0` at `2027-01-01 19:16:19 EST`.
    Gateway, worker timer, dashboard, Xvfb, and health timer were active;
    no worker pause file existed.
  - No natural overlap of an unhealthy Gateway and manual order maintenance
    has occurred in production. The close evidence is therefore the isolated
    branch harness plus healthy production operation, not a claim that the
    breakglass has been naturally exercised.

- [x] **37. P2 — Deployment validation treated recoverable Gateway startup as immediate failure — CLOSED**

  **Finding.** During the item-35 deployment, Gateway health was already
  restarting Gateway after the hourly IBKR interruption. The pre-fix
  deployment validator checked port 4002 only once. Because the restarted
  Gateway had not finished opening its API port, validation failed even
  though this was a recoverable startup window. The failure path then kept
  the worker timer paused until operator intervention.

  **Resolution.** Commit `f20a961` (`Wait for Gateway startup during
  deployment validation`) is deployed as part of production commit
  `07aa8af647e9303c2cd92ecaddd2b4c177839a6e`. Validation now waits up to
  three minutes for port 4002, with regression coverage preventing a return
  to a single immediate probe. Existing deployment serialization still
  drains the Gateway-health service before application mutation and stops the
  health timer during deployment, so this wait only tolerates an already
  in-progress restart; it does not allow health recovery to race the
  deployment. The paper-credential helper was also hardened in `07aa8af` to
  reject control-character credentials and write `config.ini` atomically
  with restrictive permissions after the incident revealed that operational
  weakness.

  **Production evidence.** Gateway health automatically restarted Gateway at
  `2027-01-02T00:00:08Z`; the health log immediately returned to
  `status=OK port4002=1 api_ok=1`, the launcher recorded
  `Passed pwd authentication` and `authenticated=true`, and the worker timer
  was re-enabled. That later password-path success means the earlier
  token-path `Unrecognized Username or Password` dialog was not proof that
  the stored paper password was wrong. The follow-on
  deployment to `07aa8af` completed successfully with `704 passed in
  19.77s`, a clean exact-commit checkout, active timers/Gateway/dashboard,
  and no worker pause file. The wait loop was not naturally re-exercised in
  that follow-on deployment because Gateway had already recovered before
  validation; its presence is covered by deployment-template regression
  tests rather than overstated as a production restart drill.


- [x] **38. P3 — Expected non-RTH data gaps left the worker service in a persistent failed state — CLOSED**

  **Finding.** Outside regular trading hours, IBKR often returns no hourly
  market data. The worker correctly failed closed, recorded/extended the
  expected non-RTH outage marker, and submitted no orders, but it also exited
  nonzero every five minutes. As a result `live-worker.service` remained in
  systemd `failed` state throughout nights, weekends, and holidays. That made
  a benign expected condition look like an operational failure and reduced the
  usefulness of service state as a signal for real failures.

  **Resolution.** Commit `c63ce89` (`Treat expected non-trading-hour data
  gaps as successful skips`) distinguishes the application outcome from the
  service execution result:

  - Outside NYSE regular hours, a no-price cycle still writes the outage
    marker and performs no trading, but `last_cycle.json` now records
    `ok=true`, `error=null`, and
    `skipped=expected_non_rth_data_unavailable`; the worker exits 0.
  - During regular trading hours after the early-session warmup, missing
    prices still write `ok=false`, `error=no_prices` and exit nonzero.
  - Outage preservation and recovery semantics are unchanged: the original
    outage start is not moved forward, recovery still verifies broker state
    before normal trading resumes, and no order behavior changed.

  **Validation and production evidence.**

  - Local full suite before deployment: `732 passed in 27.09s`.
  - Regression coverage proves the two exit/outcome branches: expected
    non-RTH data loss is a successful explicit skip, while regular-hours data
    loss remains a failing worker cycle. An older deployment test was made
    deterministic so it explicitly exercises the regular-hours branch.
  - Deployment commit `c63ce89803fda7f56e74e646d706d34a4337b57d`; VPS suite:
    `732 passed in 22.00s`; checkout clean at the exact commit.
  - The first post-deployment worker activation at `2027-01-02T02:07:12Z`
    wrote `ok=true`, `error=null`,
    `skipped=expected_non_rth_data_unavailable`, and
    `price_source=ibkr_unavailable`; systemd reported
    `result=success` and `live-worker.service` returned to normal `inactive`
    oneshot state while `live-worker.timer` remained active.
  - The outage marker remained present with its original start
    `2027-01-01T05:04:12.894755+00:00`, proving the fix did not erase or
    restart outage evidence; only `last_seen_at_utc` advanced.
  - Post-deployment state remained unchanged: `CRWD=7`, `FTNT=9`, zero
    shares in the other controlled symbols, queue empty, `orders_today=2`,
    no pause file, and dashboard HTTP 200.


- [x] **39. P1 — Forward-baseline measurement evidence was non-causal and incomplete — CLOSED**

  **Findings.** A read-only audit of the active controlled baseline found four
  measurement defects before they could accumulate more forward evidence:

  1. End-of-cycle valuation rows were timestamped with the worker-cycle start
     timestamp. Production evidence showed the first post-fill row at
     `2026-12-31T20:17:20.987751+00:00` already containing `fill_count=2`,
     even though the CRWD and FTNT fill audit timestamps were
     `20:17:26.243989` and `20:17:27.450218`. The append-only row therefore
     appeared to know about fills several seconds before they occurred.
  2. Baseline position marks were the hourly strategy decision prices, not
     the freshest validated measurement marks. The same row's
     `position_value_usd=3801.46` exactly equals decision-reference notional
     (`7 × 268.99 + 9 × 213.17`), so the first-session valuation did not
     reflect post-decision market movement. This made the raw first-session
     comparison a stale-mark approximation rather than exact investor market
     value.
  3. Open-position entry costs were invisible until positions closed. The
     round-trip summary correctly reported zero closed cycles, but it also
     reported zero actual commissions even though the two open entries had
     already billed about USD `2.000048` and had measurable decision-to-order
     and order-to-fill timing costs.
  4. Worker fill rows recorded `source=Unknown` even though the account
     registry correctly classifies `DUR235447` as `automatic`. The worker was
     looking for `bot_accounts.json` under the code checkout/current working
     directory rather than the configured state root.

  **Resolution.** Commits `97bb73a8544c5764d17de607057fefeab992279b`
  (`Correct forward baseline measurement evidence`) and
  `55f14afad254c42a228c4c5596cc5d67b528c7ab` (`Repair baseline provenance and
  methodology disclosure`) implement the measurement-only corrections:

  - New baseline valuation snapshots use an end-of-cycle measurement timestamp
    rather than the cycle-start logical timestamp. Existing append-only rows
    were not rewritten.
  - Baseline measurement now prefers the already validated confirmed-minute
    oracle marks when available, falling back to the prior hourly/saved marks.
    This is deliberately separate from the legacy `invested_usd` account and
    budget view, so ordinary signal, allocation, sizing, and order behavior do
    not change. Regression coverage asserts both sides of that boundary.
  - Open round-trip positions now expose weighted decision/order/fill
    references, decision-to-order market cost, order-to-fill execution cost,
    decision-to-fill cost, actual commissions, estimated/modelled fees, and
    provenance completeness. Summary rows also expose all-fill actual and
    estimated costs separately from closed-cycle costs.
  - The consolidated item-7 report embeds those open-position rows and carries
    an explicit valuation-methodology note: historical pre-`97bb73a` rows may
    be cycle-start/hourly-mark measurements, current rows use end-of-cycle
    timestamps and prefer minute-oracle marks, and Paper minute data can still
    be delayed rather than exact real-time closing prices.
  - Worker decision/fill source lookup now uses the same state-root account
    registry as the rest of the account-scoped system. Future ordinary fills
    should say `Automatic` for this account rather than `Unknown`; historical
    append-only rows were not rewritten.

  **Validation and production evidence.**

  - Local full suite after the first measurement commit: `769 passed`.
  - Production deployment of `97bb73a8544c5764d17de607057fefeab992279b`:
    VPS suite `769 passed in 22.02s`, clean exact-commit checkout, deployment
    completed successfully.
  - Local full suite after provenance/methodology completion: `771 passed`.
  - Production deployment of `55f14afad254c42a228c4c5596cc5d67b528c7ab`:
    VPS suite `771 passed in 21.47s`, clean exact-commit checkout, dashboard,
    Gateway, worker timer, and Gateway-health timer active, no worker pause
    file, and the latest non-RTH worker activation remained the expected
    successful `expected_non_rth_data_unavailable` skip.
  - Deployed state-root resolution smoke evidence read
    `/var/lib/autonomous-trade-alerts/paper/bot_accounts.json`, found
    `stock_source=automatic`, and derived future worker fill source
    `Automatic` for `DUR235447`.
  - Regression coverage proves causal snapshot timestamps, minute-mark
    preference for baseline measurement, no corresponding change to the legacy
    trading/budget `invested_usd` input, open-entry cost decomposition, and
    correct Automatic/Manual registry-source resolution.
  - A final deployed production report
    (`baseline_reports/item7/20270102T052223Z.json`) generated successfully,
    contained the explicit valuation-methodology note, and showed zero closed
    cycles while exposing:
    `all_actual_commissions=2.000048`,
    `open_position_buy_decision_to_order_market_cost=2.61`,
    `open_position_buy_order_to_fill_execution_cost=0.57`, and
    `open_position_buy_decision_to_fill_market_cost=3.18`.
  - Per-symbol deployed report evidence: CRWD entry cost was USD `1.26` of
    adverse decision-to-order movement partly offset by USD `0.42` favorable
    order-to-fill movement; FTNT had USD `1.35` adverse decision-to-order and
    USD `0.99` adverse order-to-fill movement. Both entries had complete cost
    provenance.
  - Production positions, queue, and Stage 1 status were unchanged after the
    reporting verification: `CRWD=7`, `FTNT=9`, other controlled symbols zero,
    queue empty, Stage 1 still `in_progress (1/10)` with no hard fail.

  **Interpretation boundary.** The first pre-fix session rows remain raw
  append-only evidence and must be interpreted using the methodology note.
  They are not rewritten. The final endpoint return is driven by the latest
  valuation rather than those intermediate rows, but any raw first-session
  comparison remains a stale-mark approximation. Confirmed-minute marks are
  fresher and validated, yet Paper data delay means they are still not a claim
  of exact real-time closing-price measurement. Item 40 addresses the
  benchmark endpoint interpretation layer with independent session-close
  revaluation when complete.

---

- [x] **40. P1 — Benchmark endpoint valuation relied on delayed worker marks — CLOSED**

  **Finding.** Item 39 made worker valuation rows causal and switched baseline
  measurement to the confirmed minute oracle when available, but Paper market
  data is still delayed. Because benchmark snapshot selection intentionally
  uses rows inside the regular session, the final endpoint could still be a
  delayed intraday mark rather than the session close. That is not sufficient
  for the item-7 requirement to measure investor outcome, including cash time,
  against ZSP.

  **Production evidence before the fix.** The first controlled-session worker
  endpoint value was USD `9994.819952`. Reconstructing the two audit fills
  through the 2026-12-31 regular close and valuing those exact positions at
  independent Yahoo raw closes instead produced USD `10003.379986790038`:

  - cash basis after both actual fill commissions: USD `6193.359952`;
  - CRWD: 7 shares × `269.57000732421875` = USD `1886.9900512695312`;
  - FTNT: 9 shares × `213.6699981689453` = USD `1923.0299835205078`;
  - worker endpoint minus independent endpoint: USD `-8.560034790038117`.

  Thus the worker endpoint understated the first-session value by about USD
  `8.56`. The bot USD return changed from roughly `-0.0518%` on the stale worker
  mark to roughly `+0.0338%` on the independent close. After estimated CAD
  conversion cost, the first-session result was about `-0.0262%`; versus ZSP's
  `-0.6589%` first-session total return, the raw excess was about `+0.6327`
  percentage points. This remains only a raw first-session comparison, not a
  forward-test pass.

  **Resolution.** Commit `9fd44c01e022f05e38208545ddb8018bbeb77dde`
  (`Revalue baseline endpoints at independent session closes`) adds an
  interpretation-layer endpoint revaluation:

  - normalized Yahoo rows now retain raw `open`/`close` as well as adjusted
    benchmark fields;
  - the report reconstructs post-baseline positions and fill-only cash flow
    directly from the append-only audit through the selected regular-session
    close;
  - when the session is complete, every open position has an exact same-date
    independent Yahoo raw close, and no commission is missing, the benchmark
    comparison uses that independent endpoint value;
  - the worker snapshot remains visible separately as
    `latest_worker_snapshot_value_usd` and as path/fallback evidence;
  - if independent inputs are incomplete, the report transparently falls back
    to the worker snapshot and marks the comparison preliminary;
  - missing commission data also makes the independent endpoint incomplete
    rather than silently treating unknown costs as zero;
  - the report explicitly discloses that dividends, interest, corporate-action
    cash/quantity changes, and other non-fill events are not reconstructed
    from the order audit.

  **Validation and production evidence.**

  - Local full suite: `774 passed in 32.30s`.
  - Production deployment of `9fd44c01e022f05e38208545ddb8018bbeb77dde`:
    VPS suite `774 passed in 21.43s`, clean exact-commit checkout, dashboard,
    Gateway, worker timer, and Gateway-health timer active.
  - Regression coverage verifies exact independent endpoint arithmetic,
    before-close fallback, missing-close fallback, missing-commission
    fallback, worker-versus-independent disclosure, and the consolidated
    methodology note.
  - Deployed production report `baseline_reports/item7/20270102T053601Z.json`
    used `independent_yfinance_raw_session_close_revaluation`, had no missing
    closes, `commission_data_complete=true`, `fill_count=2`, and
    `actual_commissions_usd=2.000048`.
  - The same deployed report produced `latest_value_usd=10003.379986790038`,
    `latest_worker_snapshot_value_usd=9994.819952`,
    `bot_usd_return=0.00033799867900374814`,
    `bot_cad_return_after_estimated_conversion=-0.00026211408978360495`,
    `excess_vs_zsp_cad=0.006327052989860804`, and
    `comparison_preliminary=false` for the completed first session.
  - Production trading state was unchanged by this reporting-only deployment:
    `CRWD=7`, `FTNT=9`, other controlled symbols zero, queue empty,
    `orders_today=2`, Stage 1 still `in_progress (1/10)` with no hard fail.

  **Boundary.** This closes delayed-mark endpoint error when independent data
  are complete. It does not claim dividend/interest/corporate-action
  reconstruction, tax modelling, or exact closing-auction execution timing;
  those remain explicit measurement limitations rather than hidden
  assumptions.

---

- [ ] **41. P1 — Hourly decision bars lacked deployment-aware freshness enforcement**

  **Finding.** Item 9 separated hourly strategy-decision prices from
  confirmed-minute allocation prices and added strong provenance to hourly
  bars. It did not, however, add an equivalent explicit freshness policy to
  the ordinary trailing-strategy hourly oracle. Before this item, a
  confirmed current-session hourly bar could continue to drive ordinary
  decisions even after the feed had fallen well behind the deployment's
  expected Paper or real-money data contract. Minute-bar allocation freshness
  blocked many buy-side paths, but it was not a complete stale-decision-data
  control and did not protect trailing sell decisions.

  **Evidence and design constraint.** Production Paper evidence from the
  item-9 validation showed normal delayed behavior: at 17:12 UTC the worker
  still used the prior confirmed hourly bar, and at 17:17 UTC it adopted the
  next bar after the delayed feed advanced. A minute-style five- or
  thirty-minute wall-clock age threshold would therefore be wrong for hourly
  data because a confirmed hourly bar naturally ages through the following
  hour. The correct question is which hourly close should be visible after
  the deployment's expected feed lag and confirmation grace.

  **Resolution implementation.** Commit
  `430ec7176c704817255c6cac72e00eb8f1ce49c5` (`Fail closed on stale hourly
  decision data`) adds an explicit hourly decision freshness policy:

  - Paper uses `paper_delayed_accepted`: a 30-minute expected-feed-lag
    reference (approximately 15 minutes of delayed data plus 15 minutes of
    confirmation/processing grace) and a 90-minute age backstop.
  - Live and live-dry-run modes use `strict_realtime`: a five-minute
    expected-feed-lag reference and a 75-minute age backstop.
  - The validator compares the selected bar end with the production hourly
    boundary that should be visible at that shifted reference time. Newer
    bars are accepted; older bars are stale. It also requires valid capture
    and bar-end metadata, explicit completion, and later-bar confirmation.
  - If any symbol in the hourly decision snapshot is stale or unproven, the
    whole hourly decision snapshot is rejected atomically. Completed history
    remains available as diagnostic input, but ordinary trailing decisions do
    not use a mixed fresh/stale snapshot.
  - Enforcement is enabled only for the real IBKR worker path. Memory/test
    brokers and explicit local fallback behavior remain controlled test
    inputs rather than hidden production fallbacks.
  - `last_cycle.json`, signal provenance, and per-symbol metadata now expose
    the policy, shifted reference time, expected bar end, freshness status,
    rejection reasons, observed age, and stale symbols.
  - Strategy thresholds, trailing-state updates, order sizing, and normal
    fresh-data behavior are unchanged. The change only refuses ordinary
    decisions when their hourly input is outside the deployment data contract.

  **Validation and deployment evidence.**

  - Local full suite: `793 passed in 24.32s`.
  - Production deployment of `430ec7176c704817255c6cac72e00eb8f1ce49c5`:
    VPS suite `793 passed in 21.93s`, clean exact-commit checkout, Gateway,
    dashboard, worker timer, and Gateway-health timer active.
  - Regression coverage includes Paper's normal delayed hourly sawtooth,
    strict real-time end-of-hour behavior, stale bars one boundary behind the
    expected feed, first-bar early-Paper behavior, invalid/incomplete
    metadata, atomic multi-symbol rejection, direct IBKR opening-half-hour
    metadata integration, and worker wiring for both Paper and Live modes.
  - Deployment-state smoke evidence immediately after deployment showed
    positions unchanged (`CRWD=7`, `FTNT=9`, other controlled symbols zero),
    queue empty, `orders_today=2`, and no worker pause file.
  - The first post-deployment worker activation at
    `2027-01-02T15:53:39.385610+00:00` completed successfully with
    `skipped=expected_non_rth_data_unavailable`, `error=null`, systemd result
    `success`, and no false stale-feed incident on the weekend. Freshness
    metadata was absent because no current-session hourly decision prices
    exist outside the session, as expected.

  **Completeness amendment — 2027-01-02.** A pre-open audit found one bypass
  in the original atomicity wiring: the validator was called only with
  symbols that returned a price. If the broker returned a fresh partial
  snapshot for AAA while requested symbol BBB had no current-session confirmed
  bar at all, BBB was absent from the validator input and the partial snapshot
  could still drive ordinary decisions for AAA. That contradicted the stated
  atomic fresh/unproven policy. Commit
  `c7470945a1e33b33fc2b7afec3be3ed4a3f8a3d4` now validates the requested
  decision-symbol universe, so a missing symbol is explicitly unproven and
  rejects the whole hourly snapshot before ordinary trailing use. Completed
  history remains diagnostic input, and early-session warmup/allocation-only
  behavior is unchanged. Regression coverage proves the partial snapshot is
  rejected with `missing_or_invalid_bar_end` on the absent symbol while the
  present symbol remains marked fresh. Local full suite: `820 passed`; VPS
  deployment suite: `820 passed`. Post-deploy production evidence at the same
  commit showed a clean exact checkout, dashboard HTTP 200, Gateway/dashboard/
  worker/Gateway-health units active, both tmux evidence sessions present,
  date-guarded cron entries present, positions unchanged (`CRWD=7`, `FTNT=9`,
  other controlled symbols zero), queue empty, `orders_today=2`, no worker
  pause file, and the weekend worker path still `ok=true` /
  `skipped=expected_non_rth_data_unavailable` with no freshness metadata, as
  expected outside the session.

  **Production acceptance evidence still required.** The first post-deploy
  regular-session cycles must be inspected before this item is marked Done.
  In particular, verify that normal delayed Paper bars are accepted at the
  expected hourly transitions without false stale incidents, that
  `hourly_price_freshness` appears in `last_cycle.json`, and that any actual
  stale input produces the fail-closed `ibkr_stale_hourly` path rather than
  an order. The extended read-only collector described in item 18 now
  preserves that freshness evidence in timestamped artifacts, and the
  `regular-open-verify-20270104` tmux collector is scheduled to capture the
  2027-01-04 open and first hourly transition without relying on manual
  availability; a date-guarded user-crontab fallback can restart the same
  collector if tmux does not survive until the window.

  **Boundary.** This is an hourly-decision input gate, not a claim that the
  system can detect an intra-hour feed stall before the next hourly bar is
  decision-relevant. Confirmed-minute allocation freshness remains a separate
  allocation/execution-domain guard. The related exchange early-close session
  contract was subsequently closed as item 42.

---

- [x] **42. P1 — Early-close sessions are treated as full regular sessions — CLOSED**

  **Finding.** `app/live/session.py` modelled full-day NYSE holidays but
  treated every non-holiday weekday regular session as ending at 16:00 ET.
  It did not model scheduled 13:00 ET early closes. On those days the final
  confirmed hourly bar could remain a current-session bar after the actual
  close, letting the worker evaluate decisions and potentially submit RTH-only
  orders whose broker behavior would be rejection, queuing, or acceptance for
  a later session rather than deliberate bot control. No production
  early-close order incident has been observed; this was a forward safety gap
  identified by code/data-model review during item 41.

  **Resolution.** Commit `87781c46365f841b332b70325db5031780eddcf1`
  (`Enforce shortened regular session closes`) implements a reviewed
  shortened-session contract:

  - `app/live/session.py` now carries explicit NYSE/ICE-announced early-close
    dates for 2023-2029, including 2026-11-27, 2026-12-24, 2027-11-26,
    2028-07-03, 2028-11-24, 2029-07-03, 2029-11-23, and 2029-12-24.
  - Beyond the published calendar, recurring holiday-adjacent candidates
    (the day after Thanksgiving plus weekday July 3 / December 24 candidates)
    conservatively close at 13:00 rather than assuming a full session. This
    can forgo some future post-13:00 trading if NYSE later chooses a full
    session, but it does not fail open after a shortened session.
  - `is_us_equity_rth` now ends at 13:00 ET on those sessions while keeping
    normal full sessions at 16:00 ET. Because queue expiry, outage
    classification, manual-order gates, capital-plan execution, warmup, and
    worker decision logic already consume this shared helper, they now use
    the same close boundary.
  - Hourly decision freshness now expects the final production-aligned bar
    at 13:00 ET on an early close rather than inventing 14:00/15:00 bars.
    After the close it clamps to that real final bar instead of treating a
    full-session clock as authoritative.
  - Baseline session counts, stage end timestamps, benchmark snapshot
    selection, and round-trip trading-duration measurement use exact
    shortened-session close times.
  - Order-capable paths received a second boundary control: when the broker
    wrapper chain contains the real IBKR adapter, the worker executor,
    rebalance/reduce loops, and maintenance flatten path re-check the
    wall-clock session immediately before submission. In-memory logical-clock
    test brokers do not become host-time dependent.
  - The real IBKR adapter also has a final internal guard that refuses a
    non-dry-run RTH-only order outside the scheduled session. This is a
    defense-in-depth backstop if a future caller bypasses the higher-level
    checks.
  - The same review corrected the full-holiday calendar's New Year edge:
    when January 1 falls on Saturday, NYSE does not close the preceding final
    trading day of the prior year.

  **Validation and deployment evidence.**

  - Local full suite after the complete change: `810 passed` (one warning).
  - Production deployment of `87781c46365f841b332b70325db5031780eddcf1`:
    VPS suite `809 passed` before the final test-only Paper early-close case
    was added, clean exact-commit checkout, dashboard, Gateway, worker timer,
    and Gateway-health timer active.
  - Regression coverage includes full sessions, weekends, full holidays,
    exact announced early closes, normal sessions adjacent to early closes,
    trading-duration measurement, baseline close/session selection, benchmark
    snapshot selection, strict real-time freshness, delayed Paper freshness,
    crossing the close during worker execution, real-broker wrapper-chain
    detection, control-path rechecks, and the final IBKR no-submit guard.
  - Deployed smoke evidence returned `early_close_2026_11_27=True`,
    12:59 ET open, 13:00 ET closed, the following full session still open at
    15:00 ET, and the current weekend closed.
  - A read-only IBKR contract-hours probe before implementation showed the
    next regular January 2027 sessions using 09:30-16:00 ET, matching the
    unchanged full-session path.
  - The first post-deployment worker activation at
    `2027-01-02T16:14:39.230688+00:00` completed successfully with
    `skipped=expected_non_rth_data_unavailable` and `error=null` on the
    weekend. Positions remained `CRWD=7`, `FTNT=9`, other controlled symbols
    zero, queue empty, `orders_today=2`, and no worker pause file existed.
  - A subsequent worker service activation was normal timer behavior, not a
    deployment failure.

  **Boundary.** NYSE does not publish a permanent rule for every future
  holiday-adjacent early close, so the explicit reviewed calendar must be
  updated when NYSE/ICE extends the official calendar. The post-2029
  recurring-candidate fallback is intentionally conservative. Unscheduled
  emergency closures or ad hoc schedule changes not represented in the
  reviewed calendar still depend on broker/feed absence, outage handling, and
  the item-41 freshness controls; integrating broker-provided trading-hours
  data would be a future enhancement, not a claim made here. The next
  scheduled early close is months away, so closure is based on deterministic
  timestamp regression plus deployed non-RTH smoke evidence rather than a
  natural early-close production order cycle.

---

- [x] **43. P2 — Gateway/IBC bootstrap used floating unpinned artifacts — CLOSED**

  **Finding.** `deploy/ibgateway/install_gateway_ibc.sh` previously downloaded
  IBKR's unversioned current stable Linux installer and then queried GitHub's
  floating `latest` IBC release. Neither artifact was hash-verified before
  execution or extraction. IBKR replaces the unversioned stable installer when
  a new build is published, so a future bare-metal rebuild could silently use
  a different Gateway/IBC pair from the production-reviewed baseline and would
  have no immutable artifact contract. This did not affect the already-running
  production Gateway; it was a host-bootstrap reproducibility and supply-chain
  gap.

  **Production baseline evidence.** The production host currently runs IB
  Gateway build `10.50.1e` (`Build 10.50.1e, Aug 25, 2026` in the launcher and
  install4j metadata) and IBC `3.24.2`. The original production-cached IB
  Gateway installer, downloaded from IBKR on 2026-09-23, has SHA-256
  `6c55775003698accc78b52df49092128143f1360fdef4f52cce977a1d377d28f`. The
  production-cached IBC zip has SHA-256
  `cc097ca1dfa75413a5fbe02e4743050af15f3308eb6a97c769b3cff9850c80c5`, exactly
  matching the upstream `IBCLinux-3.24.2.zip` release asset digest. The
  extracted production `IBC.jar` hash is
  `ba4a359e7c55ad000074fb71a10323eb0886764fef45b1fe4d164a47b2a78365`.

  IBKR does not publish a stable versioned archival URL for older Linux
  Gateway installers. Independent public mirrors of the `10.50.1e` x64
  installer publish the same SHA-256 as the production-cached official
  installer, so the bootstrap can use a mirror as transport while treating the
  reviewed hash—not the mirror hostname—as the artifact authority.

  **Resolution.** `install_gateway_ibc.sh` now:

  - pins IB Gateway `10.50.1e` and IBC `3.24.2` in reviewed constants;
  - reuses an existing cached artifact only when its hash exactly matches;
  - downloads to a temporary file, verifies SHA-256 before rename, and never
    executes or extracts an unverified artifact;
  - verifies the installed Gateway build string and IBC version/jar hash;
  - uses IBC's exact `3.24.2` release asset rather than the floating
    latest-release API;
  - seeds a missing home `gatewaystart.sh` from the verified template with the
    exact production Paper variables, without overwriting an existing
    launcher; existing launchers must match the pinned Gateway major version
    and Paper mode;
  - requires the ubuntu service user plus an ubuntu-writable `/opt/ibc` and
    prints the host-administrator preparation command when that boundary is
    not already present;
  - keeps the existing safe `AcceptIncomingConnectionAction=reject` config
    seeding behavior;
  - fails closed on hash, version, or suspicious `/opt/ibc` symlink mismatches.

  `deploy/ibgateway/README.md` now documents the exact artifact contract and
  the required reviewed-upgrade process: change version constants and hashes
  together in a commit, then validate Gateway login, API hardening, worker
  connection policy, and regular-session order behavior.

  **Validation.** Static shell syntax validation passed. Deployment-template
  regression coverage asserts the exact versions/hashes, ubuntu/service-user
  boundary, home-launcher seeding checks, LF-only shell content, and absence of
  the floating IBKR/latest-IBC download paths. The focused deployment-template
  suite passed `20 passed`, and the full local suite passed `819 passed` after
  the complete change. The exact pinned IBC zip was independently downloaded
  and checked: zip hash `cc097ca1...`, version `3.24.2`, extracted `IBC.jar`
  hash `ba4a359e...`, and the template transformation produces the same
  launcher variable values present in production. The installer was
  intentionally not rerun on the healthy production host because reinstalling
  Gateway/IBC is a host-level operation and no runtime reinstall was needed.

  **Deployment evidence.** Commit
  `43f41875e9d9ca538aa27007aac55d91a5e208e1` deployed to the production
  checkout with a clean exact-commit working tree. The VPS suite passed `819
  passed`; `bash -n` accepted the deployed bootstrap script; dashboard,
  Gateway, worker timer, and Gateway-health timer were active; dashboard HTTP
  was `200`; both Monday evidence tmux sessions remained present. Post-deploy
  controlled-state evidence remained unchanged: `CRWD=7`, `FTNT=9`, other
  controlled symbols zero, queue empty, `orders_day=2026-12-31`,
  `orders_today=2`, no worker pause file, and the latest weekend worker cycle
  remained `ok=true` / `skipped=expected_non_rth_data_unavailable`.

  **Boundary.** This is not a full bare-metal machine image or proof that a
  new host can be rebuilt without operator involvement. OS installation, host
  root access, IBKR credentials/2FA, SSH/Tailscale provisioning, email
  secrets, systemd installation, and first Gateway login remain documented
  external recovery steps. It closes the floating-artifact portion of host
  bootstrap only.

---

- [x] **44. P2 — No recurring operational-state recovery backup — CLOSED**

  **Finding.** Item 22 made individual safety-critical files atomic and kept
  one-generation `.bak` recovery evidence, while incident-specific manual
  backups existed under `/home/ubuntu/autonomous-trade-backups`. There was
  still no recurring, verified, retention-managed snapshot of the whole
  mutable Paper operational-state tree. A bad state mutation, accidental
  deletion, or multi-file consistency problem would therefore require ad hoc
  reconstruction from scattered files even though the tree is small enough to
  archive cheaply.

  **Resolution implementation.** Commit
  `0ebd2d6e3005398301cfeb3742308e6bed264c13` adds
  `app/live/state_backup.py` plus `scripts/backup_paper_state.py`. The tool:

  - scans `/var/lib/autonomous-trade-alerts/paper` deterministically without
    connecting to the broker, submitting orders, pausing the worker, or
    altering active live state;
  - excludes `backups/`, `.maintenance.lock`, `live-worker.pause`, and
    temporary `*.tmp` files;
  - refuses input above a one-GiB safety limit;
  - writes a gzip tar stream to a unique temporary file, fsyncs it, atomically
    renames it, verifies the archive by rereading entries and regular-file
    payloads, and records SHA-256/size/entry-count evidence in a manifest;
  - honestly labels the result as point-in-time-per-file rather than a
    transactional cross-file database snapshot;
  - uses a lock to prevent overlapping manual/cron backup writers;
  - restricts the dedicated output directory to `0700` and archive/manifests
    to `0600` on POSIX;
  - prunes only oldest archives matching this tool's own
    `paper-state-*.tar.gz` contract in the dedicated output directory, with a
    default retention count of 30;
  - keeps production snapshots outside the active state tree at
    `/home/ubuntu/autonomous-trade-backups/state-snapshots/`.

  `deploy/ibgateway/install_state_backup_cron.sh` installs or refreshes a
  marker-deduplicated ubuntu-crontab entry for 06:24 UTC daily. It does not
  use sudo or read `paper.env`. `deploy/ibgateway/README.md` now documents the
  archive scope, consistency boundary, restore caveat, retention behavior, and
  same-host/off-host limitation.

  **Validation and production smoke evidence.**

  - Focused suite: `26 passed` for backup and deployment-template tests.
  - Local full suite after the complete change: `826 passed`.
  - VPS deployment suite at commit
    `0ebd2d6e3005398301cfeb3742308e6bed264c13`: `826 passed`.
  - Production dry run scanned 19 directories, 267 regular files, zero
    symlinks, and `27,031,152` input bytes with the expected exclusions.
  - The first production archive was
    `paper-state-20270102T174139Z.tar.gz`: `15,777,186` bytes, 286 verified
    entries, SHA-256
    `268878360320c5380a7737527d69c4ffd2847e48f36cacf99dfe53ff224d75ce`, zero
    vanished files, and no retention removals.
  - Independent archive inspection confirmed the account registry, live
    `config.json`, `state.json`, `risk.json`, and `audit/events.jsonl` were
    present; root `backups/`, `.maintenance.lock`, and `live-worker.pause`
    were absent; sample archived config bytes were readable.
  - Production permissions were verified: backup directory `0700`, archive
    `0600`, and latest manifest `0600`, all ubuntu-owned.
  - The ubuntu crontab contains the marker-deduplicated daily 06:24 UTC entry
    using `/home/ubuntu/autonomous-trade-backups/state-snapshots` and
    retention count 30.
  - A temporary-directory restore drill extracted the first archive with
    tar's data-safety filter, reproduced exactly 267 regular files, and
    verified readable nonzero copies of live `config.json`, `state.json`,
    `risk.json`, and `audit/events.jsonl`; the temporary extraction was
    removed automatically.
  - Post-install production evidence showed a clean exact-commit checkout,
    dashboard HTTP 200, Gateway/dashboard/worker/Gateway-health units active,
    both Monday tmux evidence sessions present, worker service result
    `success`, positions unchanged (`CRWD=7`, `FTNT=9`, other controlled
    symbols zero), queue empty, `orders_today=2`, no worker pause file, and
    the expected weekend cycle `ok=true` /
    `skipped=expected_non_rth_data_unavailable`.

  **Failure-observability amendment.** Commit
  `4a990696c1f25bd30ed750eb12df3f6ee21b60b0` adds
  `run_state_backup.sh` and updates the cron entry to use it. The wrapper
  sources `paper.env` without printing secret values so the backup CLI can
  send the existing operator email alert when backup creation fails;
  successful backups remain silent. Alert failure is recorded in the cron JSON
  output but does not hide the original backup error. Local full suite:
  `827 passed`; VPS deployment suite: `827 passed`. The refreshed production
  crontab was reverified, and a manual wrapper run successfully created
  `paper-state-20270102T175028Z.tar.gz` (`15,777,316` bytes, verified) without
  sending a success email. Post-deploy production evidence again showed a
  clean exact checkout, dashboard HTTP 200, expected units active, both Monday
  tmux sessions present, positions/orders unchanged, no pause file, and the
  expected weekend worker skip.

  **Off-host laptop-copy amendment.** Commit
  `cad94976c346fc33eb88cb2230451efd226f0009` adds
  `scripts/pull_paper_state_backups.py`. The operator-approved pull copies
  backups from the VPS to the operator laptop over the existing SSH key path.
  It downloads each missing archive/manifest to temporary files, verifies
  archive bytes and SHA-256 against the remote manifest before activation,
  reverifies existing local copies, retains 30 contract-matching archives in
  the dedicated local backup directory, and never prints or copies the SSH
  private key. Local full suite after adding the utility: `832 passed`.

  Production pull evidence on 2027-01-02:

  - Initial pull copied and verified both then-existing archives,
    `paper-state-20270102T174139Z.tar.gz` and
    `paper-state-20270102T175028Z.tar.gz`.
  - An immediate rerun copied nothing, skipped both existing archives, and
    reverified both hashes successfully.
  - Local files matched expected sizes (`15,777,186` and `15,777,316` bytes)
    and each had its manifest plus `latest-manifest.json`.
  - A user-level Windows Task Scheduler entry was created for 08:30 local
    time and manually run successfully; its run verified both existing
    archives and wrote `ok=true` log evidence.
  - A hidden logon launcher was also installed in the operator's Startup
    folder and manually executed successfully as a fallback for days when the
    laptop is off or asleep at the daily task time. It also produced `ok=true`
    hash-reverification evidence.
  - The public repository intentionally does not contain the VPS IP, operator
    key path, or exact laptop backup path; those remain machine-local
    operational details.

  **Boundary.** VPS snapshots plus laptop copies now provide meaningful
  off-host coverage for accidental deletion, corruption, many host-loss
  scenarios, and many bad state mutations. This is still not provider/cloud
  backup or immutable offline backup: the laptop must power on or log in
  periodically, its copies are not independent immutable object storage, and
  both copies are protected by normal machine/account controls rather than a
  separate backup service. Restoring state is an incident operation: stop or
  pause the worker first, extract to a review location, compare related
  files, and only then replace active state under the deployment maintenance
  controls.

---

## Verified non-problems / do not chase these first

- `live-worker.service` showing `inactive` between timer runs is normal; it is
  a `oneshot` service triggered every five minutes.
- Regular overnight IBKR/Gateway interruptions followed by `outage_recovered`
  are expected maintenance behavior unless they fail to recover or occur during
  regular trading hours.
- During the original pre-reset audit, the then-current IBKR positions and bot
  state reconciled for FTNT and PANW; the main concern was correctness of
  protection/state metadata, not those historical share counts.
- A capital plan being `partial` is not inherently a bug. It can intentionally
  wait on bounce gates, though the trough/zero-quantity issues above can make
  that behavior incorrect or unnecessarily prolonged. There is no active
  capital plan in the current controlled baseline state.

## Suggested first implementation order

The original repair order has been completed through item 30. The fresh
2027-01-01 independent audit added items 31-36, the deployment incident
added item 37, the follow-on operations review added item 38, and the
forward-baseline measurement audit added items 39-40; all of items 31-40
are now closed and deployed. Items 42-44 are also closed. Item 41 is
implemented and deployed but awaits regular-session acceptance evidence. The
practical order is now:

1. At the next regular-session open, verify both the deployed conservative
   queued-order expiry behavior (item 18) and normal hourly freshness
   behavior (item 41); treat any queue-originated fill or false stale-data
   incident as an incident requiring review.
2. Continue the controlled item-7 forward baseline and collect a real top-up
   deficit for item 4; these are time/evidence dependent rather than coding
   tasks.
