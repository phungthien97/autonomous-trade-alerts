from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy" / "ibgateway"


def test_gateway_templates_exist() -> None:
    for name in (
        "README.md",
        "ibgateway.service",
        "live-worker.service",
        "live-worker.timer",
        "live-audit.logrotate",
        "picker-artifact-retention.service",
        "picker-artifact-retention.timer",
        "apply_ibc_incoming_api_hardening.sh",
        "deploy_paper.sh",
        "install_state_backup_cron.sh",
        "run_state_backup.sh",
        "migrate_paper_layout.sh",
    ):
        assert (DEPLOY / name).is_file()


def test_paper_units_use_split_layout() -> None:
    for name in ("live-worker.service", "picker-rank.service", "picker-summary.service", "picker-artifact-retention.service", "streamlit-dashboard.service"):
        text = (DEPLOY / name).read_text(encoding="utf-8")
        assert "EnvironmentFile=-/etc/autonomous-trade-alerts/paper.env" in text
        assert "Environment=BOT_STATE_ROOT=/var/lib/autonomous-trade-alerts/paper" in text
        assert "/opt/autonomous-trade-alerts-venv/bin/" in text
        assert "BOT_STATE_ROOT=/opt/autonomous-trade-alerts" not in text


def test_deployment_shell_files_are_lf() -> None:
    patterns = ("*.sh", "*.service", "*.timer", "*.logrotate")
    for pattern in patterns:
        for path in DEPLOY.glob(pattern):
            assert b"\r" not in path.read_bytes(), f"CR byte in {path}"


def test_requirements_lock_is_fully_pinned() -> None:
    lines = (ROOT / "requirements.lock").read_text(encoding="utf-8").splitlines()
    requirements = [line for line in lines if line.strip() and not line.startswith("#")]
    assert requirements
    assert all("==" in line for line in requirements)


def test_state_backup_cron_installer_is_private_deduplicated_and_outside_state() -> None:
    installer = (DEPLOY / "install_state_backup_cron.sh").read_text(encoding="utf-8")
    assert "/home/ubuntu/autonomous-trade-backups/state-snapshots" in installer
    assert 'chmod 700 "$OUT_DIR"' in installer
    assert "# BEGIN autonomous-trade-alerts-state-backup" in installer
    assert "# END autonomous-trade-alerts-state-backup" in installer
    assert "sed '/# BEGIN autonomous-trade-alerts-state-backup/,/# END autonomous-trade-alerts-state-backup/d'" in installer
    assert "BACKUP_OUTPUT_DIR=$OUT_DIR" in installer
    assert "RETENTION_COUNT=$RETENTION_COUNT" in installer
    assert "STATE_ROOT=$STATE_ROOT" in installer
    assert "bash $APP_ROOT/deploy/ibgateway/run_state_backup.sh" in installer
    assert "paper.env" not in installer

    runner = (DEPLOY / "run_state_backup.sh").read_text(encoding="utf-8")
    assert '/etc/autonomous-trade-alerts/paper.env' in runner
    assert 'set -a' in runner
    assert '. "$ENV_FILE"' in runner
    assert "never printed" in runner
    assert "backup_paper_state.py" in runner
    assert '--state-root "$STATE_ROOT"' in runner
    assert '--output-dir "$OUT_DIR"' in runner
    assert '--retention-count "$RETENTION_COUNT"' in runner


def test_monday_summary_has_only_the_nine_am_attempt() -> None:
    timer = (DEPLOY / "picker-summary.timer").read_text(encoding="utf-8")
    schedules = [line for line in timer.splitlines() if line.startswith("OnCalendar=")]
    assert schedules == ["OnCalendar=Mon *-*-* 09:00:00 America/New_York"]


def test_picker_artifact_retention_timer_is_weekly_after_picker_cutoff() -> None:
    timer = (DEPLOY / "picker-artifact-retention.timer").read_text(encoding="utf-8")
    assert "OnCalendar=Mon *-*-* 18:00:00 America/New_York" in timer
    assert "Persistent=true" in timer
    service = (DEPLOY / "picker-artifact-retention.service").read_text(encoding="utf-8")
    assert "--all-accounts --execute" in service
    assert "TimeoutStartSec=15min" in service
    deploy = (DEPLOY / "deploy_paper.sh").read_text(encoding="utf-8")
    assert "picker-artifact-retention.service" in deploy
    assert "picker-artifact-retention.timer" in deploy


