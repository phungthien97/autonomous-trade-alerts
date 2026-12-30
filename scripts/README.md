# Operational scripts

Only reusable operational scripts belong in this directory. Dated incident probes and one-time patches are intentionally not kept here; use git history for those records.

- `check_live_imports.py`: lightweight smoke check that the live packages import successfully.
- `paper_account_reset.py`: destructive paper-account reset utility. Dry-run is the default; review the output carefully before using `--execute`.
- `repair_first_entry_state.py`: repairs missing first-entry state from audit fills. Dry-run is the default; use `--apply` only after reviewing the proposed changes.

Do not run operational scripts against a live deployment unless the release checklist explicitly calls for it.
