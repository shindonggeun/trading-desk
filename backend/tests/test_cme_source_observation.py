"""#653: return the freshest available delayed CME observation without changing the chart's base bar."""

import pytest

from desk import live_bars as lb
from tests.test_api import OWNER, PASSWORD
from tests.test_estimate import _client, _estimator
from tests.test_live_bars import Estimator, FuturesPrices, _bar, _et, _iso, _session


@pytest.mark.parametrize(
    ("minute_time", "expected_price", "expected_time", "expected_delay"),
    [
        pytest.param("11:56:00", 25865, "11:56:00", 613, id="newer-minute"),
        pytest.param("11:55:00", 25865, "11:55:00", 673, id="same-minute"),
        pytest.param("11:54:00", 25840, "11:55:00", 673, id="stalled-minute"),
    ],
)
def test_cme_chart_price_uses_the_freshest_timestamp_at_0206_kst(
    db_url, monkeypatch, minute_time, expected_price, expected_time, expected_delay,
):
    now = _et("2026-11-30T12:06:13")
    actual = _bar(_et("2026-11-30T11:55:00"), o=25835, h=25846, lo=25830, c=25840)
    minute = _bar(_et(f"2026-11-30T{minute_time}"), o=25861, h=25867, lo=25860, c=25865)
    prices = FuturesPrices(**{"1m": [minute], "5m": [actual]})
    estimator = Estimator("open", price=25927)
    chart = lb.LiveBars(prices, estimator, _session("closed"), now=lambda: now)
    monkeypatch.setattr(lb, "LiveBars", lambda *_args, **_kwargs: chart)
    backing_estimator, _ = _estimator(now)

    with _client(db_url, backing_estimator) as client:
        login = client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        assert login.status_code == 204
        response = client.get("/api/candles/live", params={"ticker": "NQ=F", "interval": "5m"})

    assert response.status_code == 200
    row = response.json()
    assert (row["source"], row["series_source"], row["session"], row["live"], row["estimated"]) == (
        "yahoo", "yahoo", "regular", False, False,
    )
    assert row["state"] == "updated" and row["bar"] == actual
    assert row["price"] == expected_price
    assert row["price_at"] == _iso(_et(f"2026-11-30T{expected_time}"))
    assert row["delay_sec"] == expected_delay
    assert prices.asked == [("NQ=F", "5m", lb.BASE_COUNT), ("NQ=F", "1m", lb.BASE_COUNT)]
    assert prices.quoted == 0 and estimator.asked == []
