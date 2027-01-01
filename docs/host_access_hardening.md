# Host access hardening

This note records the operator-access hardening applied to the paper-trading VPS on 2027-01-01.

## SSH

Public key authentication remains enabled. Password and keyboard-interactive authentication are disabled through:

```text
/etc/ssh/sshd_config.d/00-autonomous-trade-alerts-hardening.conf
```

The immediate pre-change sshd configuration backup was stored on the VPS at:

```text
/etc/ssh/sshd-config-backup-20270101T182834Z
```

Post-change verification:

- original operator key login succeeded;
- backup operator key login succeeded;
- effective `sshd -T` values included `passwordauthentication no`, `kbdinteractiveauthentication no`, and `pubkeyauthentication yes`;
- a password-only client probe failed with only `publickey` advertised.

The backup private key remains operator-managed. The dashboard contains only a non-secret path hint under **Operator access recovery**; the private key is not stored on the VPS.

## fail2ban

`fail2ban` is installed, enabled, and active with an SSH jail configured at:

```text
/etc/fail2ban/jail.d/sshd-autonomous.conf
```

Initial activation already showed hostile internet login attempts being banned. This is additional protection, not a replacement for disabling password authentication.

## Dashboard operator identity

The Streamlit dashboard remains localhost-only behind Tailscale Serve. Tailscale Serve strips spoofed identity headers and supplies authenticated `Tailscale-User-*` headers for tailnet requests.

The application now:

- requires an authenticated Tailscale operator identity;
- checks that identity against the server-side `DASHBOARD_ALLOWED_OPERATORS` allowlist;
- fails closed when no allowlist is configured;
- binds the authenticated identity to the request context;
- writes `operator_identity` into audit rows created during that dashboard request.

The exact operator allowlist is deployment configuration on the VPS and is intentionally not committed to the public repository.

## Reproducible helper

`deploy/ibgateway/harden_host_access.sh` supports:

```bash
bash deploy/ibgateway/harden_host_access.sh report
CONFIRM_HOST_ACCESS_HARDENING=YES bash deploy/ibgateway/harden_host_access.sh apply
```

Do not run `apply` until at least two key-based SSH logins have been independently verified. The helper creates a timestamped sshd configuration backup and rolls back its drop-in if `sshd -t` fails. Because the later sudo-minimization phase intentionally removed noninteractive host-root access, reapplying this host helper now requires an approved external host-admin path; it is primarily a record of how the already-applied SSH/fail2ban posture was created.

## sudo and service minimization

The second hardening phase removed the broad cloud-init passwordless-sudo rule after replacing the recurring runtime use cases with narrowly scoped service delegation.

Removed rule:

```text
ubuntu ALL=(ALL) NOPASSWD:ALL
```

The pre-change sudoers fragment backup is stored on the VPS at:

```text
/var/backups/autonomous-trade-alerts-sudo-reduction/90-cloud-init-users.20270101T212659Z
```

The transition marker is:

```text
/var/lib/autonomous-trade-alerts/paper/sudo-reduction.json
```

Because `ubuntu` is not a member of the `sudo` or `admin` groups, removing that cloud-init rule means there is no intended in-SSH sudo path for the application operator account. This is deliberate: host-root recovery must happen outside the application attack surface through the provider console/recovery process, not through the `ubuntu` runtime account.

Post-change verification on 2027-01-01 UTC:

- `sudo -n true` fails noninteractively;
- the original operator SSH key still works;
- the backup operator SSH key still works;
- exact unprivileged stop/start of `picker-summary.timer` succeeds;
- unprivileged `systemctl daemon-reload` remains denied;
- a full application deployment at commit `feec71bb20bb15b20877bfeb431259bc2c6d7d27` completed after sudo removal, including 689 VPS tests, service restarts, dashboard validation, and deployment-record validation;
- the follow-on operational-documentation deployment at commit `5defccd238f34d93773e2fdbb67f9c950fcaec98` also completed after sudo removal with 689 VPS tests;
- unprivileged `systemctl restart streamlit-dashboard.service` succeeded through the scoped restart verb and the dashboard returned HTTP 200.
- post-boundary rollback from `5defccd` to `feec71b` and roll-forward to `5defccd` both completed after sudo removal with 689 VPS tests each; this verifies normal rollback inside the supported post-sudo-reduction boundary.

### Delegated service operations

The only routine service control available to `ubuntu` is polkit-mediated `start`, `stop`, and `restart` for the exact application units listed in:

```text
/etc/polkit-1/rules.d/51-autonomous-trade-alerts.rules
```

The source copy is `deploy/ibgateway/51-autonomous-trade-alerts.rules`. The rule deliberately excludes unit-file enable/disable, daemon reload, property changes, `xvfb.service`, `ibgateway-api-firewall.service`, `live-worker.service`, and unrelated system units.

### Root-owned host contract

Root-owned systemd units, the API firewall helper, and the polkit rule are now treated as a reviewed host contract. Normal deployment validates their content, ownership, and mode but intentionally does not rewrite them. This prevents a compromised `ubuntu` runtime account from turning application deployment into arbitrary root execution.

The tradeoff is deliberate: changing those root-owned artifacts, rotating root-owned environment files, repeating host migrations, or installing host packages now requires an approved external host-admin path such as the provider console/recovery process. Routine application deployment, rollback, Gateway recovery, dashboard operation, picker timers, and worker timers do not require that path.

`deploy/ibgateway/install_sudo_reduction.sh` records the one-time transition procedure. It is not a routine operational script and cannot be reused now that passwordless sudo has been removed.

A kernel update was also pending after the earlier package installation. Rebooting the trading host is a separate operational decision and was not part of this hardening step.
