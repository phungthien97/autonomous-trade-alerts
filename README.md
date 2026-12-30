# Autonomous Trade Bot

This application runs an hourly price-signal strategy through an IBKR account. The worker decides whether an active stock should be bought or sold. The picker decides which stocks are eligible and what buy/sell settings to use. Paper and Live use separate deployments and separate state folders.

## Main guides

- [Picker plan](docs/picker_improvements_plan.md): agreed behavior in plain language.
- [Architecture guide](docs/architecture.md): how picker, worker, broker, and dashboard connect.
- [Live trading problem backlog](docs/live_trading_problem_backlog.md): active operational and trading correctness issues.
- [Release checklist](docs/release_checklist.md): steps required before any Live deployment.
- [Deployment operations](deploy/ibgateway/README.md): Gateway host and service configuration.
- [Testing guide](docs/development_testing.md): local commands and safe test setup.

Historical research, incident reviews, and completed implementation notes are under [archive/docs](archive/docs/). They are historical and may describe behavior that has since changed.

## Runtime overview

- The live worker runs on a five-minute schedule. It uses regular US market hours for orders.
- The picker ranks S&P 500 stocks weekly. It tests the previous six months, requires four profitable months out of six, positive compounded return, and a positive latest month. The latest one-week optimization supplies each selected stock's buy and sell settings.
- In Automatic mode, the newest picker result becomes the planned active list. In Manual mode, the user's list remains active while automatic results remain available for review.
- Orders use whole shares, a hard USD trading budget, and IBKR reported fees for completed fills. Buy and sell slippage are estimated separately from recent fills once there are enough fills.
- The dashboard provides an all-account summary, account-specific controls, a newest picker report, and a two-year Decision History tab.

## Local setup

See [docs/development_testing.md](docs/development_testing.md). For local development, create a virtual environment, install `requirements.txt`, then run the app or tests with that environment's Python. Reproducible VPS deployment installs the exact versions in `requirements.lock` instead.

## Paper and Live separation

Paper mode connects to the paper Gateway on port 4002 and stores runtime state outside the source checkout under `/var/lib/autonomous-trade-alerts/paper` on the deployment host. Live mode uses a separate Live Gateway login, port 4001, an explicitly selected account ID, and a clean `BOT_STATE_ROOT`. The deployment guard refuses to reuse a state root marked for the other environment. A Live deployment must be configured and reviewed using the release checklist; this repository change does not deploy or connect a Live account.