def test_paper_deployment_waits_for_worker_and_uses_maintenance_lock() -> None:
    deploy = (DEPLOY / "deploy_paper.sh").read_text(encoding="utf-8")
    assert "acquire_maintenance_lock" in deploy
    assert "flock -w 10 8" in deploy
    assert "wait_for_live_worker_idle" in deploy
    assert "systemctl show \"$unit\" -p ActiveState" in deploy
    assert "wait_for_unit_idle live-worker.service 600" in deploy
    stop_section = deploy.split('log "stopping app timers', 1)[1].split('git checkout --detach', 1)[0]
    assert "live-worker.service" not in stop_section.split("wait_for_live_worker_idle", 1)[0]


def test_deployment_stops_controlled_units_fail_closed_and_drains_gateway_health() -> None:
    deploy = (DEPLOY / "deploy_paper.sh").read_text(encoding="utf-8")
    assert "wait_for_gateway_health_idle" in deploy
    assert "wait_for_unit_idle gateway-health.service 360" in deploy
    assert 'systemctl stop gateway-health.timer ||' not in deploy
    assert "could not stop gateway-health.timer" in deploy
    assert "could not stop app timers" in deploy
    assert "could not stop app services" in deploy
    stop_timers = deploy.split('log "stopping app timers', 1)[1].split("if ! wait_for_live_worker_idle", 1)[0]
    assert "|| true" not in stop_timers
    stop_services = deploy.split('log "stopping app services', 1)[1].split("git checkout --detach", 1)[0]
    assert "|| true" not in stop_services


def test_deployment_validation_waits_for_gateway_port_startup() -> None:
    deploy = (DEPLOY / "deploy_paper.sh").read_text(encoding="utf-8")
    validation = deploy.split('systemctl is-active --quiet gateway-health.timer || fail "gateway-health.timer is not active"', 1)[1]
    validation = validation.split('dashboard_ok=0', 1)[0]
    assert "gateway_port_ok=0" in validation
    assert "for _ in $(seq 1 36); do" in validation
    assert 'log "waiting for Gateway API port 4002"' in validation
    assert "sleep 5" in validation
    assert 'fail "Gateway API port 4002 is not listening"' in validation


def test_deployment_enforces_the_sudo_reduction_boundary() -> None:
    deploy = (DEPLOY / "deploy_paper.sh").read_text(encoding="utf-8")
    assert "SUDO_REDUCTION_BOUNDARY=feec71bb20bb15b20877bfeb431259bc2c6d7d27" in deploy
    assert 'git merge-base --is-ancestor "$SUDO_REDUCTION_BOUNDARY" "$TARGET_SHA"' in deploy
    assert "predates the sudo-reduction boundary" in deploy


