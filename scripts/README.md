# Operational scripts

Only reusable operational scripts belong in this directory. Dated incident probes and one-time patches are intentionally not kept here; use git history or `archive/one_offs/` for those records.

- `check_live_imports.py`: lightweight smoke check that the live packages import successfully.
- `repair_first_entry_state.py`: repairs missing first-entry state from audit fills. Dry-run is the default; use `--apply` only after reviewing the proposed changes.
- `report_item7_baseline.py`: writes the consolidated measured-baseline review report for item 7.
- `verify_regular_session_open.py`: read-only evidence collector for regular-session queue-expiry and hourly decision-data freshness verification; writes timestamped artifacts only when `--out-dir` is supplied and never inspects or mutates broker orders. After a normal 14:30 UTC open, the first data-bearing hourly cycle may appear around 15:15 UTC with delayed Paper data and the conservative warmup window can extend to about 15:45 UTC.
- `analyze_regular_session_open_evidence.py`: read-only summarizer for the timestamped artifacts produced by `verify_regular_session_open.py`; reports queue-expiry evidence, hourly freshness evidence, incidents, malformed artifacts, and whether evidence remains inconclusive.
- `reset_item7_baseline.py`: controlled operational reset used to initialize the item-7 baseline; use only through an approved maintenance procedure.
- `report_picker_artifact_retention.py`: reports picker ranking-artifact retention actions for one account or all configured accounts. Dry-run is the default; use `--execute` only through the approved weekly automation or after reviewing the plan and approving artifact migration/compression/pruning.

Do not run operational scripts against a live deployment unless the release checklist explicitly calls for it.
