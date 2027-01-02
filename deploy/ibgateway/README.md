# IB Gateway and Paper deployment

This guide is the operational contract for the current Paper deployment. Historical notes and retired scripts under `archive/` are not operational instructions.

## Layout and sources of truth

GitHub is the source of truth for application code, deployment scripts, systemd templates, documentation, and `requirements.lock`. The VPS checkout is only a disposable materialization of one exact commit.

| Path | Purpose | Source of truth |
|---|---|---|
| `/opt/autonomous-trade-alerts` | clean LF git checkout at the deployed commit | GitHub |
| `/opt/autonomous-trade-alerts-venv` | Python virtualenv built from `requirements.lock` | generated artifact |
| `/var/lib/autonomous-trade-alerts/paper` | mutable Paper state: account registry, account state, picker state, audit, deployment records | VPS; back it up |
| `/etc/autonomous-trade-alerts/paper.env` | Paper secrets and host environment | VPS only; never commit |
| `/home/ubuntu/ibc` and `/opt/ibc` | IBC runtime configuration and installation | VPS host setup |
| `/home/ubuntu/autonomous-trade-backups` | operational backups | VPS only |

The Paper service connects to the Paper Gateway at `127.0.0.1:4002`, uses `BOT_DEPLOYMENT=paper`, and must use `BOT_STATE_ROOT=/var/lib/autonomous-trade-alerts/paper`. Runtime state must not be recreated inside the git checkout.

The worker writes a deployment marker into each state root. It refuses to use a root already marked for the other environment. Live startup also refuses an unconfigured state root or a root containing Paper state. Never copy the Paper state directory to Live.

The dashboard displays the environment configured for its deployment. It is not a Paper/Live switch. The current dashboard tabs are **All Accounts**, one tab per configured account, **Picker**, and **Decision History**.

## Normal application deployment

Deploy an exact commit with:

```bash
bash /opt/autonomous-trade-alerts/deploy/ibgateway/deploy_paper.sh <git-ref>
```

If omitted, `git-ref` defaults to `origin/main`. The script resolves the ref to an exact SHA and then:

1. verifies the split state/config layout;
2. refuses to run if the checkout is dirty;
3. fetches and resolves the exact target commit;
4. refuses targets before the sudo-reduction rollback boundary;
5. acquires the shared maintenance lock;
6. stops `gateway-health.timer` and waits for any in-flight health check to finish, because that helper can restart the worker timer;
7. stops the app timers and dashboard while leaving IB Gateway and Xvfb running; failure to stop a controlled unit refuses deployment rather than continuing with unproven service control;
8. waits for any already-running worker service to finish naturally, then checks out the exact commit;
9. installs `requirements.lock` into `/opt/autonomous-trade-alerts-venv`;
10. validates that the root-owned systemd units, Gateway firewall helper, and scoped polkit rule exactly match the reviewed source artifacts;
11. installs the ubuntu-owned Gateway health helper;
12. rejects CR bytes in deployment shell/unit files;
13. runs the VPS test suite and import smoke check;
14. starts the dashboard and timers;
15. validates systemd, Gateway port 4002, dashboard HTTP, and a clean git checkout;
16. records the deployment under `/var/lib/autonomous-trade-alerts/paper/deployments/`.

The script intentionally does **not** reinstall IB Gateway/IBC, edit IBC credentials, or restart the Gateway. Those are host-level operations.

## Service privilege model

Routine application automation does not use sudo. The broad cloud-init `ubuntu ALL=(ALL) NOPASSWD:ALL` rule was removed after scoped service control was verified. Noninteractive sudo is expected to fail on the current host.

The only delegated service operations are polkit-mediated `start`, `stop`, and `restart` for these exact application units:

- `ibgateway.service`
- `streamlit-dashboard.service`
- `picker-rank.service`
- `picker-summary.service`
- `picker-artifact-retention.service`
- `gateway-health.timer`
- `live-worker.timer`
- `picker-rank.timer`
- `picker-summary.timer`
- `picker-artifact-retention.timer`

The polkit rule is installed at `/etc/polkit-1/rules.d/51-autonomous-trade-alerts.rules`. It deliberately does not allow `daemon-reload`, unit-file enable/disable, property changes, `xvfb.service`, the firewall service, `live-worker.service`, or unrelated system units. Those operations remain host-level operations.

Root-owned unit files, `/usr/local/sbin/ibgateway-api-firewall`, and the polkit rule are a reviewed host contract. Normal deployment compares content, ownership, and mode but does not rewrite them. If one of those artifacts intentionally changes, routine deployment fails closed; apply the reviewed host-artifact change through an approved provider-console/host-admin path and then rerun deployment. The one-time `install_sudo_reduction.sh` transition script is historical evidence of the migration, not a routine operational path.

