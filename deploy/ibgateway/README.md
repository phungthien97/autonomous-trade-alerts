# IB Gateway deployment

This guide describes the existing host setup and the separation required for the current bot. The historical operating notes below may refer to retired services; follow the **Current deployment contract** for the active setup.

## Current deployment contract

The Paper service connects to the Paper Gateway at `127.0.0.1:4002`, uses `BOT_DEPLOYMENT=paper`, and stores its data under `/opt/autonomous-trade-alerts`. A future Live service must use a separate Gateway login at `127.0.0.1:4001`, `BOT_DEPLOYMENT=live`, a dedicated account ID, and a new empty state folder such as `/var/lib/autonomous-trade-alerts/live`. Example service: [`live-worker-live.service.example`](live-worker-live.service.example). It is a template and must be reviewed and configured before use.

The worker writes a deployment marker into each state root. It refuses to use a root already marked for the other environment. Live startup also refuses an unconfigured state root or a root containing Paper state. Never copy the Paper state directory to Live.

The dashboard displays the environment configured for its deployment. It is not a Paper/Live switch. The current dashboard tabs are **All Accounts**, one tab per configured account, **Picker**, and **Decision History**.

Before any Live setup, complete [`docs/release_checklist.md`](../../docs/release_checklist.md). No Live Gateway or account is configured by this code change.

## Existing host notes

The OVH host below currently represents the Paper installation. Details such as IP address, installed Gateway version, service status, and credentials can change; verify them on the host before operational use. Keep credentials outside the repository and restrict Gateway API ports to localhost.

The current Paper worker unit is [`live-worker.service`](live-worker.service). Picker ranking and Monday summary services are configured separately through the accompanying systemd units and timers. Check those files and the installed host units together before changing schedules.

Historical V1/V2 paper workers and old probe procedures are retired. Remaining historical notes in this file are retained for host rebuild context only; do not use them as current app behavior instructions.
