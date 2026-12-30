# Release checklist

This checklist describes preparation only. Do not point it at a real Live account until the operator has reviewed the account, credentials, and service settings.

## Reproducible Paper deployment

- [ ] Deploy with `deploy/ibgateway/deploy_paper.sh` using an exact git ref; do not copy application files from a Windows working tree.
- [ ] Confirm `/opt/autonomous-trade-alerts` is a clean git checkout at the intended commit.
- [ ] Confirm Paper state is under `/var/lib/autonomous-trade-alerts/paper`, not inside the checkout.
- [ ] Confirm secrets are in `/etc/autonomous-trade-alerts/paper.env` with restricted permissions and are absent from git.
- [ ] Confirm the Python environment was installed from `requirements.lock`.
- [ ] Confirm deployment shell scripts and systemd units contain LF line endings.
- [ ] Record the deployed commit and confirm a post-migration rollback commit is known.

## Paper validation

- [ ] Run the full automated test suite and record the result.
- [ ] Confirm the Paper worker connects only to the paper Gateway on port 4002.
- [ ] Confirm the Paper service sets `BOT_DEPLOYMENT=paper` and its own `BOT_STATE_ROOT`.
- [ ] Validate picker ranking, Monday summary email, Manual mode, and review of the automatic recommendation.
- [ ] Validate whole-share buys, sells, partial fills, fees, budget ceiling, and priority use of shared leftover cash.
- [ ] Validate outage recovery cancels old queued orders and recalculates from fresh account data.
- [ ] Confirm account history and combined email contain the intended account details.

## Prepare a separate Live deployment

- [ ] Create a dedicated Live IBKR login and Gateway configuration. Keep its credentials separate from Paper.
- [ ] Confirm the Live Gateway uses port 4001 and binds to localhost only.
- [ ] Create a new, empty Live state directory outside the Paper checkout, for example `/var/lib/autonomous-trade-alerts/live`.
- [ ] Set `BOT_DEPLOYMENT=live` and `BOT_STATE_ROOT` to that new directory in the Live service only.
- [ ] Confirm the Live directory contains no copied Paper account registry, positions, cash, settings, queues, picker results, or history.
- [ ] Start setup with the explicitly selected IBKR account ID. Verify it is the intended dedicated bot account.
- [ ] Ensure the account has no open orders or existing holdings before adding it to the bot.
- [ ] Convert/fund the bot's intended budget as USD in IBKR; the bot does not convert currencies.
- [ ] Verify the configured USD budget is no greater than actual available bot funds.
- [ ] Confirm the dashboard labels the deployment Live and displays the intended account alias and immutable account ID.
- [ ] Review the Monday summary, active list, settings, and order plan before enabling scheduled Live operation.
- [ ] Record who reviewed and approved the Live configuration, date, service version, account ID, and state root.

## Separation checks

- [ ] Starting Live against a Paper-marked state root must fail.
- [ ] Starting Paper against a Live-marked state root must fail.
- [ ] Live startup without an explicit clean `BOT_STATE_ROOT` must fail.
- [ ] Live startup without the intended account ID must fail.
- [ ] Dashboard environment display must not offer an environment switch.