## Picker artifact retention

`picker-artifact-retention.timer` runs weekly on Monday at 18:00 America/New_York, after the picker retry window and regular market close. The service executes `scripts/report_picker_artifact_retention.py --all-accounts --execute` against the Paper state root.

The retention tool protects the latest report plus any report referenced by active, pending, or last-rank state. It writes byte-exact compressed detail archives before compacting legacy reports, compresses compact summaries outside the newest 13 operational reports, prunes full detail after 730 days, and prunes compact archives after 1825 days. Each run writes an aggregate report under `/var/lib/autonomous-trade-alerts/paper/picker_artifact_reports/item16/all-accounts/`.

Manual review remains dry-run first:

```bash
cd /opt/autonomous-trade-alerts
/opt/autonomous-trade-alerts-venv/bin/python scripts/report_picker_artifact_retention.py \
  --state-root /var/lib/autonomous-trade-alerts/paper \
  --account-id DUR235447
```

Do not run manual `--execute` while the weekly retention service is running.

## Operational-state recovery backups

`scripts/backup_paper_state.py` creates compressed recovery archives of the mutable Paper state tree. It is non-trading maintenance: it does not connect to the broker, submit orders, pause the worker, or alter active live state. The archive contains the account registry, account live state/audit/state backups, baseline reports, picker state and ranking evidence, deployment records, verification artifacts, and other current files under `/var/lib/autonomous-trade-alerts/paper`, except `backups/`, `.maintenance.lock`, `live-worker.pause`, and temporary `*.tmp` files.

Production archives are outside the active state tree at `/home/ubuntu/autonomous-trade-backups/state-snapshots/`. Each `paper-state-<UTC>.tar.gz` archive has a `.manifest.json` sidecar recording input counts/bytes, exclusions, archive size, SHA-256, entry count, and the important consistency boundary: this is a point-in-time-per-file archive, not a transactional cross-file database snapshot. Critical JSON files are individually atomic, so restore review must still compare related files rather than assuming one exact global instant.

Install or refresh the ubuntu user's daily 06:24 UTC cron entry with:

```bash
bash /opt/autonomous-trade-alerts/deploy/ibgateway/install_state_backup_cron.sh
```

The cron entry invokes `run_state_backup.sh`, retains the newest 30 tool-created archives, and writes cron output to `cron.log` in the backup directory. The runner sources `paper.env` without printing it so a backup failure can send the existing operator email alert; successful backups do not send email. Retention deletes only files matching this tool's `paper-state-*.tar.gz` naming contract in that dedicated directory; unrelated migration/incident backups under `/home/ubuntu/autonomous-trade-backups/` are not managed.

These snapshots protect against accidental deletion, corruption, or a bad state mutation on the VPS. For host-loss coverage, `scripts/pull_paper_state_backups.py` can copy them to an operator-controlled machine over the existing SSH path. The pull utility downloads only exact `paper-state-*.tar.gz` names, writes temporary download files, verifies archive bytes and SHA-256 against the remote manifest before activating the local copy, reverifies existing local copies, and prunes only contract-matching files in its dedicated local directory. Example shape:

```bash
python scripts/pull_paper_state_backups.py \
  --host <vps-host> \
  --user ubuntu \
  --identity-file <operator-ssh-private-key> \
  --local-dir <operator-local-backup-directory>
```

Host/IP values, private-key paths, and the operator machine's exact local backup path are machine-local operational details and must not be committed to the public repository. The current operator laptop has a user-level daily Task Scheduler entry plus a hidden logon launcher; both invoke the same wrapper and append `pull.log`/`scheduled-task.log` evidence in the local backup directory. The laptop copy is only as reliable as that laptop being powered on or logging in periodically, so provider/cloud backup would still be stronger.

Restore is an incident operation, not a routine command. First extract to a review directory and inspect; do not unpack over active state:

```bash
mkdir -p /home/ubuntu/state-restore-review
tar -xzf /home/ubuntu/autonomous-trade-backups/state-snapshots/paper-state-<UTC>.tar.gz \
  -C /home/ubuntu/state-restore-review
```

Compare the reviewed files under `/home/ubuntu/state-restore-review/state/` with active state. Because the archive is point-in-time-per-file rather than transactional across files, do not assume every file came from exactly the same worker instant. If replacement is necessary, pause/stop the worker under the normal maintenance controls, replace only the specific reviewed files needed for recovery, preserve pre-repair copies, and inspect audit/risk/queue/open-order consistency before restarting. A whole-tree restore is usually wrong when only one file is corrupt.

