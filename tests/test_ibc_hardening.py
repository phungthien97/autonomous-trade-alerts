import json
import os
import stat
import sys
import types
from pathlib import Path

from app.ibc_hardening import apply_configuration, inspect_configuration, parse_trusted_ips, probe_api_connection
from scripts.report_ibc_api_hardening import main as report_main


def _write_configs(tmp_path: Path, *, action: str = "accept", trusted: str = "127.0.0.1") -> tuple[Path, Path]:
    ibc = tmp_path / "config.ini"
    jts = tmp_path / "jts.ini"
    ibc.write_text(
        "# comment\n"
        "IbLoginId=paper-user\n"
        "IbPassword=paper-secret\n"
        "OverrideTwsApiPort=4002\n"
        "ReadOnlyApi=no\n"
        "TradingMode=paper\n"
        f"AcceptIncomingConnectionAction={action}\n",
        encoding="utf-8",
    )
    jts.write_text(f"[IBGateway]\nTrustedIPs={trusted}\n", encoding="utf-8")
    return ibc, jts


def test_parse_trusted_ips_accepts_common_separators() -> None:
    assert parse_trusted_ips("127.0.0.1, 100.1.2.3;::1") == ["127.0.0.1", "100.1.2.3", "::1"]


def test_inspect_reports_accept_as_needing_hardening(tmp_path) -> None:
    ibc, jts = _write_configs(tmp_path)
    report = inspect_configuration(ibc, jts)
    assert report["status"] == "needs_hardening"
    assert report["required_changes"] == ["set AcceptIncomingConnectionAction=reject"]
    assert report["localhost_trusted"] is True
    assert report["additional_trusted_ips"] == []


def test_apply_sets_reject_without_touching_credentials(tmp_path) -> None:
    ibc, jts = _write_configs(tmp_path)
    if os.name != "nt":
        ibc.chmod(0o600)
    result = apply_configuration(ibc, jts)
    assert result["before"]["status"] == "needs_hardening"
    assert result["after"]["status"] == "hardened"
    assert result["changed_files"] == [str(ibc)]
    text = ibc.read_text(encoding="utf-8")
    assert "AcceptIncomingConnectionAction=reject\n" in text
    assert "IbLoginId=paper-user\n" in text
    assert "IbPassword=paper-secret\n" in text
    if os.name != "nt":
        assert stat.S_IMODE(ibc.stat().st_mode) == 0o600


def test_apply_adds_localhost_while_preserving_explicit_extra_ips(tmp_path) -> None:
    ibc, jts = _write_configs(tmp_path, action="reject", trusted="100.64.1.10")
    result = apply_configuration(ibc, jts)
    assert result["after"]["status"] == "hardened"
    assert "TrustedIPs=100.64.1.10,127.0.0.1" in jts.read_text(encoding="utf-8")
    assert result["after"]["additional_trusted_ips"] == ["100.64.1.10"]


def test_apply_inserts_missing_trusted_ips_inside_ibgateway_section(tmp_path) -> None:
    ibc, jts = _write_configs(tmp_path, action="reject")
    jts.write_text("[IBGateway]\nWriteDebug=false\n\n[Logon]\nSteps=2\n", encoding="utf-8")
    result = apply_configuration(ibc, jts)
    text = jts.read_text(encoding="utf-8")
    assert text == "[IBGateway]\nWriteDebug=false\nTrustedIPs=127.0.0.1\n\n[Logon]\nSteps=2\n"
    assert result["after"]["status"] == "hardened"

def test_apply_is_idempotent(tmp_path) -> None:
    ibc, jts = _write_configs(tmp_path, action="reject")
    first = apply_configuration(ibc, jts)
    second = apply_configuration(ibc, jts)
    assert first["changed_files"] == []
    assert second["changed_files"] == []
    assert second["after"]["status"] == "hardened"


def test_missing_files_are_reported_and_execute_refuses(tmp_path) -> None:
    report = inspect_configuration(tmp_path / "missing.ini", tmp_path / "missing-jts.ini")
    assert report["status"] == "missing_files"
    try:
        apply_configuration(tmp_path / "missing.ini", tmp_path / "missing-jts.ini")
    except FileNotFoundError:
        pass
    else:
        raise AssertionError("missing files must not be created implicitly")


