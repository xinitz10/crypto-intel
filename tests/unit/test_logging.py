import json

import pytest

from crypto_intel.core.logging import bind_correlation_id, configure_logging, get_logger


def test_logs_are_json_with_correlation_id(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging()
    cid = bind_correlation_id(strategy_id="m1")
    get_logger("test").info("signal_emitted", instrument="BINANCE:BTCUSDT")
    line = capsys.readouterr().out.strip().splitlines()[-1]
    record = json.loads(line)
    assert record["event"] == "signal_emitted"
    assert record["correlation_id"] == cid
    assert record["strategy_id"] == "m1"
    assert record["level"] == "info"
    assert record["timestamp"].endswith("Z")