## Rollback

For normal application rollback, deploy a previous commit explicitly:

```bash
bash /opt/autonomous-trade-alerts/deploy/ibgateway/deploy_paper.sh <previous-post-migration-sha>
```

There are now two rollback boundaries:

1. Commits before the split-layout migration refer to the old mixed source/state layout. Do not use the normal deployment script to roll back across that boundary. If the initial layout migration itself must be reversed, restore the migration backup under `/home/ubuntu/autonomous-trade-backups/` according to the incident procedure.
2. `feec71bb20bb15b20877bfeb431259bc2c6d7d27` is the sudo-reduction boundary. Normal rollback is supported only among commits at or after that boundary, and current deployment automation enforces that boundary with `git merge-base --is-ancestor`. Earlier commits contain sudo-dependent recovery/deployment scripts and do not contain the polkit host artifact in their source tree, so rolling back across the boundary can strand recovery automation on a host where sudo has intentionally been removed. Crossing that boundary requires an approved external host-admin path and an explicit incident plan.

Post-boundary rollback was production-verified on 2027-01-01 UTC after sudo removal: `5defccd` rolled back to `feec71b` with 689 VPS tests passing, then rolled forward to `5defccd` with 689 VPS tests passing. Services, dashboard HTTP, timers, positions, queue, and order counters were verified unchanged after roll-forward.


## Worker outage and open-order recovery

Order-capable worker cycles are not allowed to calculate fresh decisions beside unknown broker order state. If broker open orders are already present at worker startup, or the broker/open-order rows cannot be verified, the worker writes the outage marker and skips that cycle before any new order-capable path. On the next price-healthy startup, outage recovery verifies and cancels the account-scoped open orders, clears stale queued decisions, rereads broker positions/cash, and only then allows normal decisions. Unidentifiable open-order rows are treated as unverifiable rather than as absent. If a cancel request cannot be broker-confirmed before the order timeout, the result remains `submitted`; it is not relabeled `cancelled`, so the open-order preflight/recovery path remains responsible for reconciliation.

Repeated outage cycles preserve the original `started_at_utc` and update `last_seen_at_utc`. This keeps recovery classification tied to the true outage duration instead of resetting the clock every five minutes.

## Manual shell operations

Before running Python snippets manually on the VPS, load the Paper environment so `BOT_STATE_ROOT` and broker settings are correct:

```bash
set -a
. /etc/autonomous-trade-alerts/paper.env
set +a
cd /opt/autonomous-trade-alerts
/opt/autonomous-trade-alerts-venv/bin/python ...
```

Never print or copy the contents of `paper.env` into chat, tickets, logs, or git.

Useful checks:

```bash
bash /opt/autonomous-trade-alerts/deploy/ibgateway/status.sh
cd /opt/autonomous-trade-alerts && git status --porcelain
systemctl list-timers live-worker.timer picker-rank.timer picker-summary.timer picker-artifact-retention.timer gateway-health.timer --no-pager
journalctl -u live-worker.service -n 80 --no-pager
```

## One-time split-layout migration

The migration from the historical mixed checkout/state layout is performed from a temporary clean clone, because the old checkout does not contain the migration script:

```bash
git clone https://github.com/phungthien97/autonomous-trade-alerts.git /tmp/autonomous-migration-bootstrap
bash /tmp/autonomous-migration-bootstrap/deploy/ibgateway/migrate_paper_layout.sh --execute [git-ref]
```

The script defaults to a dry run without `--execute`. It stops app timers, snapshots state, moves active state to `/var/lib/autonomous-trade-alerts/paper`, writes `/etc/autonomous-trade-alerts/paper.env`, moves the old checkout intact into a restricted backup, replaces it with a fresh full clone, and prints the deployment command to run next. It deliberately does not reactivate legacy root `state_live/` as active state.

This is a one-time host migration. It requires host-level root access and is not a routine operation on the sudo-reduced host; use an approved provider-console/host-admin path if it ever must be repeated. Normal deployments afterwards use only `deploy_paper.sh`.

## Dashboard/manual order-capable maintenance