def test_deployment_record_writer(tmp_path) -> None:
    import importlib.util
    import json
    from datetime import datetime, timezone

    script = DEPLOY / "write_deployment_record.py"
    spec = importlib.util.spec_from_file_location("write_deployment_record", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    now = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    path = module.write_deployment_record(tmp_path, "old", "new", now=now)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["previous_commit"] == "old"
    assert payload["commit"] == "new"
    assert json.loads((tmp_path / "deployments" / "last-successful.json").read_text(encoding="utf-8")) == payload


def test_picker_rate_limit_leaves_room_for_timer_starts() -> None:
    unit = (DEPLOY / "picker-rank.service").read_text(encoding="utf-8")
    assert "StartLimitIntervalSec=30min" in unit
    assert "StartLimitBurst=5" in unit


def test_ibc_incoming_api_hardening_is_reject_and_requires_confirmation() -> None:
    legacy = (DEPLOY / "harden_autorestart.sh").read_text(encoding="utf-8")
    assert 'lines.append("AcceptIncomingConnectionAction=reject")' in legacy
    assert 'lines.append("AcceptIncomingConnectionAction=accept")' not in legacy

    bootstrap = (DEPLOY / "install_gateway_ibc.sh").read_text(encoding="utf-8")
    assert 'replacement = "AcceptIncomingConnectionAction=reject"' in bootstrap

    apply_script = (DEPLOY / "apply_ibc_incoming_api_hardening.sh").read_text(encoding="utf-8")
    assert "CONFIRM_GATEWAY_RESTART=YES" in apply_script
    assert "restart-verify" in apply_script
    assert "--probe-untrusted-host" in apply_script
    assert "live-worker.pause" in apply_script
    assert "systemctl stop live-worker.timer 2>/dev/null || true" not in apply_script
    assert "Could not stop live-worker.timer; refusing maintenance" in apply_script
    assert "wait_for_worker_idle" in apply_script
    assert "systemctl show live-worker.service -p ActiveState" in apply_script
    assert "scripts/check_ibkr_open_orders.py" in apply_script
    assert 'MAINTENANCE_LOCK="$STATE_ROOT/.maintenance.lock"' in apply_script
    assert "flock -w 10 9" in apply_script
    assert "Timestamped config backup:" in apply_script
    assert "mktemp -d" in apply_script
    assert "sha256sum config.ini jts.ini" in apply_script
    assert 'ss -ltnH "sport = :$API_PORT"' in apply_script
    assert "grep -q ':4002'" not in apply_script

    status = (DEPLOY / "status.sh").read_text(encoding="utf-8")
    assert "IBC dialog action:" in status
    assert "Gateway TrustedIPs:" in status


def test_scoped_polkit_service_control_is_exact() -> None:
    rule = (DEPLOY / "51-autonomous-trade-alerts.rules").read_text(encoding="utf-8")
    assert 'action.id != "org.freedesktop.systemd1.manage-units"' in rule
    assert 'subject.user != "ubuntu"' in rule
    for unit in (
        "ibgateway.service",
        "streamlit-dashboard.service",
        "picker-rank.service",
        "picker-summary.service",
        "picker-artifact-retention.service",
        "gateway-health.timer",
        "live-worker.timer",
        "picker-rank.timer",
        "picker-summary.timer",
        "picker-artifact-retention.timer",
    ):
        assert f'"{unit}"' in rule
    assert 'var allowedVerbs = ["start", "stop", "restart"]' in rule
    assert "manage-unit-files" not in rule
    assert "reload-daemon" not in rule
    assert "set-property" not in rule
    assert "xvfb.service" not in rule
    assert "ibgateway-api-firewall.service" not in rule
    assert "live-worker.service" not in rule


def test_gateway_health_serializes_restart_with_manual_maintenance() -> None:
    health = (DEPLOY / "gateway-health.sh").read_text(encoding="utf-8")
    assert 'MAINTENANCE_LOCK=${MAINTENANCE_LOCK:-/var/lib/autonomous-trade-alerts/paper/.maintenance.lock}' in health
    assert "MAINTENANCE_DEFER_GRACE_SECS=${MAINTENANCE_DEFER_GRACE_SECS:-1800}" in health
    assert "probe_api 68 10" in health
    assert 'exec 9<>"$MAINTENANCE_LOCK"' in health
    assert "flock -n 9" in health
    assert "restart_skipped_maintenance=1" in health
    assert "restart_forced_after_maintenance_grace=1" in health
    assert "order-capable maintenance holds the maintenance lock" in health
    assert "restarting despite maintenance lock" in health
    assert "restart_skipped_maintenance=$restart_skipped_maintenance" in health
    assert "restart_forced_after_maintenance_grace=$restart_forced_after_maintenance_grace" in health
    assert "bounded breakglass" in health


def test_polkit_controllable_services_run_as_ubuntu() -> None:
    for name in (
        "ibgateway.service",
        "streamlit-dashboard.service",
        "picker-rank.service",
        "picker-summary.service",
        "picker-artifact-retention.service",
    ):
        text = (DEPLOY / name).read_text(encoding="utf-8")
        assert "User=ubuntu" in text, name
        assert "PermissionsStartOnly" not in text
        assert "AmbientCapabilities" not in text


def test_recurring_service_control_paths_do_not_use_sudo() -> None:
    for name in (
        "deploy_paper.sh",
        "gateway-health.sh",
        "apply_ibc_incoming_api_hardening.sh",
    ):
        text = (DEPLOY / name).read_text(encoding="utf-8")
        command_lines = [
            line.strip() for line in text.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        import re
        assert not any(re.search(r"(?<![A-Za-z0-9_-])sudo(?![A-Za-z0-9_-])", line) for line in command_lines), name
    reset = (ROOT / "app" / "live" / "paper_reset.py").read_text(encoding="utf-8")
    assert '"sudo"' not in reset
    assert 'cmd = ["systemctl", *args]' in reset


def test_unprivileged_deployment_validates_host_artifacts_without_changing_them() -> None:
    deploy = (DEPLOY / "deploy_paper.sh").read_text(encoding="utf-8")
    assert "require_unprivileged_host_artifacts" in deploy
    assert "/etc/polkit-1/rules.d/51-autonomous-trade-alerts.rules" in deploy
    assert "/usr/local/sbin/ibgateway-api-firewall" in deploy
    assert "set_ib_paper_login.sh" in deploy
    assert "set_email_alerts.sh" in deploy
    assert "systemd-analyze verify" in deploy
    assert "systemctl is-enabled --quiet" in deploy
    assert "systemctl daemon-reload" not in deploy
    assert "systemctl enable" not in deploy
    assert "sudo install" not in deploy
    assert "install -m 0644" not in deploy


def test_sudo_reduction_transition_is_confirmed_exact_and_fail_closed() -> None:
    script = (DEPLOY / "install_sudo_reduction.sh").read_text(encoding="utf-8")
    assert "CONFIRM_SUDO_REDUCTION" in script
    assert "visudo -cf" in script
    assert "picker-summary.timer" in script
    assert "systemctl daemon-reload" in script
    assert "refusing sudo reduction" in script
    assert r"ubuntu[[:space:]]+ALL=\(ALL\)[[:space:]]+NOPASSWD" in script
    assert "systemctl enable" not in script
    assert "manage-unit-files" not in script


def test_gateway_bootstrap_uses_reviewed_pinned_artifacts() -> None:
    bootstrap = (DEPLOY / "install_gateway_ibc.sh").read_text(encoding="utf-8")
    assert 'IB_GATEWAY_VERSION="10.50.1e"' in bootstrap
    assert 'IBC_VERSION="3.24.2"' in bootstrap
    assert "6c55775003698accc78b52df49092128143f1360fdef4f52cce977a1d377d28f" in bootstrap
    assert "cc097ca1dfa75413a5fbe02e4743050af15f3308eb6a97c769b3cff9850c80c5" in bootstrap
    assert "ba4a359e7c55ad000074fb71a10323eb0886764fef45b1fe4d164a47b2a78365" in bootstrap
    assert "releases/latest" not in bootstrap
    assert "download2.interactivebrokers.com/installers/ibgateway/stable-standalone" not in bootstrap
    assert "verify_sha256" in bootstrap
    assert 'grep -Fq "$IB_GATEWAY_BUILD"' in bootstrap
    assert 'run as the ubuntu service user, not root' in bootstrap
    assert 'install -d -o ubuntu -g ubuntu /opt/ibc' in bootstrap
    assert 'cp /opt/ibc/gatewaystart.sh "$launcher_tmp"' in bootstrap
    assert 'mv "$launcher_tmp" "$HOME/ibc/gatewaystart.sh"' in bootstrap
    assert '"TRADING_MODE": "paper"' in bootstrap
    assert 'grep -qx "TWS_MAJOR_VRSN=$IB_GATEWAY_MAJOR"' in bootstrap

    readme = (DEPLOY / "README.md").read_text(encoding="utf-8")
    assert "IB Gateway `10.50.1e`, and IBC `3.24.2`" in readme
    assert "The hash, not the mirror hostname, is the installation authority" in readme
