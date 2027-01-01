# Operator access recovery

This deployment can show a **non-secret path hint** for the operator's backup SSH private key in the dashboard under **Operator access recovery**.

The exact operator-machine path is intentionally not committed to this repository because the repository is public. The VPS only stores the path hint in the dashboard environment; it does **not** store the private key.

## Current backup-key convention

The backup key created for the current operator laptop uses the filename:

```text
vps-backup-key-2027-01-01.key
```

On a Windows operator machine it normally lives under that user's `.ssh` directory, for example:

```text
C:\Users\<operator-user>\.ssh\vps-backup-key-2027-01-01.key
```

The dashboard shows the configured exact path hint when `OPERATOR_BACKUP_SSH_KEY_PATH` is set on the VPS.

## Important safety rules

- The private key file is sensitive. Treat it like a password.
- Do not paste the private key contents into the dashboard, email, chat, or this repository.
- The matching `.pub` file is public and is not useful by itself for emergency login.
- Keep at least one copy of the private key somewhere separate from the primary laptop, ideally in a password manager or on encrypted backup media.

## Emergency login shape

Once the private key file is available on a trusted machine, the login command has this shape:

```bash
ssh -i /path/to/vps-backup-key-2027-01-01.key ubuntu@15.235.62.2
```

Use the exact server address and key path current at the time of recovery.
