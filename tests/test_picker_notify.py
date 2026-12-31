from app.picker.notify import (
    build_crash_email_body,
    build_failure_email_body,
    build_success_email_body,
    build_success_email_subject,
)
from app.picker.rank import SelectedSymbol
from app.picker.sp500 import Sp500Constituent


def test_success_email_contains_tickers_and_deltas() -> None:
    body = build_success_email_body(
        run_id="r1",
        as_of="2026-10-11",
        opt_window="2026-09-04..2026-09-10",
        score_window="2026-09-11..2026-10-11",
        selected=[
            SelectedSymbol("AAPL", 0.1, 0.2, 0.02, 0.03, 0.05, compounded_return=0.3, profitable_months=5),
            SelectedSymbol("MSFT", 0.05, 0.1, 0.01, 0.02, 0.04, compounded_return=0.15, profitable_months=4),
        ],
        active_symbols=["MSFT", "SMH"],
        skipped=[("BAD", "ConnectionError")],
        failure_pct=0.01,
        apply_after="2026-10-13T13:30:00+00:00",
        profiles={
            "AAPL": Sp500Constituent("AAPL", "Apple Inc.", "Information Technology"),
            "MSFT": Sp500Constituent("MSFT", "Microsoft", "Information Technology"),
        },
    )
    assert "AAPL" in body and "MSFT" in body
    assert "Apple Inc. · Information Technology" in body
    assert "Microsoft · Information Technology" in body
    assert "Adding:   AAPL" in body
    assert "Dropping: SMH" in body
    assert "Keeping:  MSFT" in body
    assert "Monday open" in body
    assert "six-month +30.0%" in body
    assert "positive months 5/6" in body
    assert "latest +20.0%" in body
    assert "edge +10.0%, diagnostic" in body
    assert "not a selection gate" in body
    assert "What happens next" in body
    assert "edge=" not in body  # no raw jargon decimals


def test_success_email_subject_lists_symbols() -> None:
    selected = [
        SelectedSymbol("P", 0.05, 0.28, 0.02, 0.03, 0.1),
        SelectedSymbol("FICO", 0.04, 0.2, 0.02, 0.03, 0.1),
    ]
    assert build_success_email_subject(selected) == "[PICKER] Mon apply: P, FICO"
    assert "DRY RUN" in build_success_email_subject(selected, dry_run=True)


def test_failure_email_keep_previous() -> None:
    body = build_failure_email_body(
        run_id="r2",
        as_of="2026-10-11",
        skipped=[("X", "fail")],
        failure_pct=0.31,
        total_symbols=100,
    )
    assert "FAILED" in body
    assert "NOT overwritten" in body
    assert "What this means" in body


def test_crash_email_mentions_retries() -> None:
    body = build_crash_email_body(error="TimeoutError()", attempts=3)
    assert "retries exhausted" in body
    assert "TimeoutError()" in body
    assert "PICKER_FORCE=1" in body


def test_account_event_email_includes_alias_and_account_id(tmp_path):
    from app.accounts import AccountRegistry, BotAccount
    from app.picker.notify import send_account_event_email

    AccountRegistry(tmp_path / "bot_accounts.json").save({
        "U1234567": BotAccount("U1234567", "TFSA Bot", 1000, "manual", "ready")
    })
    sent = []
    assert send_account_event_email(
        tmp_path, "U1234567", "Manual stock list queued", "Stocks: AAA",
        sender=lambda subject, body: sent.append((subject, body)) or True,
    )
    assert "TFSA Bot (U1234567)" in sent[0][0]
    assert "Account: TFSA Bot (U1234567)" in sent[0][1]


def test_immediate_apply_email_is_limited_to_manual_user_actions():
    from app.picker.notify import manual_pending_apply_requires_email

    assert manual_pending_apply_requires_email("confirmed manual list")
    assert manual_pending_apply_requires_email("temporary manual settings")
    assert not manual_pending_apply_requires_email("weekend ranking")
    assert not manual_pending_apply_requires_email("manual settings refresh")
    assert not manual_pending_apply_requires_email("user confirmed Use this picker list")
