from app.live.account_runner import run_account, run_accounts


def test_account_runner_keeps_failure_isolated():
    results = run_accounts(
        {
            "U1": lambda: "ok",
            "U2": lambda: (_ for _ in ()).throw(RuntimeError("gateway unavailable")),
        }
    )
    assert results["U1"].ok is True and results["U1"].value == "ok"
    assert results["U2"].ok is False
    assert results["U2"].error == "RuntimeError: gateway unavailable"


def test_account_runner_requires_account_id():
    try:
        run_account("", lambda: None)
    except ValueError as exc:
        assert "account_id" in str(exc)
    else:
        raise AssertionError("missing account ID was accepted")
