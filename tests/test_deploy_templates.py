from pathlib import Path


def test_gateway_templates_exist() -> None:
    root = Path(__file__).resolve().parents[1] / "deploy" / "ibgateway"
    for name in ("README.md", "ibgateway.service", "live-worker.service", "live-worker.timer", "live-audit.logrotate"):
        assert (root / name).is_file()


def test_monday_summary_has_only_the_nine_am_attempt() -> None:
    root = Path(__file__).resolve().parents[1] / "deploy" / "ibgateway"
    timer = (root / "picker-summary.timer").read_text(encoding="utf-8")
    schedules = [line for line in timer.splitlines() if line.startswith("OnCalendar=")]
    assert schedules == ["OnCalendar=Mon *-*-* 09:00:00 America/New_York"]