Dashboard rebalance and reduce-to-budget actions acquire the shared maintenance lock, write `/var/lib/autonomous-trade-alerts/paper/live-worker.pause` when no operator pause already exists, stop `live-worker.timer`, and wait for any already-running worker service to finish naturally before verifying broker quiescence. The pause file is required coordination metadata: it prevents the Gateway health checker from immediately restarting the worker timer while manual order maintenance is in progress. Successful maintenance removes only a pause file it created and restarts the timer only when the timer was active beforehand and there was no pre-existing operator pause. If the natural-drain or open-order preflight fails, the pause file and stopped timer are intentionally left in place for inspection. Manual and capital-plan order loops also re-read the atomic trading-enabled gate immediately before each broker order, so a mid-maintenance disable stops later submissions even if earlier orders already reached the broker.

Gateway health uses the same maintenance lock before restarting an unhealthy Gateway. A port-up API failure is confirmed with a second probe first. If order-capable maintenance holds the lock, automatic recovery is deferred and the health log/email explicitly report `restart_skipped_maintenance=1`; this avoids restarting Gateway underneath a live broker-order sequence because of a false or transient probe. If maintenance remains continuously locked beyond the bounded 30-minute grace, health treats it as potentially wedged and proceeds with an explicit breakglass restart, reported as `restart_forced_after_maintenance_grace=1`. When the lock is free, health holds it through the restart/reverification critical section so a manual order action cannot begin halfway through Gateway recovery.

An `Unrecognized Username or Password` dialog during Gateway's scheduled token AutoRestart is not by itself proof that the stored paper password is wrong. The decisive credential evidence is a later password-path launcher login: if it records `Passed pwd authentication` / `authenticated=true` and the API becomes healthy, do not rotate credentials merely because the token-path dialog appeared.

## Item-#7 measured baseline reset

The item-#7 baseline uses a clean virtual $10,000 whole-share Paper wallet. The reset is an explicit operational action, not part of normal deployment, because it flattens current bot positions and rewrites mutable experiment state after archiving it.

Preferred execution shortly before regular-market open:

```bash
set -a
. /etc/autonomous-trade-alerts/paper.env
set +a
cd /opt/autonomous-trade-alerts
/opt/autonomous-trade-alerts-venv/bin/python \
  scripts/reset_item7_baseline.py \
  --state-root /var/lib/autonomous-trade-alerts/paper \
  --account-id DUR235447 \
  --capital-usd 10000 \
  --wait-for-rth \
  --execute
```

The script acquires the shared deployment maintenance lock at `/var/lib/autonomous-trade-alerts/paper/.maintenance.lock`, writes `/var/lib/autonomous-trade-alerts/paper/live-worker.pause`, stops `live-worker.timer`, and waits for any already-running worker service to finish naturally before waiting for regular hours. Gateway health checks honor that pause file instead of automatically resuming the worker. The reset cancels only scoped bot-book orders, waits for those cancellations to disappear from open-order state, verifies stable positions, flattens only scoped bot-book positions, archives the pre-reset state and post-flatten audit under `/var/lib/autonomous-trade-alerts/paper/backups/`, writes clean baseline metadata/state, removes the pause file, and restarts the worker timer only after a successful reset. If it fails, it intentionally leaves the pause file and worker timer stopped for manual inspection.

Monitor the foreground output and, from another shell, run:

```bash
bash /opt/autonomous-trade-alerts/deploy/ibgateway/status.sh
```

## Gateway API firewall

The Gateway API listener can bind all interfaces even though workers normally connect through localhost. Use [`ibgateway-api-firewall.sh`](ibgateway-api-firewall.sh) and [`ibgateway-api-firewall.service`](ibgateway-api-firewall.service) to block TCP access to the Paper API port on the public interface. The rule is intentionally scoped to the public interface only; localhost and `tailscale0` remain available.

The firewall script and matching systemd unit are root-owned host artifacts. Normal deployment validates that they exactly match the reviewed source but does not rewrite them. Verify the running posture with:

```bash
systemctl is-active ibgateway-api-firewall.service
```

From outside the VPS, a TCP connection to the public IP on port 4002 should time out. On the VPS, `127.0.0.1:4002` must still connect. A future Live Gateway API port must receive the same treatment before real-money use.

Unprivileged netfilter inspection is intentionally unavailable after sudo reduction: `/usr/local/sbin/ibgateway-api-firewall status` can print empty rule sections and still exit zero because `iptables` cannot read the rules without root. Treat that output as inconclusive, not as proof that the rule is present or absent. Definitive iptables inspection or firewall-rule repair is an external host-admin operation.

## IBC incoming-API hardening

