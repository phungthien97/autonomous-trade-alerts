# Agent operating notes

## Verification

- Local Windows test suite: `.venv/Scripts/python.exe -m pytest -q` from the repository root.
- Deployed VPS suite: `cd /opt/autonomous-trade-alerts && /opt/autonomous-trade-alerts-venv/bin/python -m pytest -q`.
- Before considering code changes complete, run the relevant tests and prefer the full suite when shared trading, deployment, or safety infrastructure changed.

## Production safety constraints

- Do not change production trading thresholds, picker rules, or strategy parameters during the active item-7 controlled baseline unless the operator explicitly approves a new baseline decision.
- The VPS intentionally has no in-SSH sudo path for `ubuntu`. Use the repository's deployment/service helpers and narrowly scoped polkit service control; host-root changes require an external recovery/console path.
- Normal rollback is supported only among commits at or after the sudo-reduction boundary commit `feec71b`. Older commits encode the removed sudo operating model.
- Do not expose IBKR credentials, SSH private keys, email secrets, or other secret values in chat, commits, logs, or documentation.
