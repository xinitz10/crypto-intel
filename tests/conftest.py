from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from crypto_intel.data.connectors.binance_vision import BinanceVisionClient

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = REPO_ROOT / "tests" / "fixtures"


@pytest.fixture
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture
def base_config_path(repo_root: Path) -> Path:
    return repo_root / "configs" / "base.yaml"


@pytest.fixture
def vision_fixtures() -> Path:
    return FIXTURES / "binance_vision"


def fixture_transport(
    folder: Path, overrides: dict[str, httpx.Response] | None = None
) -> httpx.MockTransport:
    """Serve ``<folder>/<filename>`` for any data.binance.vision path ending in that filename."""
    overrides = overrides or {}

    def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        if name in overrides:
            return overrides[name]
        path = folder / name
        if path.exists():
            return httpx.Response(200, content=path.read_bytes())
        return httpx.Response(404)

    return httpx.MockTransport(handler)


@pytest.fixture
def make_vision_client(
    vision_fixtures: Path,
) -> Callable[..., BinanceVisionClient]:
    def _make(overrides: dict[str, httpx.Response] | None = None) -> BinanceVisionClient:
        transport = fixture_transport(vision_fixtures, overrides)
        return BinanceVisionClient(
            client=httpx.Client(transport=transport),
            base_url="https://data.binance.vision",
            backoff_seconds=0,
        )

    return _make
