import pandas as pd

from app.data import download_daily_actions, download_half_hourly, download_hourly


def test_download_hourly_excludes_extended_hours(monkeypatch):
    captured = {}

    def fake_download(symbol, **kwargs):
        captured.update(kwargs)
        return pd.DataFrame(
            {
                "Datetime": [pd.Timestamp("2026-12-29 14:30:00+00:00")],
                "Open": [1.0],
                "High": [1.0],
                "Low": [1.0],
                "Close": [1.0],
                "Adj Close": [1.0],
                "Volume": [100],
            }
        ).set_index("Datetime")

    monkeypatch.setattr("app.data.yf.download", fake_download)
    frame = download_hourly("AAA", "2026-12-29", "2026-12-30")
    assert captured["prepost"] is False
    assert captured["interval"] == "60m"
    assert list(frame["Close"]) == [1.0]


def test_download_half_hourly_requests_30m_bars(monkeypatch):
    captured = {}

    def fake_download(symbol, **kwargs):
        captured.update(kwargs)
        return pd.DataFrame(
            {
                "Datetime": [pd.Timestamp("2026-12-29 14:30:00+00:00")],
                "Open": [1.0],
                "High": [1.0],
                "Low": [1.0],
                "Close": [1.0],
                "Adj Close": [1.0],
                "Volume": [100],
            }
        ).set_index("Datetime")

    monkeypatch.setattr("app.data.yf.download", fake_download)
    frame = download_half_hourly("AAA", "2026-12-29", "2026-12-30")
    assert captured["prepost"] is False
    assert captured["interval"] == "30m"
    assert list(frame["Close"]) == [1.0]


def test_download_daily_actions_requests_and_normalizes_action_columns(monkeypatch):
    captured = {}

    def fake_download(symbol, **kwargs):
        captured.update(kwargs)
        return pd.DataFrame(
            {
                "Date": [pd.Timestamp("2027-01-05")],
                "Close": [100.0],
                "Adj Close": [99.0],
                "Dividends": [1.5],
                "Stock Splits": [0.0],
            }
        ).set_index("Date")

    monkeypatch.setattr("app.data.yf.download", fake_download)
    frame = download_daily_actions("AAA", "2027-01-01", "2027-01-31")
    assert captured["actions"] is True
    assert captured["interval"] == "1d"
    assert frame.loc[0, "Dividends"] == 1.5
    assert str(frame.loc[0, "Date"]) == "2027-01-05"
