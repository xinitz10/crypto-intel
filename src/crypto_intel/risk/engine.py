"""Risk engine v1 (F2.09): the only gate between a TargetPosition and an order.

Every check is a small pure function returning ``RiskCheckResult``. The engine:

* always approves a target that **reduces** the position (risk never blocks getting
  smaller: fail closed means less exposure, never more);
* for a target that **increases** the position, runs every check; a hard failure vetoes,
  a size limit (per-asset cap) trims the quantity instead;
* never approves more than the target asked for.

Checks (SPEC §11, configs/base.yaml):

* pair tradable and the order above the exchange minimum value;
* stop (invalidation) present and below the price;
* round-trip cost / money at risk <= ``custo_maximo_por_trade_em_R`` (0.20);
* position value <= ``max_asset_fraction`` of the sleeve (trims);
* daily loss: the sleeve lost ``perda_maxima_diaria`` (1%) since the day began -> no new risk;
* total drawdown of the scoped sleeves (medium + short) >= ``drawdown_maximo_total``
  (15%) -> no new risk anywhere in that scope.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from crypto_intel.core.config import ProjectConfig
from crypto_intel.core.costs import CostModel, cost_to_risk
from crypto_intel.core.events import RiskCheckResult, RiskDecision, SleeveId, TargetPosition
from crypto_intel.core.symbol_rules import SymbolRules, floor_to_step

ZERO = Decimal(0)


@dataclass(frozen=True)
class RiskLimits:
    max_cost_to_risk: Decimal
    daily_loss: Decimal
    max_drawdown: Decimal
    drawdown_scope: frozenset[SleeveId]
    max_asset_fraction: Decimal

    @classmethod
    def from_project(
        cls, project: ProjectConfig, *, max_asset_fraction: Decimal | None = None
    ) -> RiskLimits:
        """Limits from the config; ``max_asset_fraction`` overrides the cap (simulations only)."""
        cap = project.capital
        if max_asset_fraction is None:
            max_asset_fraction = Decimal(str(cap.maximo_por_ativo_na_subcarteira))
        return cls(
            max_cost_to_risk=Decimal(str(cap.custo_maximo_por_trade_em_R)),
            daily_loss=Decimal(str(cap.perda_maxima_diaria)),
            max_drawdown=Decimal(str(cap.drawdown_maximo_total)),
            drawdown_scope=frozenset(SleeveId[s.name] for s in cap.drawdown_maximo_total_escopo),
            max_asset_fraction=max_asset_fraction,
        )


@dataclass(frozen=True)
class RiskState:
    """What the engine knows at decision time (all in USDT)."""

    price: Decimal
    current_qty: Decimal
    sleeve_equity: Decimal
    sleeve_equity_day_start: Decimal
    scope_equity: Decimal  # equity of the sleeves in the drawdown scope, now
    scope_peak_equity: Decimal  # highest value it ever had


def _ok(name: str, detail: str = "") -> RiskCheckResult:
    return RiskCheckResult(name=name, passed=True, detail=detail)


def _fail(name: str, detail: str) -> RiskCheckResult:
    return RiskCheckResult(name=name, passed=False, detail=detail)


def check_pair(rules: SymbolRules | None, notional: Decimal) -> RiskCheckResult:
    if rules is None:
        return _fail("pair", "sem regras do par (exchangeInfo)")
    if not rules.tradable:
        return _fail("pair", f"par não negociável ({rules.status})")
    if notional < rules.min_notional:
        return _fail("pair", f"ordem de {notional:.2f} abaixo do mínimo {rules.min_notional:g}")
    return _ok("pair")


def check_stop(target: TargetPosition, price: Decimal) -> RiskCheckResult:
    if target.stop_price is None:
        return _fail("stop", "sem nível de invalidação (stop)")
    if target.stop_price >= price:
        return _fail("stop", f"stop {target.stop_price} não está abaixo do preço {price}")
    return _ok("stop")


def check_cost(cost: Decimal, at_risk: Decimal, limit: Decimal) -> RiskCheckResult:
    ratio = cost_to_risk(cost, at_risk)
    detail = f"custo/risco {ratio:.2f} (limite {limit})"
    return _ok("cost_to_risk", detail) if ratio <= limit else _fail("cost_to_risk", detail)


def check_daily_loss(state: RiskState, limit: Decimal) -> RiskCheckResult:
    start = state.sleeve_equity_day_start
    loss = (start - state.sleeve_equity) / start if start > ZERO else ZERO
    detail = f"perda no dia {loss * 100:.2f}% (limite {limit * 100:.2f}%)"
    return _fail("daily_loss", detail) if loss >= limit else _ok("daily_loss", detail)


def check_drawdown(state: RiskState, limit: Decimal) -> RiskCheckResult:
    peak = state.scope_peak_equity
    dd = (peak - state.scope_equity) / peak if peak > ZERO else ZERO
    detail = f"queda desde o pico {dd * 100:.2f}% (limite {limit * 100:.2f}%)"
    return _fail("drawdown", detail) if dd >= limit else _ok("drawdown", detail)


class RiskEngine:
    def __init__(self, limits: RiskLimits, costs: CostModel) -> None:
        self.limits = limits
        self.costs = costs

    def evaluate(
        self, target: TargetPosition, state: RiskState, rules: SymbolRules | None
    ) -> RiskDecision:
        if target.target_qty <= state.current_qty:
            reduce = _ok("reduce", "reduzir é sempre permitido")
            return self._decide(target, target.target_qty, [reduce])
        if state.price <= ZERO:
            return self._decide(target, None, [_fail("price", "preço desconhecido")])

        checks: list[RiskCheckResult] = []
        qty = target.target_qty
        cap_value = self.limits.max_asset_fraction * state.sleeve_equity
        if qty * state.price > cap_value:
            step = rules.step_size if rules else ZERO
            qty = max(state.current_qty, floor_to_step(cap_value / state.price, step))
            checks.append(_ok("max_asset", f"reduzido ao teto de {cap_value:.2f} USDT"))
        else:
            checks.append(_ok("max_asset"))
        added = qty - state.current_qty
        checks.append(check_pair(rules, added * state.price) if added > ZERO else _ok("pair"))
        stop = check_stop(target, state.price)
        checks.append(stop)
        if stop.passed and target.stop_price is not None and added > ZERO:
            at_risk = qty * (state.price - target.stop_price)
            symbol = target.instrument.split(":", 1)[-1]
            cost = self.costs.round_trip(symbol, added * state.price).total
            checks.append(check_cost(cost, at_risk, self.limits.max_cost_to_risk))
        checks.append(check_daily_loss(state, self.limits.daily_loss))
        if target.sleeve in self.limits.drawdown_scope:
            checks.append(check_drawdown(state, self.limits.max_drawdown))
        if added <= ZERO:
            # the cap leaves no room to grow: keep what we have
            return self._decide(target, state.current_qty, checks)
        failed = [c for c in checks if not c.passed]
        return self._decide(target, None if failed else qty, checks)

    @staticmethod
    def _decide(
        target: TargetPosition, qty: Decimal | None, checks: list[RiskCheckResult]
    ) -> RiskDecision:
        return RiskDecision(
            event_id=f"risk:{target.event_id}",
            event_time=target.available_time,
            available_time=target.available_time,
            correlation_id=target.correlation_id,
            causation_id=target.event_id,
            target_id=target.event_id,
            approved=qty is not None,
            adjusted_qty=qty,
            checks=tuple(checks),
        )