def test_cli_dry_run_does_not_mutate_and_writes_report(tmp_path, capsys) -> None:
    ibc, jts = _write_configs(tmp_path)
    out_dir = tmp_path / "reports"
    rc = report_main([
        "--ibc-config", str(ibc),
        "--jts-ini", str(jts),
        "--report-dir", str(out_dir),
    ])
    assert rc == 0
    assert "AcceptIncomingConnectionAction=accept" in ibc.read_text(encoding="utf-8")
    payload = json.loads(capsys.readouterr().out)
    assert payload["execute"] is False
    assert payload["final"]["status"] == "needs_hardening"
    assert (out_dir / "latest.json").is_file()


def test_cli_execute_requires_hardened_final_state(tmp_path) -> None:
    ibc, jts = _write_configs(tmp_path)
    rc = report_main(["--ibc-config", str(ibc), "--jts-ini", str(jts), "--execute"])
    assert rc == 0
    assert inspect_configuration(ibc, jts)["status"] == "hardened"


def test_probe_api_connection_distinguishes_accept_and_reject(monkeypatch) -> None:
    class FakeIB:
        def __init__(self) -> None:
            self.connected = False

        def connect(self, host, port, clientId, timeout) -> None:
            if host != "127.0.0.1":
                raise ConnectionError("rejected")
            self.connected = True

        def managedAccounts(self):
            return ["DUR235447"] if self.connected else []

        def isConnected(self) -> bool:
            return self.connected

        def disconnect(self) -> None:
            self.connected = False

    monkeypatch.setitem(sys.modules, "ib_insync", types.SimpleNamespace(IB=FakeIB))
    local = probe_api_connection("127.0.0.1", 4002, 68, 1)
    remote = probe_api_connection("100.89.255.114", 4002, 69, 1)
    assert local["connected"] is True
    assert local["managed_account_count"] == 1
    assert remote["connected"] is False
    assert remote["error_type"] == "ConnectionError"


def test_open_order_probe_reports_order_details_and_uses_all_clients(monkeypatch) -> None:
    from types import SimpleNamespace

    from scripts.check_ibkr_open_orders import probe_open_orders

    row = SimpleNamespace(
        order=SimpleNamespace(orderId=123, account="DUR235447", action="BUY", totalQuantity=4),
        contract=SimpleNamespace(symbol="AAPL"),
        orderStatus=SimpleNamespace(remaining=4, status="Submitted"),
    )
    connect_kwargs = {}

    class FakeIB:
        def connect(self, host, port, clientId, timeout, readonly) -> None:
            connect_kwargs.update({
                "host": host,
                "port": port,
                "clientId": clientId,
                "timeout": timeout,
                "readonly": readonly,
            })

        def reqAllOpenOrders(self):
            return [row]

        def disconnect(self) -> None:
            pass

    monkeypatch.setitem(sys.modules, "ib_insync", types.SimpleNamespace(IB=FakeIB))
    result = probe_open_orders("127.0.0.1", 4002, 1, 12)
    assert connect_kwargs == {
        "host": "127.0.0.1",
        "port": 4002,
        "clientId": 1,
        "timeout": 12,
        "readonly": True,
    }
    assert result["connected"] is True
    assert result["open_order_count"] == 1
    assert result["open_orders"][0]["order_id"] == "123"
    assert result["open_orders"][0]["symbol"] == "AAPL"
    assert result["open_orders"][0]["status"] == "Submitted"


def test_open_order_probe_distinguishes_clean_orders_and_connection_failure(monkeypatch) -> None:
    from scripts.check_ibkr_open_orders import probe_open_orders

    class CleanIB:
        def connect(self, *args, **kwargs) -> None:
            pass

        def reqAllOpenOrders(self):
            return []

        def disconnect(self) -> None:
            pass

    monkeypatch.setitem(sys.modules, "ib_insync", types.SimpleNamespace(IB=CleanIB))
    clean = probe_open_orders("127.0.0.1", 4002, 1, 1)
    assert clean["connected"] is True
    assert clean["open_order_count"] == 0
    assert "error_type" not in clean

    class FailingIB:
        def connect(self, *args, **kwargs) -> None:
            raise ConnectionError("no gateway")

        def disconnect(self) -> None:
            pass

    monkeypatch.setitem(sys.modules, "ib_insync", types.SimpleNamespace(IB=FailingIB))
    failed = probe_open_orders("127.0.0.1", 4002, 1, 1)
    assert failed["connected"] is False
    assert failed["error_type"] == "ConnectionError"
    assert failed["error_stage"] == "connect"
