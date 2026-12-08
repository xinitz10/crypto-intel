from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from crypto_intel.core.config import ProjectConfig, Sleeve, config_hash, load_config


def _raw(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def test_base_config_is_valid(base_config_path: Path) -> None:
    cfg = load_config(base_config_path)
    assert cfg.capital.capital_inicial_alocado == Decimal(10000)
    assert cfg.mercado.alavancagem_maxima == Decimal(1)
    assert cfg.ia.habilitada is False
    assert cfg.capital.drawdown_maximo_total_escopo == (Sleeve.MEDIUM, Sleeve.SHORT)


def test_money_values_are_decimal_not_float(base_config_path: Path) -> None:
    cfg = load_config(base_config_path)
    assert isinstance(cfg.capital.risco_maximo_por_trade, Decimal)
    assert cfg.capital.risco_maximo_por_trade == Decimal("0.0025")


def test_config_hash_is_stable(base_config_path: Path) -> None:
    h1 = config_hash(load_config(base_config_path))
    h2 = config_hash(ProjectConfig.model_validate(_raw(base_config_path)))
    assert h1 == h2
    assert len(h1) == 64


def test_config_hash_changes_with_content(base_config_path: Path) -> None:
    raw = _raw(base_config_path)
    raw["capital"]["perda_maxima_diaria"] = 0.02
    assert config_hash(ProjectConfig.model_validate(raw)) != config_hash(
        load_config(base_config_path)
    )


def test_sleeves_must_sum_to_one(base_config_path: Path) -> None:
    raw = _raw(base_config_path)
    raw["capital"]["divisao_por_horizonte"]["curto"] = 0.5
    with pytest.raises(ValidationError, match="sum to 1"):
        ProjectConfig.model_validate(raw)


def test_spot_only_forbids_leverage(base_config_path: Path) -> None:
    raw = _raw(base_config_path)
    raw["mercado"]["alavancagem_maxima"] = 3
    with pytest.raises(ValidationError, match="alavancagem"):
        ProjectConfig.model_validate(raw)


def test_unknown_keys_are_rejected(base_config_path: Path) -> None:
    raw = _raw(base_config_path)
    raw["capital"]["typo_key"] = 1
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(raw)


def test_ai_enabled_requires_budget(base_config_path: Path) -> None:
    raw = _raw(base_config_path)
    raw["ia"]["habilitada"] = True
    with pytest.raises(ValidationError, match="orcamento"):
        ProjectConfig.model_validate(raw)


def test_config_is_immutable(base_config_path: Path) -> None:
    cfg = load_config(base_config_path)
    with pytest.raises(ValidationError):
        cfg.capital.perda_maxima_diaria = Decimal("0.5")  # type: ignore[misc]


def test_cash_currency_is_usdt_and_validated(base_config_path: Path) -> None:
    assert load_config(base_config_path).capital.moeda_de_caixa == "USDT"
    raw = _raw(base_config_path)
    raw["capital"]["moeda_de_caixa"] = "DOGE"
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(raw)
