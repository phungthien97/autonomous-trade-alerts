# Developer testing guide

Use the repository's pytest suite. Tests must use temporary directories and fake
brokers; do not connect to TWS or IB Gateway during unit or integration tests.

## Safe seams already in the code

- State locations: pass `LivePaths(project_root=tmp_path)` and
  `PickerPaths(project_root=tmp_path)` so tests never touch repository state.
- Broker behavior: use `InMemoryBroker` for worker and order-flow tests. Inject
  fake IB clients into `IbkrBroker(ib=...)` when testing IBKR mapping.
- Time: pass timestamps to `run_live_once`, picker functions, and session
  helpers. Avoid tests that depend on the machine's current time.
- Email: patch the relevant sender (`send_picker_email` or notifier function)
  and collect its arguments; tests should never send real email.
- Orders: use `live_dry_run`, `sim`, or the in-memory broker. Never enable real
  order submission in tests.

## Useful focused checks

Run a focused file with `python -m pytest tests/test_live_executor.py -q` and the
full suite with `python -m pytest tests -q`.

## Deployment dependencies

Local development may install the direct dependencies in `requirements.txt`. The reproducible VPS deployment instead installs the exact transitive dependency set in `requirements.lock`. Update the lock only from a known-good deployment environment and run the full test suite before using it.
