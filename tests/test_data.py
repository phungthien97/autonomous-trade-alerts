import pandas as pd

from app.data import download_hourly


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