The required application-level posture is `AcceptIncomingConnectionAction=reject` in `/home/ubuntu/ibc/config.ini` with explicit Gateway trusted API IPs in `/home/ubuntu/Jts/jts.ini`. The worker needs only `127.0.0.1`. No Tailscale client IP is currently trusted intentionally; direct API access from Tailscale devices is not part of the dashboard or worker design. If that ever changes, add the exact client IP explicitly and document why it is needed.

Normal application deployment does not mutate these files or restart Gateway. Review the posture without changing anything with:

```bash
bash /opt/autonomous-trade-alerts/deploy/ibgateway/apply_ibc_incoming_api_hardening.sh report
```

To stage the configuration change without restarting Gateway:

```bash
bash /opt/autonomous-trade-alerts/deploy/ibgateway/apply_ibc_incoming_api_hardening.sh execute
```

The staged change does not affect the already-running Gateway. Apply it only in an approved maintenance window outside regular market hours:

```bash
CONFIRM_GATEWAY_RESTART=YES bash /opt/autonomous-trade-alerts/deploy/ibgateway/apply_ibc_incoming_api_hardening.sh restart-verify
```

`restart-verify` first acquires the same deployment maintenance lock used by dashboard order actions, then writes a temporary worker pause file, stops `live-worker.timer`, and waits for any already-running `live-worker.service` cycle to finish naturally rather than killing it inside broker/order logic. It then performs a read-only all-clients open-order preflight, creates a timestamped permission-restricted backup of `config.ini` and `jts.ini`, applies the config, restarts `ibgateway.service`, waits for the exact configured API port, requires the config to remain hardened, performs a real localhost API probe, and then attempts an API connection to the VPS Tailscale IP. Because the Tailscale IP is not in `TrustedIPs`, that non-local probe must be rejected. The worker timer is resumed only if all checks pass. If verification fails, the pause file and stopped worker are intentionally left in place for manual inspection. Reports and config backups are written under `/var/lib/autonomous-trade-alerts/paper/ibc_hardening_reports/`.

If there is intentionally no local non-loopback probe path, `SKIP_UNTRUSTED_PROBE=YES` may be set only when an equivalent external negative test is performed and recorded. Do not use that bypass merely because the negative probe is inconvenient.

## Gateway and IBC host boundary

The currently documented host baseline is Ubuntu 24.04, Python 3.12, OpenJDK 17, IB Gateway `10.50.1e`, and IBC `3.24.2`. IB Gateway/IBC installation and credential recovery remain host-level procedures. `install_gateway_ibc.sh` is bootstrap material, not part of the normal application deployment path.

The bootstrap is pinned rather than a floating latest-download install:

- IB Gateway x64 installer SHA-256: `6c55775003698accc78b52df49092128143f1360fdef4f52cce977a1d377d28f`
- IBC Linux zip SHA-256: `cc097ca1dfa75413a5fbe02e4743050af15f3308eb6a97c769b3cff9850c80c5`
- IBC `IBC.jar` SHA-256 after extraction: `ba4a359e7c55ad000074fb71a10323eb0886764fef45b1fe4d164a47b2a78365`

IBKR does not publish a stable versioned archival URL for older Linux Gateway installers; the script therefore uses a mirrored `10.50.1e` installer whose SHA-256 exactly matches the production installer originally downloaded from IBKR on 2026-09-23. The hash, not the mirror hostname, is the installation authority. IBC is fetched from its exact upstream `3.24.2` release asset rather than the floating latest-release API. Any intentional Gateway/IBC upgrade must be a reviewed commit that changes the version constants and hashes together, then validates Gateway login, API hardening, worker connection policy, and regular-session order behavior.

Run the bootstrap as the `ubuntu` service user, not as root; otherwise the Gateway would be installed under the wrong home directory. Before starting it on a bare host, the host administrator must prepare the IBC install directory once:

```bash
install -d -o ubuntu -g ubuntu /opt/ibc
```

The script verifies that `/opt/ibc` is ubuntu-writable and fails closed with the recovery command if it is not. When the home launcher is absent, it seeds `/home/ubuntu/ibc/gatewaystart.sh` from the verified IBC template with the exact Paper paths and `TWS_MAJOR_VRSN=1050`, matching the production launcher variables; an existing home launcher is not overwritten, but its major version and Paper mode are verified.

Before any Live setup, complete [`docs/release_checklist.md`](../../docs/release_checklist.md). A future Live service must use a separate Gateway login at `127.0.0.1:4001`, `BOT_DEPLOYMENT=live`, a dedicated account ID, and a new empty state folder such as `/var/lib/autonomous-trade-alerts/live`. Example service: [`live-worker-live.service.example`](live-worker-live.service.example). It is a template and must be reviewed and configured before use.
