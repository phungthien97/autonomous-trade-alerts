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

Do not run `apply` until at least two key-based SSH logins have been independently verified. The helper creates a timestamped sshd configuration backup and rolls back its drop-in if `sshd -t` fails.

## Residual access risk

`ubuntu` still has broad passwordless sudo. This is deliberately unchanged in the first hardening phase because current deployment, Gateway recovery, migration, and operational automation depend on noninteractive root actions. Simply replacing `ALL` with broad `systemctl`/`install` permissions would not meaningfully reduce risk because service control and file installation are still root-equivalent.

A future minimization phase should first redesign which components genuinely need root, move recurring recovery into narrowly scoped root-owned systemd units or helpers, and only then reduce operator sudo. Do not disable passwordless sudo before that design is tested; doing so would mainly break recovery automation without removing the root-equivalent service paths.

A kernel update was also pending after package installation. Rebooting the trading host is a separate operational decision and was not part of this hardening step.
