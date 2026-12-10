"""Run measured intraday scenarios through the existing SIM owners in memory."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from src.config.config_resolver import get_config
from src.config.runtime_config import RunMode, get_run_mode
from src.core.position_lifecycle_engine import LifecycleIntent, PositionLifecycle, PositionLifecycleEngine, PositionState
from src.domain.market_snapshot import MarketSnapshot
from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine
from src.models.data_models import TradeIntent
from src.risk.risk_engine import RiskEngine, SimulationRiskExposure
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.intraday_replay import (
    IntradayReplayCandidate, aware_time, covered_regular_session_window, positive_number,
)
from src.utils.time_utils import to_ny_time


@dataclass(frozen=True)
class SimReplayExitBar:
    contract_id: int
    bar: Candle


@dataclass(frozen=True)
class SimReplayEntryFill:
    contract_id: int
    quantity: int
    price: float


@dataclass(frozen=True)
class SimMarketCycle:
    assessed_at: datetime
    session_label: str
    session_phase: str
    candidates: tuple[IntradayReplayCandidate, ...] = ()
    snapshots: dict[str, MarketSnapshot] = field(default_factory=dict)
    entry_fills: dict[str, int] = field(default_factory=dict)
    exit_bars: dict[str, SimReplayExitBar] = field(default_factory=dict)
    later_entry_fills: dict[str, SimReplayEntryFill] = field(default_factory=dict)


@dataclass(frozen=True)
class SimReplayTrade:
    decision_id: str
    setup_family_id: str
    trigger_id: str
    strategy_owner: str
    contract_id: int
    entry_filled: int
    initial_protection: int
    working_protection: int
    expired_entry_quantity: int
    remaining: int
    state: PositionState
    exit_reason: str | None
    entry_fill_price: Decimal | None = None
    entry_filled_at: datetime | None = None
    exit_fill_price: Decimal | None = None
    exit_filled_at: datetime | None = None
    gross_realised_pnl: Decimal | None = None


@dataclass
class _OwnedReplay:
    intent: TradeIntent
    position: PositionLifecycle
    contract_id: int
    entered_at: datetime
    expires_at: datetime
    session_close: datetime
    entry_filled: int
    initial_protection: int
    expired_entry_quantity: int = 0
    exit_reason: str | None = None
    closed_on: date | None = None
    realised_pnl: Decimal = Decimal(0)
    exit_fill_price: Decimal | None = None
    exit_filled_at: datetime | None = None

    def receipt(self, post_fill: PostFillLifecycleEngine) -> SimReplayTrade:
        managed = post_fill.get_trade(self.intent.decision_id)
        working_protection = managed.stop.quantity if self.position.current_size and managed and managed.stop else 0
        entry_price = Decimal(str(managed.avg_fill_price)) if managed is not None and self.entry_filled else None
        return SimReplayTrade(
            self.intent.decision_id, self.intent.setup_family_id, self.intent.trigger_id,
            self.position.strategy_owner, self.contract_id, self.entry_filled,
            self.initial_protection, working_protection, self.expired_entry_quantity,
            self.position.current_size, self.position.state, self.exit_reason,
            entry_fill_price=entry_price, entry_filled_at=self.entered_at if entry_price is not None else None,
            exit_fill_price=self.exit_fill_price, exit_filled_at=self.exit_filled_at,
            gross_realised_pnl=self.realised_pnl if self.exit_filled_at is not None else None,
        )


def _require_selected_sim_strategy(strategy_key: str) -> None:
    if get_run_mode() != RunMode.SIM:
        raise RuntimeError("Measured market replay requires SIM mode")
    if get_config("SELECTED_STRATEGY") != strategy_key:
        raise ValueError("Market replay requires the selected strategy")


def _open_trade(intent: TradeIntent, cycle: SimMarketCycle, requested_quantity: int,
                positions: PositionLifecycleEngine, post_fill: PostFillLifecycleEngine) -> _OwnedReplay | None:
    metadata = intent.setup_metadata or {}
    contract_id = metadata.get("con_id")
    exit_cutoff = aware_time(metadata.get("opening_cutoff_utc") or metadata.get("session_close_utc"))
    expires_at = aware_time(metadata.get("replay_entry_expires_at_utc", exit_cutoff))
    session_window = covered_regular_session_window(cycle.assessed_at)
    if (intent.synthetic is not True or intent.direction != "LONG" or not intent.decision_id
            or not intent.setup_family_id or not intent.trigger_id or type(contract_id) is not int or contract_id <= 0
            or session_window is None or exit_cutoff is None or expires_at is None
            or not cycle.assessed_at < expires_at <= exit_cutoff
            or not all(positive_number(price) for price in
                       (intent.stop_loss_price, getattr(intent, "entry_price", None), intent.take_profit_price))
            or not intent.stop_loss_price < intent.entry_price < intent.take_profit_price):
        return None
    filled = cycle.entry_fills.get(intent.decision_id, 0)
    position = PositionLifecycle(symbol=intent.symbol, trader_type=intent.trader_type)
    applied = positions.apply_intent(
        position, LifecycleIntent.OPEN, run_mode=RunMode.SIM, requested_quantity=requested_quantity,
        filled_quantity_override=filled,
        fill_status_override="FULL" if filled == requested_quantity else "PARTIAL" if filled else "PENDING",
        strategy_owner=intent.strategy_name, entry_source="MEASURED_SIM_REPLAY",
        entry_intent_id=intent.decision_id, reason="Measured simulation entry", risk_approved=True,
        stop_loss_price=intent.stop_loss_price,
    )
    if not applied.accepted:
        raise RuntimeError("SIM position owner refused a qualified replay entry")

    protection = _install_protection(intent, position, intent.entry_price, post_fill) if filled else 0
    return _OwnedReplay(intent, position, contract_id, cycle.assessed_at, expires_at,
                        session_window.current_close, filled, protection)


def _install_protection(intent, position, fill_price, post_fill):
    protected = post_fill.activate_trade_management_after_fill(
        trade_id=intent.decision_id, symbol=intent.symbol, side=intent.direction,
        strategy_id=intent.strategy_name, intended_qty=position.entry_requested_quantity,
        filled_qty=position.current_size, avg_fill_price=fill_price, preserve_selected_protection=True,
        stop_loss_price=intent.stop_loss_price, take_profit_price=intent.take_profit_price,
    )
    stop = protected.get("installed_stop_metadata") or {}
    protection = stop.get("quantity")
    if (not protected.get("success") or protection != position.current_size
            or stop.get("broker_order_id") is not None or stop.get("trigger_price") != intent.stop_loss_price):
        raise RuntimeError("SIM protection did not match the owned replay fill")
    return protection


def _settle_pending_trade(trade, cycle, positions, post_fill):
    position = trade.position
    if cycle.assessed_at >= trade.expires_at:
        expired = positions.expire_simulated_entry(position, run_mode=RunMode.SIM, expires_at=trade.expires_at)
        if not expired.accepted:
            raise RuntimeError("SIM lifecycle could not expire an unfilled entry")
        trade.expired_entry_quantity = position.entry_requested_quantity
        trade.exit_reason = "SIM_ENTRY_EXPIRED_UNFILLED"
        return

    intent = trade.intent
    fill = cycle.later_entry_fills.get(intent.decision_id)
    if (not isinstance(fill, SimReplayEntryFill) or type(fill.contract_id) is not int
            or fill.contract_id != trade.contract_id
            or type(fill.quantity) is not int or not 0 < fill.quantity <= position.entry_requested_quantity
            or not positive_number(fill.price) or not intent.stop_loss_price < fill.price <= intent.entry_price):
        return
    settled = positions.apply_pending_simulated_fill(
        position, run_mode=RunMode.SIM, entry_intent_id=intent.decision_id,
        filled_quantity=fill.quantity, expires_at=trade.expires_at,
    )
    if not settled.accepted:
        raise RuntimeError("SIM lifecycle refused the owned pending fill")
    trade.entered_at = cycle.assessed_at
    trade.entry_filled = fill.quantity
    trade.initial_protection = _install_protection(intent, position, fill.price, post_fill)


def _manage_trade(trade, cycle, exit_decision, positions, post_fill):
    position = trade.position
    if position.state == PositionState.PENDING_ENTRY:
        _settle_pending_trade(trade, cycle, positions, post_fill)
        return
    if not position.current_size:
        return

    intent = trade.intent
    if position.state == PositionState.PARTIALLY_FILLED and cycle.assessed_at >= trade.expires_at:
        remainder = position.remaining_size
        expired = positions.expire_simulated_entry_remainder(
            position, run_mode=RunMode.SIM, entry_intent_id=intent.decision_id, expires_at=trade.expires_at,
        )
        if not expired.accepted:
            raise RuntimeError("SIM lifecycle could not retire the unfilled entry remainder")
        trade.expired_entry_quantity = remainder
    source = cycle.exit_bars.get(intent.decision_id)
    if (not isinstance(source, SimReplayExitBar) or type(source.contract_id) is not int
            or source.contract_id != trade.contract_id or not isinstance(source.bar, Candle)):
        return
    bar = source.bar
    started_at = aware_time(bar.timestamp)
    minute = timedelta(minutes=1)
    if started_at is None:
        return
    ended_at = started_at + minute
    if ended_at > trade.session_close or not ended_at <= cycle.assessed_at < ended_at + minute:
        return
    reason = exit_decision(intent, bar=bar, assessed_at=cycle.assessed_at, filled_at=trade.entered_at)
    if reason is None:
        return
    if reason == "REPLAY_TARGET":
        fill_price = intent.take_profit_price
    elif bar.low <= intent.stop_loss_price:
        fill_price = min(bar.open, intent.stop_loss_price)
    else:
        fill_price = bar.close
    quantity = position.current_size
    closed = post_fill.record_exit_fill(
        trade_id=intent.decision_id, fill_price=fill_price, fill_time=cycle.assessed_at.isoformat(),
        actual_qty=quantity, reason=reason,
    )
    if not closed.get("success"):
        raise RuntimeError("SIM protection owner could not record the exit")
    settled = positions.apply_intent(
        position, LifecycleIntent.FULL_EXIT, run_mode=RunMode.SIM, requested_quantity=quantity,
        filled_quantity_override=quantity, fill_status_override="FULL", strategy_owner=intent.strategy_name,
        reason=reason,
    )
    if not settled.accepted or position.current_size or post_fill.get_trade(intent.decision_id).filled_qty:
        raise RuntimeError("SIM exit left exposure in a lifecycle owner")
    trade.exit_reason = reason
    trade.closed_on = to_ny_time(cycle.assessed_at).date()
    trade.realised_pnl = round(Decimal(str(closed["realized_pnl"])), 2)
    trade.exit_fill_price = Decimal(str(fill_price))
    trade.exit_filled_at = cycle.assessed_at


def _risk_exposure(
    trades: Iterable[_OwnedReplay], post_fill: PostFillLifecycleEngine, *, assessed_at: datetime,
) -> SimulationRiskExposure:
    occupied = 0
    notional = Decimal(0)
    closed_today = 0
    realised_today = Decimal(0)
    replay_date = to_ny_time(assessed_at).date()
    for trade in trades:
        if trade.closed_on == replay_date:
            closed_today += 1
            realised_today += trade.realised_pnl
        position = trade.position
        owns_entry_remainder = position.state in {PositionState.PENDING_ENTRY, PositionState.PARTIALLY_FILLED}
        if not owns_entry_remainder and not position.current_size:
            continue
        occupied += 1
        if owns_entry_remainder:
            notional += position.remaining_size * Decimal(str(trade.intent.entry_price))
        if position.current_size:
            fill_price = post_fill.get_trade(trade.intent.decision_id).avg_fill_price
            notional += position.current_size * Decimal(str(fill_price))
    return SimulationRiskExposure(occupied, notional, closed_today, realised_today)


def run_sim_market_cycles(*, strategy_key: str, cycles: Iterable[SimMarketCycle],
                          requested_quantity: int) -> tuple[SimReplayTrade, ...]:
    """Accept decision-cycle fills and one later receipt for an open pending entry."""
    _require_selected_sim_strategy(strategy_key)
    if type(requested_quantity) is not int or requested_quantity <= 0:
        raise ValueError("Requested simulation quantity must be a positive integer")

    runner = StrategyRunner()
    strategies = [strategy for strategy in runner.strategies if callable(getattr(strategy, "replay_exit_reason", None))]
    if len(strategies) != 1:
        raise ValueError("The selected strategy has no unique measured SIM replay adapter")
    strategy, = strategies
    risk = RiskEngine()
    post_fill = PostFillLifecycleEngine(run_mode="SIM")
    cycle_time = None
    positions = PositionLifecycleEngine(now_fn=lambda: cycle_time)
    trades: dict[str, _OwnedReplay] = {}
    for cycle in cycles:
        _require_selected_sim_strategy(strategy_key)
        if (not isinstance(cycle, SimMarketCycle) or not isinstance(cycle.assessed_at, datetime)
                or aware_time(cycle.assessed_at) is None or (cycle_time is not None and cycle.assessed_at <= cycle_time)):
            raise ValueError("Market cycles require strictly increasing timezone-aware times")
        if any(type(filled) is not int or not 0 <= filled <= requested_quantity for filled in cycle.entry_fills.values()):
            raise ValueError("A declared entry fill must be within its requested quantity")
        cycle_time = cycle.assessed_at
        for trade in trades.values():
            _manage_trade(trade, cycle, strategy.replay_exit_reason, positions, post_fill)
        watchlist = [candidate for candidate in cycle.candidates if isinstance(candidate, IntradayReplayCandidate)]
        if not watchlist:
            continue
        intents = runner.process(
            strategy_key=strategy_key, watchlist=watchlist, snapshots=cycle.snapshots,
            session_label=cycle.session_label, session_phase=cycle.session_phase,
            timestamp_utc=cycle_time.isoformat(), mode=RunMode.SIM,
        )
        for intent in intents:
            if intent.strategy_name != strategy.name or intent.decision_id in trades:
                continue
            contract_id = (intent.setup_metadata or {}).get("con_id")
            if any(trade.contract_id == contract_id and
                   (trade.position.current_size or trade.position.state == PositionState.PENDING_ENTRY)
                   for trade in trades.values()):
                continue
            decision = risk.assess_simulated_trade_intent(
                intent, assessed_at=cycle_time,
                exposure=_risk_exposure(trades.values(), post_fill, assessed_at=cycle_time),
            )
            if not decision.qualified or requested_quantity > decision.max_simulated_quantity:
                continue
            entered = _open_trade(intent, cycle, requested_quantity, positions, post_fill)
            if entered is not None:
                trades[intent.decision_id] = entered
    return tuple(trade.receipt(post_fill) for trade in trades.values())
