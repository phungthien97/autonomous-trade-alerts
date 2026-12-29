from app.picker_rank import _picker_client_ids


def test_picker_client_ids_never_use_worker_or_dashboard(monkeypatch):
    monkeypatch.setenv("PICKER_IB_CLIENT_ID", "7")
    monkeypatch.setenv("IB_CLIENT_ID", "1")
    ids = _picker_client_ids()
    assert ids[0] == 7
    assert 1 not in ids
    assert 9 not in ids
