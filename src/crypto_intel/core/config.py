"""Project configuration (SPEC section 0), validated by pydantic.

Configuration files are YAML in ``configs/``. Every report carries ``config_hash``.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

Fraction = Annotated[Decimal, Field(ge=Decimal(0), le=Decimal(1))]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Experience(StrEnum):
    BEGINNER = "iniciante"
    INTERMEDIATE = "intermediario"
    ADVANCED = "avancado"


class AutomationLevel(StrEnum):
    ALERTS = "alertas"
    SEMI_AUTOMATIC = "semi_automatico"
    AUTOMATIC = "automatico"


class Instrument(StrEnum):
    SPOT = "spot"
    PERPETUALS = "perpetuos"
    DATED_FUTURES = "futuros_datados"
    OPTIONS = "opcoes"


class Sleeve(StrEnum):
    LONG = "longo"
    MEDIUM = "medio"
    SHORT = "curto"


class ProfileConfig(_Frozen):
    experiencia_programacao: Experience
    experiencia_mercado: Experience
    tempo_diario_para_acompanhar: str


class SleeveSplit(_Frozen):
    longo: Fraction
    medio: Fraction
    curto: Fraction

    @model_validator(mode="after")
    def _sums_to_one(self) -> Self:
        total = self.longo + self.medio + self.curto
        if total != Decimal(1):
            raise ValueError(f"divisao_por_horizonte must sum to 1, got {total}")
        return self


class CapitalConfig(_Frozen):
    moeda_base: str = Field(pattern="^(BRL|USD)$")
    moeda_de_caixa: str = Field(pattern="^(USDT|USDC|BRL)$")  # DECISIONS_LOG #1
    capital_inicial_alocado: Annotated[Decimal, Field(gt=Decimal(0))]
    divisao_por_horizonte: SleeveSplit
    drawdown_maximo_total: Fraction
    drawdown_maximo_total_escopo: tuple[Sleeve, ...] = (Sleeve.MEDIUM, Sleeve.SHORT)
    perda_maxima_diaria: Fraction
    risco_maximo_por_trade: Fraction
    custo_maximo_por_trade_em_R: Fraction  # noqa: N815 - mirrors SPEC key
    maximo_por_ativo_na_subcarteira: Fraction  # DECISIONS_LOG #13


class MarketConfig(_Frozen):
    exchanges_para_operar: tuple[str, ...]
    instrumentos: tuple[Instrument, ...]
    alavancagem_maxima: Annotated[Decimal, Field(ge=Decimal(1))]
    universo_maximo_ativos: Annotated[int, Field(gt=0, le=100)]

    @model_validator(mode="after")
    def _spot_means_no_leverage(self) -> Self:
        if self.instrumentos == (Instrument.SPOT,) and self.alavancagem_maxima != Decimal(1):
            raise ValueError("spot-only configuration requires alavancagem_maxima == 1")
        return self


class AutomationConfig(_Frozen):
    longo: AutomationLevel
    medio: AutomationLevel
    curto: AutomationLevel


class DataConfig(_Frozen):
    orcamento_mensal_apis_usd: Annotated[Decimal, Field(ge=Decimal(0))]


class AIConfig(_Frozen):
    habilitada: bool
    modelo_llm_principal: str
    modelo_llm_classificacao_em_massa: str
    orcamento_mensal_llm_usd: Annotated[Decimal, Field(ge=Decimal(0))]


class InfraConfig(_Frozen):
    desenvolvimento: str
    producao_24x7: str
    fuso_exibicao: str


class TaxConfig(_Frozen):
    jurisdicao: str
    alerta_vendas_mensais_brl: Annotated[Decimal, Field(ge=Decimal(0))] = Decimal(35000)
    alerta_vendas_limiares: tuple[Fraction, ...] = (Decimal("0.7"), Decimal("0.9"))


class RiskConfig(_Frozen):
    """Limits of the full risk engine (F4.01, SPEC §11). Approved by Fellipe on 2026-12-14
    (DECISIONS_LOG #14); any change needs a new recorded approval."""

    # per order (pre-trade)
    ordem_valor_maximo_fracao_subcarteira: Fraction = Decimal("0.25")  # fat-finger
    ordem_desvio_maximo_preco: Fraction = Decimal("0.02")  # price vs mid of the book
    ordens_maximas_por_minuto: Annotated[int, Field(gt=0)] = 10
    # per trade
    estrategias_com_preco_medio: tuple[str, ...] = ("L2",)  # may buy more below entry (DCA)
    # per strategy
    estrategia_alocacao_maxima: Fraction = Decimal(1)  # fraction of the sleeve
    estrategia_drawdown_maximo: Fraction = Decimal("0.10")  # reached -> paused for review
    estrategia_perdas_consecutivas: Annotated[int, Field(gt=0)] = 5  # -> temporary pause
    estrategia_pausa_horas: Annotated[int, Field(gt=0)] = 24
    # counterparty
    depeg_maximo_stablecoin: Fraction = Decimal("0.02")  # |USDT - 1 USD| above this -> no new risk


class AutoKillConfig(_Frozen):
    """Thresholds of the automatic kill-switch triggers (SPEC §11). They only stop the robot
    (block new orders or cancel open ones); none of them loosens a risk limit."""

    dados_atraso_maximo_segundos: Annotated[int, Field(gt=0)] = 180  # data older -> block new
    exchange_erros_seguidos: Annotated[int, Field(gt=0)] = 5  # consecutive errors -> block new
    relogio_desvio_maximo_ms: Annotated[int, Field(gt=0)] = 1000  # |local - exchange| -> block
    slippage_maximo: Fraction = Decimal("0.01")  # fill worse than decision price -> block new


class LanguageConfig(_Frozen):
    comunicacao_docs_relatorios: str
    codigo_e_identificadores: str


class ProjectConfig(_Frozen):
    """Root configuration. Mirrors SPEC section 0 plus decisions in DECISIONS_LOG.md."""

    perfil: ProfileConfig
    capital: CapitalConfig
    mercado: MarketConfig
    automacao_alvo: AutomationConfig
    dados: DataConfig
    ia: AIConfig
    infraestrutura: InfraConfig
    fiscal: TaxConfig
    idioma: LanguageConfig
    risco: RiskConfig = RiskConfig()
    kill_switch_automatico: AutoKillConfig = AutoKillConfig()

    @model_validator(mode="after")
    def _ai_budget_consistent(self) -> Self:
        if self.ia.habilitada and self.ia.orcamento_mensal_llm_usd == Decimal(0):
            raise ValueError("ia.habilitada requires orcamento_mensal_llm_usd > 0")
        return self


def _canonical(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)


def load_config(path: Path) -> ProjectConfig:
    """Load and validate a YAML config file."""
    with path.open(encoding="utf-8") as fh:
        raw: Any = yaml.safe_load(fh)
    return ProjectConfig.model_validate(raw)


def config_hash(config: ProjectConfig) -> str:
    """Stable SHA-256 of the validated configuration (independent of YAML formatting)."""
    payload = _canonical(config.model_dump(mode="json"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
