"""Risk engine (F2.09 v1, F4.01 complete): the only gate between a TargetPosition and an order.

Every check is a small pure function returning ``RiskCheckResult``. The engine:

* always approves a target that **reduces** the position (risk never blocks getting
  smaller: fail closed means less exposure, never more), even with the kill switch on;
* for a target that **increases** the position, runs every check; a hard failure vetoes,
  a size limit trims the quantity instead;
* never approves more than the target asked for.

Checks, by level (SPEC §11, configs/base.yaml ``capital`` and ``risco``):

* **kill switch**: level ``BLOCK_NEW`` or above -> no new risk;
* **order (pre-trade)**: pair tradable, order value between the exchange minimum and
  maximum; fat-finger (requested order above ``ordem_valor_maximo_fracao_subcarteira`` of
  the sleeve -> veto, not trim: a size that big is a bug); price more than
  ``ordem_desvio_maximo_preco`` away from the mid of the book; enough cash; at most
  ``ordens_maximas_por_minuto``; no second order while one is open for the same pair;
* **trade**: stop (invalidation) present and below the price; money at risk at most
  ``risco_maximo_por_trade`` of the sleeve (trims); round-trip cost / money at risk <=
  ``custo_maximo_por_trade_em_R``; no buying more below the average entry price
  (averaging down), except strategies in ``estrategias_com_preco_medio`` (the DCA L2);
* **strategy**: paused by a person; drawdown since its peak >= ``estrategia_drawdown_maximo``
  (paused until review); ``estrategia_perdas_consecutivas`` losses in a row -> pause of
  ``estrategia_pausa_horas``; value held by the strategy <= ``estrategia_alocacao_maxima``
  of the sleeve (trims);
* **portfolio**: position value <= ``maximo_por_ativo_na_subcarteira`` of the sleeve (trims);
  gross exposure of the sleeve <= ``alavancagem_maxima`` x its equity (spot: 1x); daily loss
  of the sleeve >= ``perda_maxima_diaria``; total drawdown of the scoped sleeves (medium +
  short) >= ``drawdown_maximo_total`` -> no new risk anywhere in that scope;
* **counterparty**: exchange flagged unhealthy; cash stablecoin away from 1 USD by more
  than ``depeg_maximo_stablecoin``.

The state fields added in F4.01 are optional: a backtest that does not track them skips
those checks. Paper and live build the engine with ``strict=True``: a missing field is
then a veto (fail closed), never a skipped check.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from crypto_intel.core.config import ProjectConfig
from crypto_intel.core.costs import CostModel, cost_to_risk
from crypto_intel.core.events import RiskCheckResult, RiskDecision, SleeveId, TargetPosition
from crypto_intel.core.symbol_rules import SymbolRules, floor_to_step
from crypto_intel.risk.kill_switch import KillLevel

ZERO = Decimal(0)
ONE = Decimal(1)


@dataclass(frozen=True)
class RiskLimits:
    max_cost_to_risk: Decimal
    daily_loss: Decimal
    max_drawdown: Decimal
    drawdown_scope: frozenset[SleeveId]
    max_asset_fraction: Decimal
    # F4.01 (None = limit not configured, check skipped)
    max_trade_risk: Decimal | None = None
    max_order_fraction: Decimal | None = None
    max_price_deviation: Decimal | None = None
    max_orders_per_minute: int | None = None
    averaging_allowed: frozenset[str] = frozenset()
    strategy_max_allocation: Decimal | None = None
    strategy_max_drawdown: Decimal | None = None
    strategy_max_losses: int | None = None
    strategy_pause: timedelta = timedelta(hours=24)
    max_gross_exposure: Decimal = ONE
    max_depeg: Decimal | None = None

    @classmethod
    def from_project(
        cls,
        project: ProjectConfig,
        *,
        max_asset_fraction: Decimal | None = None,
        max_trade_risk: Decimal | None = None,
    ) -> RiskLimits:
        """Limits from the config. The keyword overrides are for simulations only."""
        cap = project.capital
        risk = project.risco
        if max_asset_fraction is None:
            max_asset_fraction = Decimal(str(cap.maximo_por_ativo_na_subcarteira))
        if max_trade_risk is None:
            max_trade_risk = Decimal(str(cap.risco_maximo_por_trade))
        return cls(
            max_cost_to_risk=Decimal(str(cap.custo_maximo_por_trade_em_R)),
            daily_loss=Decimal(str(cap.perda_maxima_diaria)),
            max_drawdown=Decimal(str(cap.drawdown_maximo_total)),
            drawdown_scope=frozenset(SleeveId[s.name] for s in cap.drawdown_maximo_total_escopo),
            max_asset_fraction=max_asset_fraction,
            max_trade_risk=max_trade_risk,
            # a fat-finger limit below the asset cap would veto every normal full position
            max_order_fraction=max(risk.ordem_valor_maximo_fracao_subcarteira, max_asset_fraction),
            max_price_deviation=risk.ordem_desvio_maximo_preco,
            max_orders_per_minute=risk.ordens_maximas_por_minuto,
            averaging_allowed=frozenset(risk.estrategias_com_preco_medio),
            strategy_max_allocation=risk.estrategia_alocacao_maxima,
            strategy_max_drawdown=risk.estrategia_drawdown_maximo,
            strategy_max_losses=risk.estrategia_perdas_consecutivas,
            strategy_pause=timedelta(hours=risk.estrategia_pausa_horas),
            max_gross_exposure=Decimal(str(project.mercado.alavancagem_maxima)),
            max_depeg=risk.depeg_maximo_stablecoin,
        )


@dataclass(frozen=True)
class StrategyRiskState:
    """What the engine knows about the strategy behind the target (all in USDT)."""

    equity: Decimal  # P&L-adjusted capital of the strategy now
    peak_equity: Decimal
    consecutive_losses: int = 0
    last_loss_time: datetime | None = None
    held_value: Decimal = ZERO  # value of the strategy's positions in *other* pairs
    paused: bool = False  # paused by a person (or after a drawdown) until review


@dataclass(frozen=True)
class RiskState:
    """What the engine knows at decision time (all in USDT)."""

    price: Decimal
    current_qty: Decimal
    sleeve_equity: Decimal
    sleeve_equity_day_start: Decimal
    scope_equity: Decimal  # equity of the sleeves in the drawdown scope, now
    scope_peak_equity: Decimal  # highest value it ever had
    # F4.01 (None = not tracked by this caller)
    kill_level: KillLevel = KillLevel.NORMAL
    mid_price: Decimal | None = None  # mid of the order book
    available_cash: Decimal | None = None  # free cash of the sleeve
    orders_last_minute: int | None = None
    has_open_order: bool | None = None  # an order is already working for this pair+sleeve
    avg_entry_price: Decimal | None = None
    sleeve_positions_value: Decimal | None = None  # all positions of the sleeve, this pair too
    strategy: StrategyRiskState | None = None
    stablecoin_usd: Decimal | None = None  # price of the cash stablecoin in USD
    exchange_healthy: bool | None = None


OPTIONAL_FIELDS = (
    "mid_price",
    "available_cash",
    "orders_last_minute",
    "has_open_order",
    "sleeve_positions_value",
    "strategy",
    "stablecoin_usd",
    "exchange_healthy",
)


def _ok(name: str, detail: str = "") -> RiskCheckResult:
    return RiskCheckResult(name=name, passed=True, detail=detail)


def _fail(name: str, detail: str) -> RiskCheckResult:
    return RiskCheckResult(name=name, passed=False, detail=detail)


def _pct(value: Decimal) -> str:
    return f"{value * 100:.2f}%"


# -- order level ------------------------------------------------------------------------


def check_pair(rules: SymbolRules | None, notional: Decimal, qty: Decimal) -> RiskCheckResult:
    if rules is None:
        return _fail("pair", "sem regras do par (exchangeInfo)")
    if not rules.tradable:
        return _fail("pair", f"par não negociável ({rules.status})")
    if notional < rules.min_notional:
        return _fail("pair", f"ordem de {notional:.2f} abaixo do mínimo {rules.min_notional:g}")
    if rules.max_notional > ZERO and notional > rules.max_notional:
        return _fail("pair", f"ordem de {notional:.2f} acima do máximo {rules.max_notional:g}")
    if rules.max_qty > ZERO and qty > rules.max_qty:
        return _fail("pair", f"quantidade {qty} acima do máximo {rules.max_qty:g}")
    return _ok("pair")


def check_fat_finger(requested: Decimal, sleeve_equity: Decimal, limit: Decimal) -> RiskCheckResult:
    cap = limit * sleeve_equity
    detail = f"pedido de {requested:.2f} USDT (limite {cap:.2f}, {_pct(limit)} da subcarteira)"
    return _fail("fat_finger", detail) if requested > cap else _ok("fat_finger", detail)


def check_price_deviation(price: Decimal, mid: Decimal, limit: Decimal) -> RiskCheckResult:
    if mid <= ZERO:
        return _fail("price_deviation", "meio do livro desconhecido")
    dev = abs(price - mid) / mid
    detail = f"preço {_pct(dev)} longe do meio do livro (limite {_pct(limit)})"
    return _fail("price_deviation", detail) if dev > limit else _ok("price_deviation", detail)


def check_cash(needed: Decimal, cash: Decimal) -> RiskCheckResult:
    detail = f"precisa de {needed:.2f} USDT, livre {cash:.2f}"
    return _fail("cash", detail) if needed > cash else _ok("cash", detail)


def check_rate(count: int, limit: int) -> RiskCheckResult:
    detail = f"{count} ordens no último minuto (limite {limit})"
    return _fail("order_rate", detail) if count >= limit else _ok("order_rate", detail)


def check_duplicate(has_open_order: bool) -> RiskCheckResult:
    if has_open_order:
        return _fail("duplicate", "já há uma ordem aberta para este par nesta subcarteira")
    return _ok("duplicate")


# -- trade level ------------------------------------------------------------------------


def check_stop(target: TargetPosition, price: Decimal) -> RiskCheckResult:
    if target.stop_price is None:
        return _fail("stop", "sem nível de invalidação (stop)")
    if target.stop_price >= price:
        return _fail("stop", f"stop {target.stop_price} não está abaixo do preço {price}")
    return _ok("stop")


def check_cost(cost: Decimal, at_risk: Decimal, limit: Decimal) -> RiskCheckResult:
    ratio = cost_to_risk(cost, at_risk)
    detail = f"{ratio:.2f} (limite {limit:.2f})"
    return _ok("cost_to_risk", detail) if ratio <= limit else _fail("cost_to_risk", detail)


def check_averaging(
    strategy_id: str, price: Decimal, avg_entry: Decimal, allowed: frozenset[str]
) -> RiskCheckResult:
    if price < avg_entry and strategy_id not in allowed:
        detail = f"comprar mais abaixo da entrada média {avg_entry} (preço médio contra a posição)"
        return _fail("averaging_down", detail)
    return _ok("averaging_down")


# -- strategy level ---------------------------------------------------------------------


def check_strategy(
    strategy: StrategyRiskState, limits: RiskLimits, now: datetime
) -> list[RiskCheckResult]:
    out: list[RiskCheckResult] = []
    if strategy.paused:
        out.append(_fail("strategy_paused", "estratégia pausada até revisão"))
    if limits.strategy_max_drawdown is not None:
        peak = strategy.peak_equity
        dd = (peak - strategy.equity) / peak if peak > ZERO else ZERO
        detail = f"queda da estratégia {_pct(dd)} (limite {_pct(limits.strategy_max_drawdown)})"
        failed = dd >= limits.strategy_max_drawdown
        out.append(_fail("strategy_drawdown", detail) if failed else _ok("strategy_drawdown"))
    if limits.strategy_max_losses is not None:
        n = strategy.consecutive_losses
        last = strategy.last_loss_time
        until = last + limits.strategy_pause if last is not None else None
        cooling = n >= limits.strategy_max_losses and (until is None or now < until)
        detail = f"{n} perdas seguidas (limite {limits.strategy_max_losses})"
        if cooling and until is not None:
            detail += f"; pausa até {until:%Y-%m-%d %H:%M} UTC"
        out.append(_fail("strategy_losses", detail) if cooling else _ok("strategy_losses", detail))
    return out


# -- portfolio level --------------------------------------------------------------------


def check_daily_loss(state: RiskState, limit: Decimal) -> RiskCheckResult:
    start = state.sleeve_equity_day_start
    loss = (start - state.sleeve_equity) / start if start > ZERO else ZERO
    detail = f"perda no dia {_pct(loss)} (limite {_pct(limit)})"
    return _fail("daily_loss", detail) if loss >= limit else _ok("daily_loss", detail)


def check_drawdown(state: RiskState, limit: Decimal) -> RiskCheckResult:
    peak = state.scope_peak_equity
    dd = (peak - state.scope_equity) / peak if peak > ZERO else ZERO
    detail = f"queda desde o pico {_pct(dd)} (limite {_pct(limit)})"
    return _fail("drawdown", detail) if dd >= limit else _ok("drawdown", detail)


def check_gross(after: Decimal, equity: Decimal, limit: Decimal) -> RiskCheckResult:
    cap = limit * equity
    detail = f"exposição {after:.2f} USDT (limite {cap:.2f})"
    return _fail("gross_exposure", detail) if after > cap else _ok("gross_exposure", detail)


# -- counterparty -----------------------------------------------------------------------


def check_exchange(healthy: bool) -> RiskCheckResult:
    return _ok("exchange_health") if healthy else _fail("exchange_health", "exchange com problema")


def check_depeg(stable_usd: Decimal, limit: Decimal) -> RiskCheckResult:
    dev = abs(stable_usd - ONE)
    detail = f"stablecoin a {stable_usd} USD ({_pct(dev)} de 1 dólar; limite {_pct(limit)})"
    return _fail("depeg", detail) if dev > limit else _ok("depeg", detail)


class RiskEngine:
    def __init__(self, limits: RiskLimits, costs: CostModel, *, strict: bool = False) -> None:
        self.limits = limits
        self.costs = costs
        self.strict = strict

    def evaluate(
        self, target: TargetPosition, state: RiskState, rules: SymbolRules | None
    ) -> RiskDecision:
        if target.target_qty <= state.current_qty:
            reduce = _ok("reduce", "reduzir é sempre permitido")
            return self._decide(target, target.target_qty, [reduce])
        if state.price <= ZERO:
            return self._decide(target, None, [_fail("price", "preço desconhecido")])

        lim = self.limits
        checks = self._gate(target, state)
        requested = (target.target_qty - state.current_qty) * state.price
        if lim.max_order_fraction is not None:
            checks.append(check_fat_finger(requested, state.sleeve_equity, lim.max_order_fraction))

        qty = self._trim(target, state, rules, checks)
        added = qty - state.current_qty
        notional = added * state.price
        checks.append(check_pair(rules, notional, added) if added > ZERO else _ok("pair"))
        checks.extend(self._order_checks(state, notional))
        stop = check_stop(target, state.price)
        checks.append(stop)
        if stop.passed and target.stop_price is not None and added > ZERO:
            at_risk = qty * (state.price - target.stop_price)
            symbol = target.instrument.split(":", 1)[-1]
            cost = self.costs.round_trip(symbol, notional).total
            checks.append(check_cost(cost, at_risk, lim.max_cost_to_risk))
        if state.avg_entry_price is not None and state.current_qty > ZERO:
            checks.append(
                check_averaging(
                    target.strategy_id, state.price, state.avg_entry_price, lim.averaging_allowed
                )
            )
        checks.append(check_daily_loss(state, lim.daily_loss))
        if target.sleeve in lim.drawdown_scope:
            checks.append(check_drawdown(state, lim.max_drawdown))
        if state.sleeve_positions_value is not None:
            after = state.sleeve_positions_value + notional
            checks.append(check_gross(after, state.sleeve_equity, lim.max_gross_exposure))
        failed = [c for c in checks if not c.passed]
        if added <= ZERO and not failed:
            # the limits leave no room to grow: keep what we have
            return self._decide(target, state.current_qty, checks)
        return self._decide(target, None if failed else qty, checks)

    def _gate(self, target: TargetPosition, state: RiskState) -> list[RiskCheckResult]:
        """Checks that do not depend on the size: kill switch, missing data, counterparty
        and strategy health."""
        out: list[RiskCheckResult] = []
        if state.kill_level.blocks_new_risk:
            out.append(_fail("kill_switch", f"botão de emergência: {state.kill_level.label}"))
        if self.strict:
            missing = [n for n in OPTIONAL_FIELDS if getattr(state, n) is None]
            if state.current_qty > ZERO and state.avg_entry_price is None:
                missing.append("avg_entry_price")
            if missing:
                out.append(_fail("state", "dados de risco faltando: " + ", ".join(missing)))
        out.extend(self._counterparty(state))
        if state.strategy is not None:
            out.extend(check_strategy(state.strategy, self.limits, target.available_time))
        return out

    def _trim(
        self,
        target: TargetPosition,
        state: RiskState,
        rules: SymbolRules | None,
        checks: list[RiskCheckResult],
    ) -> Decimal:
        """Size limits: the target is cut to the tightest one, never below what we hold."""
        lim = self.limits
        price = state.price
        step = rules.step_size if rules else ZERO
        caps: list[tuple[str, Decimal, str]] = [
            ("max_asset", lim.max_asset_fraction * state.sleeve_equity / price, "teto por ativo")
        ]
        if lim.max_trade_risk is not None and target.stop_price is not None:
            gap = price - target.stop_price
            if gap > ZERO:
                money = lim.max_trade_risk * state.sleeve_equity
                caps.append(("trade_risk", money / gap, "risco máximo por operação"))
        if lim.strategy_max_allocation is not None and state.strategy is not None:
            room = lim.strategy_max_allocation * state.sleeve_equity - state.strategy.held_value
            caps.append(("strategy_allocation", room / price, "alocação máxima da estratégia"))
        qty = target.target_qty
        for name, cap_qty, label in caps:
            if qty > cap_qty:
                qty = max(state.current_qty, floor_to_step(max(cap_qty, ZERO), step))
                checks.append(_ok(name, f"reduzido pelo {label} ({qty * price:.2f} USDT)"))
            else:
                checks.append(_ok(name))
        return qty

    def _order_checks(self, state: RiskState, notional: Decimal) -> list[RiskCheckResult]:
        lim = self.limits
        out: list[RiskCheckResult] = []
        if lim.max_price_deviation is not None and state.mid_price is not None:
            out.append(check_price_deviation(state.price, state.mid_price, lim.max_price_deviation))
        if state.available_cash is not None and notional > ZERO:
            out.append(check_cash(notional, state.available_cash))
        if lim.max_orders_per_minute is not None and state.orders_last_minute is not None:
            out.append(check_rate(state.orders_last_minute, lim.max_orders_per_minute))
        if state.has_open_order is not None:
            out.append(check_duplicate(state.has_open_order))
        return out

    def _counterparty(self, state: RiskState) -> list[RiskCheckResult]:
        out: list[RiskCheckResult] = []
        if state.exchange_healthy is not None:
            out.append(check_exchange(state.exchange_healthy))
        if self.limits.max_depeg is not None and state.stablecoin_usd is not None:
            out.append(check_depeg(state.stablecoin_usd, self.limits.max_depeg))
        return out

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
