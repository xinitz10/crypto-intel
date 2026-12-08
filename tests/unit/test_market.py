from datetime import timedelta

from crypto_intel.core.market import BarInterval, instrument_id


def test_interval_durations() -> None:
    assert BarInterval.M5.duration == timedelta(minutes=5)
    assert BarInterval.H4.duration == timedelta(hours=4)
    assert BarInterval.D1.duration == timedelta(days=1)


def test_instrument_id_is_canonical() -> None:
    assert instrument_id("binance", "btcusdt") == "BINANCE:BTCUSDT"
