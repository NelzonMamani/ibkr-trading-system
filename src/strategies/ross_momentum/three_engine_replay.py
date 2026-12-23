"""P01 in-memory SIM application commands. No order transport or runtime registration.

All money is integer cents. The caller supplies already ranked candidates,
contract resolution, historical inputs, a replay clock and a SIM risk decision.
"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from datetime import datetime, timezone
from decimal import Decimal
from threading import RLock
from math import isfinite
from itertools import chain

from src.market_data.candidate_identity import CandidateIdentity


def positive(*values):
    return all(type(value) is int and value > 0 for value in values)


def resolved(stock):
    return (isinstance(stock, CandidateIdentity) and positive(stock.con_id)
            and stock.sec_type == "STK" and stock.currency == "USD"
            and bool(stock.symbol) and stock.symbol == stock.symbol.strip().upper())


class Selection:
    """Consume strict rankings. Direct watches use their own subscriptions."""

    def __init__(self):
        self.watch = ()
        self.manual = set()
        self.risk_facts = {}
        self._focus = ()

    @property
    def focus(self):
        return self._focus

    def refresh(self, ranked):
        unique = {}
        for stock in ranked:
            if not resolved(stock):
                raise ValueError("unresolved ranking")
            if unique.setdefault(stock.key, stock) != stock:
                raise ValueError("conflicting contract metadata")
        self.risk_facts.clear()
        self.watch = tuple(unique.values())[:15]
        self._focus = self.watch[:5]

    def scan(self, ranked_rows, thresholds, *, sim_clock=None, manual_rows=()):
        """Apply existing Ross gates to ranked (resolved contract, scanner context) pairs."""
        from src.scanner.scanner_runner import (
            _evaluate_focus_gates, _evaluate_watchlist_gates, _focus_pct_change,
            _strict_ross_rvol_20d, _stale_market_data_drop,
        )

        self.refresh(())
        if thresholds.ross_daily_volume is not True:
            raise ValueError("strict Ross thresholds required")
        watched, focused, rejected, facts = [], [], {}, {}
        seen = set()
        if sim_clock is not None and (thresholds.run_mode != "SIM" or sim_clock.utcoffset() is None
                                      or thresholds.ross_paper_volume_required):
            raise ValueError("invalid SIM selection clock")
        # A manual-only row may supply risk facts without occupying an automatic slot.
        rows = chain(((True, pair) for pair in ranked_rows), ((False, pair) for pair in manual_rows))
        for automatic, (stock, raw) in rows:
            if not automatic and stock not in self.manual:
                raise ValueError("manual evidence requires a pinned contract")
            if not resolved(stock) or stock.key in seen:
                raise ValueError("unresolved or repeated contract")
            seen.add(stock.key)
            row = deepcopy(raw)
            if (row.get("symbol") != stock.symbol or not positive(row.get("con_id"))
                    or row["con_id"] != stock.con_id or row.get("con_id_is_synthetic")):
                rejected[stock.key] = "CONTRACT_MISMATCH"
                continue
            # Manual watches can bypass ranking, never the Ross risk overlay.
            # Bind the original unrounded measurements to this cycle and contract.
            rvol, rejection = _strict_ross_rvol_20d(row, sim_clock=sim_clock)
            gain = _focus_pct_change(row, thresholds)
            shares = row.get("float_shares")
            if (not rejection and row.get("halted") is False
                    and row.get("execution_eligible") is not False and not row.get("prep_only")
                    and not row.get("live_confirmation_pending")
                    and all(type(v) in (float, int) and isfinite(v) for v in (gain, rvol, shares))
                    and shares > 0 and rvol > 0):
                facts[stock] = (gain, rvol, shares / 1_000_000)
            if sim_clock is not None:
                if (not row.get("quote_timestamp_utc") or not row.get("quote_timestamp_source")
                        or _stale_market_data_drop(row, sim_clock=sim_clock)):
                    facts.pop(stock, None)
                    rejected[stock.key] = "ROSS_SIM_QUOTE_UNAVAILABLE"
                    continue
            if not automatic or len(watched) == 15:
                continue
            reason = _evaluate_watchlist_gates(row, thresholds, sim_clock=sim_clock)
            if reason:
                rejected[stock.key] = reason
                continue
            watched.append(stock)
            reason = _evaluate_focus_gates(row, thresholds, sim_clock=sim_clock)
            if row.get("execution_eligible") is False:
                facts.pop(stock, None)
            if reason:
                rejected[stock.key] = reason
            elif len(focused) < 5:
                focused.append(stock)
        self.risk_facts = facts
        self.watch, self._focus = tuple(watched), tuple(focused)
        return rejected

    def pin(self, symbol, resolve, con_id=None):
        symbol = symbol.strip().upper()
        matches = {s for s in resolve(symbol) if resolved(s) and s.symbol == symbol
                   and (con_id is None or s.con_id == con_id)}
        if len(matches) != 1:
            raise ValueError("ambiguous or missing contract")
        stock = matches.pop()
        self.manual.add(stock)
        return stock

    def sources(self, stock):
        return frozenset(name for name, members in (
            ("automatic", self.focus), ("manual", self.manual)) if stock in members)


@dataclass(frozen=True)
class Plan:
    stock: CandidateIdentity
    occurrence: str
    sources: frozenset
    created: int
    expires: int
    trigger: int
    stop: int
    limit: int
    size: int
    confidence: float = 0.0
    family: str = "MICRO_PULLBACK"

    @property
    def key(self):
        return self.stock.key, self.occurrence


@dataclass(frozen=True)
class ReplayQuote:
    stock: CandidateIdentity
    ask: int
    market_timestamp: datetime
    received: datetime
    source: str


def _utc(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
    if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
        raise ValueError("expected an aware time")
    return stamp.astimezone(timezone.utc)


def _entry_age_rejection(market, clock):
    # Preserve the observer's two-second P01 limit even when the shared
    # scanner allows older discovery snapshots. The shared gate also runs.
    return "MD_STALE" if (clock - market).total_seconds() > 2 else None


def first_complete_quote(stock, row, receipt, *, decision_at):
    """Join a frozen V3.1 callback to independent scanner evidence. Never copy raw volume into RVOL."""
    from src.domain.quote_freshness import evidence_rejection

    try:
        if (not resolved(stock) or not isinstance(receipt, dict)
                or not positive(receipt["request_id"], receipt["con_id"], row["quote_request_id"])
                or receipt["request_id"] != row["quote_request_id"]
                or receipt["symbol"] != stock.symbol or receipt["con_id"] != stock.con_id
                or receipt["market_data_type"] != 1 or type(receipt["market_data_type"]) is not int):
            return None, "ROSS_RECEIPT_IDENTITY_OR_FEED"
        clock = _utc(decision_at)
        frozen = _utc(receipt["frozen_utc"])
        started = _utc(receipt["requested_utc"])
        epoch = receipt["last_trade_epoch"]
        if type(epoch) not in (str, int) or not str(epoch).isascii() or not str(epoch).isdigit():
            return None, "MD_TIMESTAMP_UNKNOWN"
        market = datetime.fromtimestamp(int(epoch), timezone.utc)
        fields = ("bid", "ask", "last", "raw_volume", "market_data_type", "last_trade_epoch")
        times = {name: _utc(receipt[name + "_received_utc"]) for name in fields}
        if (max(times.values()) != frozen or min(times.values()) < started
                or market > times["last_trade_epoch"]):
            return None, "MD_SNAPSHOT_RECEIPT_CHRONOLOGY"
        reason = evidence_rejection(dict(timestamp_utc=market, timestamp_source="LAST_TRADE",
                                         snapshot_asof_utc=frozen), now=clock) or _entry_age_rejection(market, clock)
        if reason:
            return None, reason
        from src.market_data.ross_book_clock import book_rejection
        side_reason = book_rejection(times["bid"], times["ask"], clock)
        if receipt.get("book_source") == "TICK_BID_ASK":
            event = _utc(receipt["book_market_utc"])
            if not started <= event <= times["bid"] == times["ask"]:
                return None, "MD_SNAPSHOT_RECEIPT_CHRONOLOGY"
            side_reason = side_reason or book_rejection(event, clock, clock)
        if side_reason:
            return None, side_reason
        volume = Decimal(str(receipt["raw_volume"]))
        if not volume.is_finite() or volume <= 0:
            return None, "MD_MISSING_VOLUME"
        # The scanner validates unit calibration and ADV20 separately. A
        # different request or a later volume tick cannot repair this event.
        evidence = row.get("volume_evidence")
        if evidence is not None and (
                not isinstance(evidence, dict) or evidence.get("request_id") != receipt["request_id"]
                or Decimal(str(evidence["raw_value"])) != volume
                or _utc(evidence["received_at_utc"]) != times["raw_volume"]
                or _utc(evidence["market_timestamp_utc"]) != market):
            return None, "ROSS_RECEIPT_VOLUME_MISMATCH"
        for name, column in (("ask", "ask"), ("bid", "bid"), ("last", "last_price")):
            value = receipt[name]
            if (type(value) not in (int, float) or not isfinite(value) or value <= 0
                    or type(row[column]) not in (int, float) or row[column] != value):
                return None, "ROSS_RECEIPT_PRICE_MISMATCH"
        cents = Decimal(str(receipt["ask"])) * 100
        if receipt["bid"] > receipt["ask"] or cents != int(cents):
            return None, "ROSS_RECEIPT_INVALID_SPREAD_OR_TICK"
        return ReplayQuote(stock, int(cents), market, frozen, "LAST_TRADE"), None
    except (KeyError, ValueError, TypeError, ArithmeticError, OSError):
        return None, "ROSS_RECEIPT_INVALID"


def _quote_rejection(stock, row, quote, clock):
    from src.domain.quote_freshness import quote_time_rejection, snapshot_acquisition_rejection

    try:
        if (not isinstance(quote, ReplayQuote) or not resolved(quote.stock) or quote.stock != stock
                or not positive(quote.ask) or type(row["ask"]) not in (float, int)
                or Decimal(str(row["ask"])) * 100 != quote.ask
                or row["quote_timestamp_source"] != quote.source
                or _utc(row["quote_timestamp_utc"]) != _utc(quote.market_timestamp)):
            return "ROSS_SIM_QUOTE_MISMATCH"
        return (quote_time_rejection(quote.market_timestamp, quote.source, now=clock)
                or snapshot_acquisition_rejection(quote.received, quote.market_timestamp, now=clock)
                or _entry_age_rejection(_utc(quote.market_timestamp), clock))
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return "ROSS_SIM_QUOTE_MISMATCH"


class HistoryUnavailable(Exception):
    """Isolate a history provider outage without masking errors from the risk service."""


class SetupMonitor:
    def __init__(self, selection, load_inputs):
        self.selection = selection
        self.load_inputs = load_inputs

    @classmethod
    def from_history(cls, selection, history):
        """Load both timeframes by contract even when the automatic list is empty."""
        def load(stock, frames, liquidity=None):
            from src.strategies.ross_momentum.patterns.pattern_inputs import (
                LevelSet, build_authoritative_pattern_inputs,
            )

            try:
                identity, session, observed, bars, *extra = history(stock, frames)
                if extra and (len(extra) > 2 or type(extra[0]) is not LevelSet
                              or (len(extra) == 2 and not isinstance(extra[1], dict))):
                    return None
            except (TimeoutError, ConnectionError) as exc:
                raise HistoryUnavailable(stock.key) from exc
            if (identity != stock or not resolved(identity) or not session
                    or session not in {"PRE", "RTH_OPEN", "RTH_MID", "RTH_LATE", "RTH", "AH"}
                    or not isinstance(observed, datetime) or observed.utcoffset() is None):
                return None
            inputs = build_authoritative_pattern_inputs(
                symbol=stock.symbol, candidate_identity=identity, session_label=session,
                timeframe_candles=bars, now=observed, levels=extra[0] if extra else None,
                liquidity_context=liquidity, news_context=deepcopy(extra[1]) if len(extra) == 2 else None,
            )
            if "5m" in frames:
                return inputs
            return cls._micro_inputs(inputs)
        return cls(selection, load)

    @staticmethod
    def _micro_inputs(inputs):
        quality = inputs.setup_quality.get("MICRO_PULLBACK")
        if not quality or quality["action"] in {"BLOCK", "DEGRADE"}:
            return None
        # Preserve the session EMA and provenance while selecting refinement bars.
        return replace(inputs, timeframe="10s", candles=inputs.timeframe_candles.get("10s", []))

    def _inputs(self, stock, now, decision_at=None, *, registry_inputs=None):
        inputs = (self.load_inputs(stock, ("1m", "10s")) if registry_inputs is None
                  else self._micro_inputs(registry_inputs))
        if inputs is None:
            return None
        flags = [flag for flag in inputs.data_quality_flags
                 if not flag.startswith("PATTERN_INPUT_") or flag.endswith("_MICRO_PULLBACK")]
        if (inputs.candidate_identity != stock or inputs.symbol != stock.symbol
                or any(flag != "PATTERN_INPUT_WARN_MICRO_PULLBACK" for flag in flags)
                or inputs.indicators.ema9 is None
                or not all(inputs.timeframe_candles.get(tf) for tf in ("1m", "10s"))
                or inputs.candles != inputs.timeframe_candles["10s"]):
            return None
        stamp = inputs.observed_at_utc
        if (stamp is None or stamp.utcoffset() is None or stamp.timestamp() < now
                or stamp > (decision_at or datetime.fromtimestamp(now, timezone.utc))):
            return None
        if type(inputs.indicators.ema9) not in (int, float) or not isfinite(inputs.indicators.ema9) or inputs.indicators.ema9 <= 0:
            return None
        # The replay feed timestamps closed bars by start time.
        for tf, seconds in (("1m", 60), ("10s", 10)):
            bars = inputs.timeframe_candles[tf]
            for i, bar in enumerate(reversed(bars)):
                if (bar.timestamp is None or bar.timestamp.utcoffset() is None
                        or bar.timestamp.timestamp() != now - now % seconds - seconds * (i + 1)
                        or not all(type(x) in (float, int) and isfinite(x) and x > 0 for x in
                                   (bar.open, bar.high, bar.low, bar.close, bar.volume))
                        or not bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high):
                    return None
        return inputs

    def recognize(self, stock, clock, row=None):
        """Evaluate the canonical registry on completed session bars, independent of arming."""
        from src.strategies.ross_momentum.patterns.pattern_registry import RossPatternRegistry

        if not self.selection.sources(stock):
            return ()
        from src.strategies.ross_momentum.patterns.pattern_inputs import LiquidityContext

        liquidity = None
        if row and stock in self.selection.risk_facts:
            bid, ask = row.get("bid"), row.get("ask")
            if all(type(v) in (float, int) and isfinite(v) and v > 0 for v in (bid, ask)) and bid <= ask:
                _, rvol, float_millions = self.selection.risk_facts[stock]
                liquidity = LiquidityContext(spread=float(Decimal(str(ask)) - Decimal(str(bid))), rvol=rvol, float_millions=float_millions)
        inputs = self.load_inputs(stock, ("1m", "10s", "5m"), liquidity)
        if (inputs is None or inputs.candidate_identity != stock or inputs.symbol != stock.symbol
                or not inputs.candles or inputs.observed_at_utc > clock
                or int(inputs.observed_at_utc.timestamp()) != int(clock.timestamp())):
            return ()
        for name, bars in inputs.timeframe_candles.items():
            if not bars:
                continue
            interval = {"10s": 10, "1m": 60, "5m": 300}.get(name)
            if not interval:
                return ()
            boundary = int(clock.timestamp()) // interval * interval
            for index, bar in enumerate(reversed(bars), 1):
                if (bar.timestamp is None or bar.timestamp.utcoffset() is None
                        or bar.timestamp.timestamp() != boundary - interval * index
                        or not all(type(v) in (int, float) and isfinite(v) and v > 0
                                   for v in (bar.open, bar.high, bar.low, bar.close, bar.volume))
                        or not bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high):
                    return ()
        results = RossPatternRegistry().run(inputs, trace_context={"runtime_mode": "SIM"})
        return inputs, tuple(results)

    def confirmed_family(self, stock, observation, terms, now):
        """Only detectors with their own completed breakout can use this SIM route."""
        family, expires, limit, size = terms
        if not positive(expires, limit, size) or expires <= now:
            return None
        signal = self.confirmed_signal(observation, family)
        if signal is None:
            return None
        family, timeframe, anchor, trigger, stop, result = signal
        if trigger > limit:
            return None
        return Plan(stock, f"{family}:{timeframe}:{anchor}", self.selection.sources(stock),
                    now, expires, int(trigger), int(stop), limit, size, result.confidence, family)

    @staticmethod
    def confirmed_signal(observation, family):
        """Evaluate the completed pattern independently of quote, sizing and SIM admission."""
        from src.strategies.ross_momentum.patterns.setup_fidelity import (
            is_tradeable_entry_candidate, setup_policy_key, setup_quality_disposition,
        )
        from src.strategies.ross_momentum.sim_family_triggers import (
            ALIASES, CLOSED_BAR, TRIGGERS, execution_confirmation,
        )
        family = ALIASES.get(family, family)
        if (not observation or family not in CLOSED_BAR | TRIGGERS.keys() | {"GAP_GO"}):
            return None
        inputs, results = observation
        matches = [(i, r) for i, r in enumerate(results)
                   if ALIASES.get(r.setup_family_id, r.setup_family_id) == family and r.detected]
        if len(matches) != 1:
            return None
        index, result = matches[0]
        policy = setup_policy_key(result.setup_id, result)
        quality = setup_quality_disposition(inputs, policy)
        if policy in inputs.setup_quality and quality not in {"IGNORE", "WARN"}:
            return None
        if family == "CONSOLIDATION_BREAKOUT" and (
                result.setup_id != "P_CONSOLIDATION_BREAK"
                or (result.setup_metadata or {}).get("breakout_volume_confirmed") is not True):
            return None
        advisory = {"PR4_INPUT_WARN"}
        if family == "GAP_GO":
            advisory.add("LOW_FLOAT")
        if (not result.session_valid or result.non_entry_signal or set(result.risk_flags) - advisory
                or any(r.detected and (r.signal_class == "RISK_OFF" or "RISK_OFF" in r.risk_flags) for r in results)
                or (family == "CONSOLIDATION_BREAKOUT" and "volume_confirmed" not in result.setup_quality_tags)
                or not is_tradeable_entry_candidate(result, policy_key=policy)[0]
                or (family == "BULL_FLAG" and "breakout_volume_confirmed" not in result.setup_quality_tags)
                or type(result.trigger_level) not in (int, float)
                or not isfinite(result.trigger_level) or result.trigger_level <= 0):
            return None
        if family in CLOSED_BAR:
            candles, stop_price, timeframe = inputs.candles, result.stop_level, inputs.timeframe
        else:
            confirmed = execution_confirmation(inputs, family, result, index, quality)
            if not confirmed:
                return None
            candles, stop_price = confirmed
            timeframe = inputs.execution_refinement_timeframe
        if type(stop_price) not in (int, float) or not isfinite(stop_price) or stop_price <= 0:
            return None
        bar = candles[-1]
        trigger, stop = (Decimal(str(v)) * 100 for v in (result.trigger_level, stop_price))
        if (not stop < trigger or trigger != int(trigger) or stop != int(stop)
                or bar.low <= stop_price or bar.close <= result.trigger_level
                or len(candles) < 2 or bar.volume <= candles[-2].volume):
            return None
        anchor = bar.timestamp.astimezone(timezone.utc)
        return family, timeframe, anchor, int(trigger), int(stop), result

    def confirm_bar(self, account, plan, *, now, quote, decision_at=None, registry_inputs=None):
        """Use the next completed 10s continuation and current SIM ask, both in this replay."""
        from src.setup_engine.setup_families.micro_pullback import MicroPullbackPattern

        from src.domain.quote_freshness import quote_time_rejection, snapshot_acquisition_rejection

        if (account.selection is not self.selection or not isinstance(quote, ReplayQuote)
                or quote.stock != plan.stock or not resolved(quote.stock)
                or not positive(now, quote.ask)
                or not plan.created <= now < plan.expires
                or not self.selection.sources(plan.stock) & plan.sources):
            return None
        clock = decision_at or datetime.fromtimestamp(now, timezone.utc)
        if (clock.utcoffset() is None or int(clock.timestamp()) != now
                or quote_time_rejection(quote.market_timestamp, quote.source, now=clock)
                or snapshot_acquisition_rejection(quote.received, quote.market_timestamp, now=clock)
                or _entry_age_rejection(_utc(quote.market_timestamp), clock)):
            return None
        inputs = self._inputs(plan.stock, now, clock, registry_inputs=registry_inputs)
        if inputs is None or len(inputs.candles) < 6:
            return None
        anchor = inputs.candles[-2].timestamp.astimezone(timezone.utc)
        if plan.occurrence != f"MICRO_PULLBACK:{anchor}":
            return None
        trigger = inputs.candles[-1]
        if Decimal(str(trigger.low)) * 100 <= plan.stop:
            with account.lock:
                account.seen.add(plan.key)
            return None
        result = MicroPullbackPattern().evaluate(inputs)
        if (not result.detected or not result.session_valid or result.non_entry_signal
                or result.setup_family_id != "MICRO_PULLBACK"
                or "continuation_confirmed" not in result.setup_quality_tags
                or "volume_confirmed" not in result.setup_quality_tags
                or Decimal(str(result.trigger_level)) * 100 != plan.trigger
                or Decimal(str(result.stop_level)) * 100 != plan.stop):
            return None
        return account.confirm(plan, plan.stock, now, quote.ask, True, "MICRO_PULLBACK_CLOSE")

    def prepare(self, stock, *, now, expires, limit, size, decision_at=None):
        from src.setup_engine.setup_families.micro_pullback import MicroPullbackPattern

        sources = self.selection.sources(stock)
        if not sources or not positive(now, expires, limit, size) or expires <= now:
            return None
        inputs = self._inputs(stock, now, decision_at)
        if inputs is None:
            return None
        result = MicroPullbackPattern().evaluate_readiness(inputs)
        if not result.detected:
            return None
        high, low = (Decimal(str(x)) * 100 for x in (result.trigger_level, result.stop_level))
        if not (high.is_finite() and low.is_finite() and 0 < low < high <= limit
                and high == int(high) and low == int(low)):
            return None
        anchor = inputs.candles[-1].timestamp.astimezone(timezone.utc)
        return Plan(stock, f"MICRO_PULLBACK:{anchor}", sources, now, expires,
                    int(high), int(low), limit, size, result.confidence)


@dataclass
class Trade:
    plan: Plan
    grant: int
    fills: dict = field(default_factory=dict)
    covered: int = 0
    cancelled: bool = False
    exiting: bool = False
    frozen: bool = False
    closed: bool = False
    closed_epoch: int | None = None
    close_sequence: int = 0
    exit_phase: str = ""
    exit_attempt: int = 0
    exit_revision: int = 0
    # Execution ID -> protective stop (0) or issued sell attempt (1 or 2).
    exit_origins: dict[str, int] = field(default_factory=dict)
    # SIM-local threshold only. Never change the native stop in Plan/Snapshot.
    callback_stop: int | None = None

    @property
    def owned(self):
        return sum(q for q, price, fee in self.fills.values())

    @property
    def pending(self):
        if self.cancelled:
            return 0
        return self.grant - sum(max(0, q) for q, price, fee in self.fills.values())

    @property
    def cost(self):
        return sum(q * price + fee for q, price, fee in self.fills.values())

    @property
    def cash_committed(self):
        """Reserve unfilled buys at the limit, and hold proceeds until verified flat."""
        if self.closed and not self.frozen:
            return self.cost
        debits = sum(max(0, q) * price + fee for q, price, fee in self.fills.values())
        return debits + self.pending * self.plan.limit


def _matches_sim_fills(executions, fills):
    """Dictionary equality alone accepts True as one share and floats as cents."""
    return (type(executions) is dict and executions == fills
            and all(type(row) is tuple and len(row) == 3
                    and all(type(value) is int for value in row)
                    for row in executions.values()))


@dataclass(frozen=True)
class Snapshot:
    stock: CandidateIdentity
    owned: int
    pending: int
    covered: int
    stop: int
    executions: dict


@dataclass(frozen=True)
class ExitFill:
    """One SIM sell execution. Attempt zero identifies the protective stop."""
    key: tuple
    stock: CandidateIdentity
    execution: str
    quantity: int
    price: int
    attempt: int
    fee: int = 0


@dataclass(frozen=True)
class ExitReceipt:
    """Independent SIM inventory and open orders at one reconciliation revision."""
    key: tuple
    attempt: int
    revision: int
    snapshot: Snapshot
    working_exit: int
    working_stop: int
    replace_pending: bool
    status: str
    verified: bool = False

    def conflicts_with_exit(self, trade):
        """A repeated revision cannot clear evidence of a competing order."""
        return bool(self.working_exit or self.status in ("WORKING", "FILLED")
                    or (trade.exit_phase == "REVIEW" and self.protection_uncertain))

    @property
    def protection_uncertain(self):
        # A zero open-order counter cannot overrule covered inventory.
        return (self.replace_pending is not False or self.working_stop != 0
                or type(self.snapshot) is not Snapshot
                or type(self.snapshot.covered) is not int or self.snapshot.covered != 0)


@dataclass(frozen=True)
class ExitRecovery:
    """Fresh independent inventory, including any executions observed during downtime."""
    receipt: ExitReceipt
    observed_at: datetime
    # (role, timestamp) or (EXIT, timestamp, issued attempt). After a retry
    # the broker inventory alone cannot identify which sell executed.
    executions: dict = field(default_factory=dict)


class ActiveTrading:
    """Single SIM account. Keep every accepted request reserved until reconciled."""

    def __init__(self, selection, cash, risk):
        if not positive(cash):
            raise ValueError("SIM cash required")
        self.selection, self.cash, self.risk = selection, cash, risk
        self.lock = RLock()
        self.armed = set()
        self.trades = {}
        self.reasons = {}
        self.seen = set()
        self.disconnected = False
        self.entry_guard = None
        self.risk_tick = 0
        self.risk_reasons = {}
        self.frame_epoch = None
        self.decision_at = None
        self.entry_asks = None
        self.native_checks = {}
        self.callback_watches = {}  # Subscription bindings never survive a restart.
        self.require_exit_receipts = False
        self.recovery_only = False
        self.resume_after_exits = False
        self.trading_day_for = None

    def closed_outcomes(self, now):
        """Project verified terminal fills in reconciliation order, including costs."""
        with self.lock:
            closed = sorted((t for t in self.trades.values() if t.closed and t.fills),
                            key=lambda t: t.close_sequence)
            results = []
            for t in closed:
                if (not positive(t.closed_epoch) or t.closed_epoch > now or t.frozen
                        or t.owned or t.pending or t.covered or not t.exiting):
                    raise ValueError("unverified SIM outcome")
                results.append(dict(
                    timestamp=datetime.fromtimestamp(t.closed_epoch, timezone.utc),
                    trade_id="ross-sim:" + ":".join(t.plan.key),
                    strategy_name="RossMomentumStrategy", symbol=t.plan.stock.symbol,
                    net_realized_pnl=Decimal(-t.cost) / 100,
                ))
            return tuple(results)

    def entry_block(self, stock, now, price):
        """Inspect SIM admission without creating a plan or spending an attempt."""
        with self.lock:
            if self.disconnected or self.recovery_only:
                return "ROSS_SIM_RECOVERY_ONLY"
            if self.entry_asks is not None:
                if not positive(price) or self.frame_epoch != now or self.entry_asks.get(stock) != price:
                    return "ROSS_SIM_QUOTE_MISMATCH"
                if stock not in self.selection.risk_facts:
                    return "ROSS_RISK_EVIDENCE_MISSING"
            check = self.native_checks.get(stock)
            if check is not None and not check():
                return "ROSS_NATIVE_RECEIPT_EXPIRED"
            return None

    def _grant(self, plan, price, now, direct):
        """Use RiskEngine's execution-blocked assessment for the current SIM session."""
        reason = self.entry_block(plan.stock, now, price)
        if reason:
            self.risk_reasons[plan.key] = (reason,)
            return 0
        check = self.native_checks.get(plan.stock)
        if self.entry_guard is not None:
            reason = self.entry_guard(plan, now)
            if reason:
                self.risk_reasons[plan.key] = (reason,)
                return 0
        if not hasattr(self.risk, "assess_simulated_trade_intent"):
            # Isolated fixtures supply an explicit sizing function.
            return self.risk(plan, price, self.available)
        from src.models.data_models import TradeIntent
        from src.risk.risk_engine import SimulationRiskExposure

        open_trades = [t for t in self.trades.values() if not t.closed]
        completed = self.closed_outcomes(now)
        if self.trading_day_for is not None:
            day = self.trading_day_for(datetime.fromtimestamp(now, timezone.utc))
            completed = [r for r in completed if self.trading_day_for(r["timestamp"]) == day]
        exposure = SimulationRiskExposure(
            occupied_slots=len(open_trades),
            committed_notional=Decimal(sum((t.pending + t.owned) * t.plan.limit
                                           for t in open_trades)) / 100,
            closed_today=len(completed),
            realised_today=sum((row["net_realized_pnl"] for row in completed), Decimal(0)),
        )
        family = "MANUAL" if direct else plan.family
        gain, rvol, float_millions = self.selection.risk_facts.get(plan.stock, (None, None, None))
        intent = TradeIntent(
            symbol=plan.stock.symbol, direction="LONG", strategy_name="RossMomentumStrategy",
            tick=self.risk_tick, gap_percent=gain, rvol=rvol, float_millions=float_millions,
            trader_type="MOMENTUM", synthetic=True, confidence=plan.confidence,
            rationale=plan.occurrence, decision_id=f"{plan.stock.key}:{plan.occurrence}",
            setup_family_id=family, pattern_name=family,
            stop_loss_price=plan.stop / 100, invalidation_level=plan.stop / 100,
            setup_metadata={"con_id": plan.stock.con_id, "observed_price": price / 100},
        )
        # Size at the worst permitted fill, never at the cheaper trigger tick.
        intent.entry_price = plan.limit / 100
        intent.quantity = plan.size
        result = self.risk.assess_simulated_trade_intent(
            intent, assessed_at=self.decision_at or datetime.fromtimestamp(now, timezone.utc), exposure=exposure,
        )
        self.risk_reasons[plan.key] = tuple(result.reason_codes)
        if result.qualified is not True or not positive(result.max_simulated_quantity):
            return 0
        if check is not None and not check():
            self.risk_reasons[plan.key] = ("ROSS_NATIVE_RECEIPT_EXPIRED",)
            return 0
        return min(plan.size, result.max_simulated_quantity)

    def _risk_checkpoint(self, *, saving=True):
        from src.risk.risk_engine import RiskEngine

        if not isinstance(self.risk, RiskEngine):
            return None
        controller = self.risk.stop_controller
        blocked = (self.risk.kill_switch.active or controller.is_breaker_tripped()
                   or controller.is_stop_requested()
                   or (saving and self.recovery_only and not self.resume_after_exits))
        return dict(overlay=self.risk.ross_overlay.sim_checkpoint(), blocked=bool(blocked))

    def _recover_risk(self, state):
        from src.risk.risk_engine import RiskEngine

        if state is None:
            # Legacy evidence cannot establish the remaining attempt budget.
            self.recovery_only |= isinstance(self.risk, RiskEngine)
            return
        if (not isinstance(self.risk, RiskEngine) or type(state) is not dict
                or set(state) != {"overlay", "blocked"} or type(state["blocked"]) is not bool):
            raise ValueError("incompatible Ross SIM risk service")
        blocked = state["blocked"] or self._risk_checkpoint(saving=False)["blocked"]
        self.risk.ross_overlay.restore_sim_checkpoint(state["overlay"], self.risk_tick)
        self.recovery_only = blocked or any(t.exit_phase for t in self.trades.values())
        self.resume_after_exits = self.recovery_only and not blocked

    def save_and_disconnect(self, path):
        """Atomically export a SIM replay. The caller retains the expected digest separately."""
        with self.lock:
            if self.disconnected or any(
                    (t.frozen or (t.exiting and not t.closed)) and not (
                        t.frozen and t.exiting and not t.closed and
                        t.exit_phase in {"DRAIN", "WORKING", "RACE", "REVIEW"})
                    for t in self.trades.values()):
                raise ValueError("unreconciled SIM account")
            if (self.decision_at is None and self.frame_epoch is None
                    and any(t.exit_phase for t in self.trades.values())):
                raise ValueError("pending exit checkpoint requires a decision clock")
            rows = []
            for t in self.trades.values():
                row = asdict(t)
                row["plan"]["sources"] = sorted(t.plan.sources)
                rows.append(row)
            payload = dict(version="ross-sim-3", cash=self.cash, trades=rows,
                           risk_state=self._risk_checkpoint(),
                           clock=self.decision_at.isoformat() if self.decision_at else None,
                           frame_epoch=self.frame_epoch, risk_tick=self.risk_tick,
                           recovery_only=self.recovery_only, require_receipts=self.require_exit_receipts,
                           seen=sorted(self.seen),
                           reasons=[[key, sorted(values)] for key, values in self.reasons.items()])
            data = json.dumps(payload, allow_nan=False, sort_keys=True).encode()
            path = Path(path)
            with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                try:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                except BaseException:
                    stream.close()
                    temporary.unlink(missing_ok=True)
                    raise
            try:
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
            self.disconnected = True
            self.armed.clear()
            return sha256(data).hexdigest()

    @classmethod
    def restore(cls, selection, risk, path, expected_digest, snapshots, *, expected_cash=None):
        """Read only a pinned SIM export and require an independent full snapshot."""
        data = Path(path).read_bytes()
        if sha256(data).hexdigest() != expected_digest:
            raise ValueError("SIM checkpoint changed")
        payload = json.loads(data)
        if payload["version"] not in {"ross-sim-1", "ross-sim-2", "ross-sim-3"}:
            raise ValueError("unknown SIM checkpoint")
        if expected_cash is not None and payload["cash"] != expected_cash:
            raise ValueError("SIM cash configuration changed")
        trades = {}
        for row in payload["trades"]:
            plan = row.pop("plan")
            plan["stock"] = CandidateIdentity(**plan["stock"])
            plan["sources"] = frozenset(plan["sources"])
            plan = Plan(**plan)
            row["fills"] = {k: tuple(v) for k, v in row["fills"].items()}
            if plan.key in trades or not resolved(plan.stock):
                raise ValueError("invalid SIM checkpoint contract")
            trades[plan.key] = Trade(plan, **row)
        seen = {tuple(key) for key in payload["seen"]}
        reasons = {tuple(key): set(v) for key, v in payload["reasons"]}
        clock = _utc(payload["clock"]) if payload.get("clock") else None
        if clock is None and payload.get("frame_epoch") is not None:
            clock = datetime.fromtimestamp(payload["frame_epoch"], timezone.utc)
        return cls.resume_owned(selection, risk, (payload["cash"], trades, seen, reasons, dict(
            clock=clock, tick=payload.get("risk_tick", 0), state=payload.get("risk_state"),
            receipts=payload.get("require_receipts", False), restricted=payload.get("recovery_only", False)
        )), snapshots)

    def disconnect(self):
        """Transfer a detached SIM checkpoint without carrying arming across restart."""
        with self.lock:
            if self.disconnected:
                raise RuntimeError("disconnected SIM account")
            clock = self.decision_at
            if clock is None and self.frame_epoch is not None:
                clock = datetime.fromtimestamp(self.frame_epoch, timezone.utc)
            metadata = dict(clock=clock, tick=self.risk_tick, state=self._risk_checkpoint(),
                            receipts=self.require_exit_receipts, restricted=self.recovery_only)
            self.disconnected = True
            self.armed.clear()
            return deepcopy((self.cash, self.trades, self.seen, self.reasons, metadata))

    @classmethod
    def resume_owned(cls, selection, risk, checkpoint, snapshots):
        """Compare every outstanding SIM root before exposing a new account instance."""
        cash, trades, seen, reasons, *extra = deepcopy(checkpoint)
        metadata = extra[0] if extra else {}
        previous_clock = metadata.get("clock")
        active = {k: t for k, t in trades.items() if not t.closed}
        if set(active) != set(snapshots):
            raise ValueError("unmatched SIM orders")
        restored = cls(selection, cash, risk)
        restored.trades, restored.seen, restored.reasons = trades, seen, reasons
        restored.decision_at = previous_clock
        if previous_clock:
            restored.frame_epoch = int(previous_clock.timestamp())
        pending = []
        for key, t in active.items():
            if t.callback_stop is not None and (
                    type(t.callback_stop) is not int or t.callback_stop <= t.plan.stop
                    or previous_clock is None):
                raise ValueError("invalid SIM callback stop")
            if (type(t.exit_origins) is not dict or type(t.exit_attempt) is not int
                    or not 0 <= t.exit_attempt <= 2
                    or any(type(origin) is not int or not 0 <= origin <= t.exit_attempt
                           or execution not in t.fills or t.fills[execution][0] >= 0
                           for execution, origin in t.exit_origins.items())):
                raise ValueError("invalid SIM exit origin")
            if t.exit_phase:
                if (previous_clock is None or key != t.plan.key or key not in seen
                        or type(snapshots[key]) is not ExitRecovery):
                    raise ValueError("pending exit requires a fresh recovery receipt")
                pending.append((key, snapshots[key]))
                continue
            expected = Snapshot(t.plan.stock, t.owned, t.pending, t.owned,
                                t.plan.stop, t.fills)
            snapshot = snapshots[key]
            if (type(snapshot) is not Snapshot or not resolved(snapshot.stock)
                    or any(type(n) is not int for n in
                           (snapshot.owned, snapshot.pending, snapshot.covered, snapshot.stop))
                    or not _matches_sim_fills(snapshot.executions, t.fills)
                    or t.frozen or t.exiting or t.covered != t.owned or key != t.plan.key
                    or key not in seen or expected != snapshots[key]):
                raise ValueError("unreconciled SIM trade")
        if pending:
            restored.recovery_only = restored.require_exit_receipts = True
            # Reconciliation order is independent of the order entries were opened.
            for key, update in sorted(pending, key=lambda item: _utc(item[1].observed_at)):
                restored._recover_exit(key, update, previous_clock)
        restored.risk_tick = metadata.get("tick", 0)
        restored.require_exit_receipts |= metadata.get("receipts", False)
        restored.recovery_only |= metadata.get("restricted", False)
        restored._recover_risk(metadata.get("state"))
        return restored

    def _recover_exit(self, key, update, previous_clock):
        """Consume a fresh receipt once. Recovery cannot issue or repeat a sell."""
        t = self.trades[key]
        r = update.receipt
        observed = _utc(update.observed_at)
        floor = previous_clock or datetime.fromtimestamp(t.plan.created, timezone.utc)
        if (not t.frozen or not t.exiting or t.exit_phase not in {"DRAIN", "WORKING", "REVIEW", "RACE"}
                or observed <= floor or type(r) is not ExitReceipt or r.key != key
                or not positive(r.revision) or r.revision <= t.exit_revision
                or type(r.attempt) is not int or r.attempt != t.exit_attempt or r.verified is not True
                or r.replace_pending is not False or type(r.snapshot) is not Snapshot
                or r.status not in {"WORKING", "CLEAR", "FILLED", "CANCELLED", "REJECTED"}):
            raise ValueError("stale or ambiguous exit recovery")
        x = r.snapshot
        if (x.stock != t.plan.stock or not resolved(x.stock) or x.stop != t.plan.stop
                or any(type(v) is not int or v < 0 for v in
                       (x.owned, x.pending, x.covered, x.stop, r.working_stop, r.working_exit))
                or r.working_stop != x.covered or r.working_stop + r.working_exit > x.owned
                or (r.working_exit and (not r.attempt or r.status != "WORKING"))
                or (r.status == "WORKING" and (not r.working_exit or t.exit_phase == "REVIEW"))
                or (r.status == "CLEAR" and t.exit_phase in {"WORKING", "RACE"})
                or (r.status == "FILLED" and x.owned)
                or type(x.executions) is not dict or type(update.executions) is not dict
                or any(type(row) is not tuple or len(row) != 3 or any(type(v) is not int for v in row)
                       for row in x.executions.values())
                or any(x.executions.get(e) != v for e, v in t.fills.items())
                or any(type(event) is not tuple or len(event) not in (2, 3) for event in update.executions.values())
                or set(x.executions) - set(t.fills) != set(update.executions)):
            raise ValueError("exit recovery evidence mismatch")
        for execution, event in sorted(update.executions.items(), key=lambda item: _utc(item[1][1])):
            role, stamp = event[:2]
            stamp = _utc(stamp)
            attempt = event[2] if len(event) == 3 else None
            if ((len(event) == 3 and (role != "EXIT" or type(attempt) is not int
                                      or not 1 <= attempt <= t.exit_attempt))
                    or (role == "EXIT" and t.exit_attempt > 1 and attempt is None)):
                raise ValueError("ambiguous recovered sell attempt")
            qty, price, fee = x.executions[execution]
            if (not floor <= stamp <= observed or role not in {"ENTRY", "STOP", "EXIT"}
                    or (role == "ENTRY") != (qty > 0) or (role == "EXIT" and not t.exit_attempt)
                    or not self.fill(key, x.stock, execution, qty, price, fee, _stop=role == "STOP", _attempt=attempt)):
                raise ValueError("unverified execution during exit recovery")
            floor = stamp
        if t.owned != x.owned or x.pending not in (0, t.pending):
            raise ValueError("unmatched position during exit recovery")
        t.exit_revision, t.covered, t.cancelled = r.revision, x.covered, not x.pending
        if t.exit_attempt and r.working_stop:
            # A terminal managed order does not certify stop cancellation.
            t.exit_phase = "RACE"
        elif r.status in {"CANCELLED", "REJECTED"} and t.exit_attempt:
            t.exit_phase = "REVIEW"
        if not (x.owned or x.pending):
            if r.status == "CLEAR" or not t.fills:
                raise ValueError("flat exit lacks terminal evidence")
            t.exit_phase = ""
            self.frame_epoch = int(floor.timestamp())
            self.reconcile(key, x.stock, 0, 0, 0, verified=True)
        self.decision_at = max(observed, self.decision_at or observed)
        self.frame_epoch = int(self.decision_at.timestamp())
        self.reasons[key].add("RECOVERED_" + r.status)

    @property
    def available(self):
        with self.lock:
            return self.cash - sum(t.cash_committed for t in self.trades.values())

    def start_trading(self, stock):
        with self.lock:
            if self.disconnected:
                raise RuntimeError("disconnected SIM account")
            if not resolved(stock):
                raise ValueError("unresolved instrument")
            self.armed.add(stock)

    def stop_new_entries(self, stock):
        with self.lock:
            self.armed.discard(stock)
            return [k for k, t in self.trades.items() if t.plan.stock == stock and t.pending]

    def confirm(self, plan, stock, now, price, volume_ok, reason, *, direct=False):
        with self.lock:
            if self.disconnected:
                raise RuntimeError("disconnected SIM account")
            if stock != plan.stock or not resolved(stock) or not resolved(plan.stock):
                return None
            key = plan.key
            self.reasons.setdefault(key, set()).add(reason)
            if key in self.seen:
                return None
            if not (positive(price, now, plan.size, plan.stop, plan.trigger, plan.limit,
                             plan.created, plan.expires)
                    and isinstance(plan.occurrence, str) and plan.occurrence.strip()
                    and type(plan.confidence) in (float, int) and 0 <= plan.confidence <= 1
                    and plan.created <= now < plan.expires
                    and plan.stop < price <= plan.limit and plan.stop < plan.trigger <= plan.limit):
                self.seen.add(key)
                return None
            if not direct and (price <= plan.trigger or volume_ok is not True):
                return None
            self.seen.add(key)
            if not direct and (stock not in self.armed or
                               not plan.sources & self.selection.sources(stock)):
                return None
            if any(t.frozen for t in self.trades.values()):
                self.risk_reasons[key] = ("ROSS_SIM_RECONCILIATION_REQUIRED",)
                return None
            if any(not t.closed and t.plan.stock.key == stock.key for t in self.trades.values()):
                self.risk_reasons[key] = ("ROSS_SIM_CONTRACT_BUSY",)
                return None
            grant = self._grant(plan, price, now, direct)
            if not positive(grant) or grant > plan.size:
                return None
            if grant * plan.limit > self.available:
                self.risk_reasons[key] = (*self.risk_reasons.get(key, ()), "ROSS_SIM_INSUFFICIENT_CASH")
                return None
            self.trades[key] = Trade(plan, grant)
            return key

    def buy_and_manage(self, plan, now, price):
        with self.lock:
            if self.disconnected:
                raise RuntimeError("disconnected SIM account")
            # Delayed commands for a settled occurrence cannot disarm a
            # freshly armed setup on the same contract.
            prior = self.trades.get(plan.key)
            if prior is not None and prior.closed:
                return None
            self.stop_new_entries(plan.stock)
            return self.confirm(plan, plan.stock, now, price, False, "direct", direct=True)

    def fill(self, key, stock, execution, quantity, price, fee=0, *, correction=False, _stop=False, _attempt=None):
        with self.lock:
            if self.disconnected:
                raise RuntimeError("disconnected SIM account")
            t = self.trades[key]
            if not resolved(stock) or t.plan.stock != stock:
                return False
            if not isinstance(execution, str) or not execution.strip():
                t.frozen = True
                if t.exit_phase:
                    t.exit_phase = "CONFLICT"
                return False
            row = (quantity, price, fee)
            old = t.fills.get(execution)
            origin = 0 if _stop else _attempt
            if not _stop and origin is None and t.exit_attempt == 1:
                origin = 1
            if (type(quantity) is int and quantity < 0 and (t.exit_attempt or _stop or _attempt is not None)
                    and (type(origin) is not int or not (0 if _stop else 1) <= origin <= t.exit_attempt
                         or (old is not None and t.exit_origins.get(execution) != origin))):
                # Even an identical quantity, price and fee cannot move an
                # execution to another order. Legacy unbound sells need review.
                self.stop_new_entries(stock)
                t.frozen = True
                if not t.closed:
                    t.exiting = True
                    t.exit_phase = "CONFLICT"
                self.reasons[key].add("EXIT_ORIGIN_CONFLICT")
                return False
            if old == row:
                return False
            if any(execution in other.fills for other in self.trades.values() if other is not t):
                t.frozen = True
                if t.exit_phase:
                    t.exit_phase = "CONFLICT"
                return False
            if (t.closed or not execution or (old is not None) != correction
                    or type(quantity) is not int or not quantity or not positive(price)
                    or type(fee) is not int or fee < 0
                    or (quantity > 0 and (price > t.plan.limit or (t.cancelled and not old)))
                    or (quantity < 0 and not t.exiting)
                    or (quantity < 0 and t.exit_phase and not _stop
                        and not t.exit_attempt)
                    or (old and old[0] * quantity < 0)):
                t.frozen = True
                if t.exit_phase:
                    t.exit_phase = "CONFLICT"
                return False
            proposed = dict(t.fills)
            proposed[execution] = row
            if (sum(max(0, q) for q, _, _ in proposed.values()) > t.grant
                    or sum(q for q, _, _ in proposed.values()) < 0):
                t.frozen = True
                if t.exit_phase:
                    t.exit_phase = "CONFLICT"
                return False
            t.fills = proposed
            if quantity < 0 and (_stop or t.exit_attempt):
                t.exit_origins[execution] = origin
            if t.exit_phase:
                t.frozen = True
                if t.exit_phase == "REVIEW":
                    t.exit_phase = "RACE"
            if correction or t.owned != t.covered:
                t.frozen = True
            return True

    def reconcile(self, key, stock, owned, pending, covered, *, verified):
        """Require an independent SIM snapshot, including confirmed cancellations."""
        with self.lock:
            if self.disconnected:
                raise RuntimeError("disconnected SIM account")
            t = self.trades[key]
            if not resolved(stock) or stock != t.plan.stock:
                return False
            t.frozen = True
            if (t.exit_phase or verified is not True or any(type(n) is not int for n in (owned, pending, covered))
                    or owned != t.owned or pending not in (0, t.pending) or covered != owned):
                return False
            t.covered = covered
            t.cancelled = pending == 0
            if not (owned or pending) and not t.closed and t.fills:
                # No exposure is released on an exit request or an unverified callback.
                t.closed_epoch = self.frame_epoch or t.plan.created
                t.close_sequence = 1 + max((v.close_sequence for v in self.trades.values()), default=0)
            t.closed = not (owned or pending)
            t.frozen = False
            return True

    def entry_terminal(self, key, snapshot, *, status, verified):
        """Apply a verified rejection or cancelled remainder without synthesizing fills."""
        with self.lock:
            if self.disconnected:
                raise RuntimeError("disconnected SIM account")
            t = self.trades[key]
            if t.closed or t.exiting or not t.pending:
                return False
            t.frozen = True
            self.stop_new_entries(t.plan.stock)
            if (status not in ("REJECTED", "CANCELLED") or verified is not True
                    or type(snapshot) is not Snapshot or snapshot.stock != t.plan.stock
                    or not _matches_sim_fills(snapshot.executions, t.fills) or snapshot.pending != 0
                    or snapshot.stop != t.plan.stop or type(snapshot.stop) is not int
                    or (status == "REJECTED" and t.owned)):
                return False
            if not self.reconcile(key, snapshot.stock, snapshot.owned, snapshot.pending,
                                  snapshot.covered, verified=True):
                return False
            self.reasons[key].add("ENTRY_" + status)
            return True

    def protection_rejected(self, key, snapshot):
        """Freeze entry. Return a SIM exit quantity only after pending buys are gone."""
        with self.lock:
            if self.disconnected:
                raise RuntimeError("disconnected SIM account")
            t = self.trades[key]
            if t.exiting or t.closed:
                return 0
            self.stop_new_entries(t.plan.stock)
            t.frozen = True
            if (not t.owned or type(snapshot) is not Snapshot
                    or not resolved(snapshot.stock) or snapshot.stock != t.plan.stock
                    or any(type(n) is not int for n in
                           (snapshot.owned, snapshot.pending, snapshot.covered, snapshot.stop))
                    or snapshot.pending or snapshot.covered or snapshot.owned != t.owned
                    or snapshot.stop != t.plan.stop or not _matches_sim_fills(snapshot.executions, t.fills)):
                return 0
            t.cancelled = True
            if self.require_exit_receipts:
                self.request_exit(key, "PROTECTION_REJECTED")
                return 0
            t.exiting = True
            return t.owned

    def request_exit(self, key, reason):
        """Disarm and request cancellation. This never authorizes an immediate sell."""
        with self.lock:
            if self.disconnected:
                raise RuntimeError("disconnected SIM account")
            t = self.trades[key]
            if (t.closed or t.exiting or not t.owned or not isinstance(reason, str)
                    or not reason.strip()):
                return False
            self.stop_new_entries(t.plan.stock)
            self.reasons[key].add("EXIT_REQUESTED:" + reason)
            t.exiting = t.frozen = True
            t.exit_phase = "DRAIN"
            return True

    def stop_fill(self, key, stock, execution, quantity, price, fee=0):
        """Record a protective execution even when the cancellation acknowledgement races it."""
        with self.lock:
            if self.disconnected:
                raise RuntimeError("disconnected SIM account")
            t = self.trades[key]
            if not resolved(stock) or stock != t.plan.stock:
                return False
            if (not positive(quantity, price) or type(fee) is not int or fee < 0
                    or not isinstance(execution, str) or not execution.strip()):
                self.stop_new_entries(stock)
                t.frozen = True
                if not t.closed:
                    t.exiting = True
                    t.exit_phase = "CONFLICT"
                return False
            if t.fills.get(execution) == (-quantity, price, fee):
                return self.fill(key, stock, execution, -quantity, price, fee, _stop=True)
            if not t.exiting:
                if t.closed or not t.owned:
                    t.frozen = True
                    return False
                self.request_exit(key, "PROTECTIVE_STOP")
            applied = self.fill(key, stock, execution, -quantity, price, fee, _stop=True)
            # A concurrent working sell must be accounted for before another action.
            if not t.closed:
                t.frozen = True
                if not applied or t.exit_phase == "CONFLICT":
                    t.exit_phase = "CONFLICT"
                else:
                    t.exit_phase = "DRAIN" if not t.exit_attempt else "RACE"
            return applied

    def apply_exit_fill(self, event):
        """Apply a factual sell before processing cancellation or retry authority."""
        with self.lock:
            if self.disconnected:
                raise RuntimeError("disconnected SIM account")
            if type(event) is not ExitFill or event.key not in self.trades:
                raise ValueError("unbound SIM exit execution")
            t = self.trades[event.key]
            if (not resolved(event.stock) or event.stock != t.plan.stock
                    or type(event.attempt) is not int or not 0 <= event.attempt <= t.exit_attempt
                    or not positive(event.quantity, event.price)
                    or type(event.fee) is not int or event.fee < 0
                    or not isinstance(event.execution, str) or not event.execution.strip()):
                self.stop_new_entries(t.plan.stock)
                t.frozen = True
                if not t.closed:
                    t.exiting = True
                    t.exit_phase = "CONFLICT"
                self.reasons[event.key].add("EXIT_EXECUTION_CONFLICT")
                return False
            if not event.attempt:
                return self.stop_fill(event.key, event.stock, event.execution,
                                      event.quantity, event.price, event.fee)
            applied = self.fill(event.key, event.stock, event.execution,
                                -event.quantity, event.price, event.fee, _attempt=event.attempt)
            if applied and event.attempt < t.exit_attempt and t.exit_phase != "CONFLICT":
                t.exit_phase = "RACE"
            return applied

    def settle_exit(self, key, receipt, *, retry=False):
        """Return one SIM sell quantity only after all competing orders are terminal."""
        with self.lock:
            if self.disconnected:
                raise RuntimeError("disconnected SIM account")
            t = self.trades[key]
            if (t.exit_phase not in {"WORKING", "RACE", "REVIEW", "DRAIN"}
                    or t.closed or type(receipt) is not ExitReceipt
                    or receipt.key != key or receipt.verified is not True
                    or not positive(receipt.revision) or receipt.revision < t.exit_revision
                    or type(receipt.attempt) is not int or receipt.attempt != t.exit_attempt
                    or type(receipt.working_exit) is not int or receipt.working_exit < 0
                    or type(receipt.working_stop) is not int or receipt.working_stop < 0):
                return 0
            if receipt.revision == t.exit_revision:
                # Split callbacks must fence the same contradictions as a
                # mixed frame. No managed sell exists yet during DRAIN.
                if t.exit_phase in {"DRAIN", "REVIEW"} and receipt.conflicts_with_exit(t):
                    t.exit_phase = "RACE" if t.exit_attempt else "CONFLICT"
                    self.reasons[key].add("EXIT_CONFLICTING_RECEIPTS")
                return 0
            # Once a higher verified revision has been seen, a previously
            # queued CLEAR cannot override even a conflicting newer snapshot.
            t.exit_revision = receipt.revision
            # A later working sell supersedes a rejection even if the stop
            # replacement or inventory evidence is not yet reconciled.
            if (receipt.working_exit or receipt.status == "WORKING"
                    or (receipt.status == "FILLED" and t.owned)):
                t.exit_phase = "RACE" if t.exit_attempt else "CONFLICT"
                return 0
            if receipt.protection_uncertain:
                # A newer competing stop invalidates retry authority just
                # as a conflict at the rejection revision does.
                if t.exit_phase == "REVIEW":
                    t.exit_phase = "RACE"
                return 0
            x = receipt.snapshot
            if (type(x) is not Snapshot or not resolved(x.stock) or x.stock != t.plan.stock
                    or not _matches_sim_fills(x.executions, t.fills) or x.stop != t.plan.stop
                    or any(type(v) is not int or v < 0 for v in (x.owned, x.pending, x.covered, x.stop))
                    or x.owned != t.owned or x.pending not in (0, t.pending)):
                return 0
            # The revision fences delayed messages, but contradictory evidence
            # must not release pending buy cash or discard protection.
            if (receipt.status not in ("CLEAR", "CANCELLED", "REJECTED", "FILLED")
                    or x.pending or x.covered != receipt.working_stop
                    or (t.exit_attempt and receipt.status == "CLEAR" and not t.owned)):
                return 0
            t.covered = x.covered
            t.cancelled = True
            if not t.owned:
                t.exit_phase = ""
                self.reconcile(key, x.stock, 0, 0, 0, verified=True)
                return 0
            if t.exit_phase in {"WORKING", "RACE"}:
                if receipt.status in {"REJECTED", "CANCELLED"}:
                    t.exit_phase = "REVIEW"
                    self.reasons[key].add("EXIT_" + receipt.status)
                return 0
            if receipt.status != "CLEAR" or t.exit_attempt >= 2:
                return 0
            if t.exit_phase == "REVIEW" and retry is not True:
                return 0
            if t.exit_phase == "DRAIN" and retry is not False:
                return 0
            t.exit_attempt += 1
            t.exit_phase = "WORKING"
            return t.owned

    def exit_and_end(self, key):
        with self.lock:
            if self.disconnected:
                raise RuntimeError("disconnected SIM account")
            t = self.trades[key]
            if t.closed:
                return 0
            self.stop_new_entries(t.plan.stock)
            if self.require_exit_receipts:
                self.request_exit(key, "END")
                return 0
            if t.pending or t.exiting or t.frozen:
                return 0
            t.exiting = True
            return t.owned


@dataclass(frozen=True)
class RossSimFrame:
    """One closed-bar observation. Monetary values use integer US cents."""
    now: int
    ranked_rows: tuple
    thresholds: object
    quotes: dict
    # Resolved contract -> (absolute expiry, entry ceiling, proposed shares).
    preparations: dict
    manual_rows: tuple = ()
    # The host may deliver a full ranking on each callback, before snapshotEnd.
    # now indexes closed bars. decision_at is the actual SIM processing instant.
    decision_at: datetime | None = None
    first_complete: dict = field(default_factory=dict)
    # Contract -> (family, expiry, limit cents, quantity) or None for recognition only.
    family_terms: dict = field(default_factory=dict)
    # Scope exit controls by trade key, independent of scanner membership.
    exit_requests: dict = field(default_factory=dict)
    exit_receipts: tuple = ()
    retry_keys: frozenset = frozenset()
    exit_fills: tuple = ()


class RossSimSession:
    """One account and one history stream for the orchestrator's opt-in SIM route."""

    def __init__(self, *, cash, history, risk, entry_guard, setup_workers=1, native_client=None):
        if not positive(setup_workers) or setup_workers > 5:
            raise ValueError("expected 1-5 SIM setup workers")
        self.native_client = native_client
        if native_client is not None:
            self.native_scope = (native_client.client_id, native_client._position_connection_epoch)
            if (not callable(getattr(native_client, "first_complete_snapshot", None))
                    or any(type(n) is not int or n < 0 for n in self.native_scope)):
                raise ValueError("native quote scope unavailable")
        self.setup_workers = setup_workers
        if not callable(history) or not callable(getattr(risk, "assess_simulated_trade_intent", None)):
            raise ValueError("history and SIM risk service required")
        self.selection = Selection()
        self.monitor = SetupMonitor.from_history(self.selection, history)
        self.account = ActiveTrading(self.selection, cash, risk)
        self.account.entry_guard = entry_guard
        self.account.require_exit_receipts = native_client is not None
        self.account.entry_asks = {}
        self.pending = {}
        self.observations = {}
        self.exit_quantities = {}
        self.now = 0
        self.decision_at = None
        self.rejected = {}
        self.last_decisions = {}

        self._native_batch = {}
        self.evidence_blocks = {}

    def prepare_native_evidence(self, candidates, *, float_provider, scanner_provider):
        """Prefetch before requesting quotes, outside the account lock.

        Supply resolved (stock, issuer metadata) pairs and the host's dedicated
        IBKR scanner. Return one batch for this connection and trading date.
        Never write to the shared float cache or renew a stale fallback.
        """
        from src.scanner import scanner_runner as scanner

        if self.native_client is None or getattr(scanner_provider, "source_name", None) != "IBKR":
            raise ValueError("native IBKR SIM providers required")
        self._native_batch = {}
        rows = list(candidates)
        if len(rows) > 50 or len({s.symbol for s, _ in rows}) != len(rows):
            raise ValueError("expected at most 50 distinct symbols")
        metadata = []
        for stock, issuer in rows:
            if (not resolved(stock) or issuer.get("symbol") != stock.symbol
                    or not positive(issuer.get("con_id")) or issuer["con_id"] != stock.con_id
                    or issuer.get("con_id_is_synthetic")):
                raise ValueError("issuer contract mismatch")
            metadata.append(issuer)
        scanner._configure_provider_adv20_lookback(scanner_provider, policy_name="ROSS_MOMENTUM")
        if not rows:
            return ()
        try:
            news, _ = scanner._enrich_news_context(
                [s.symbol for s, _ in rows], "IBKR",
                symbol_metadata_by_symbol=scanner._news_symbol_metadata_for_contexts(metadata))
        except (OSError, ValueError, RuntimeError):
            news = {}
        batch = {}
        for stock, _ in rows:
            shares, source = None, None
            for name, lookup in (("YAHOO", float_provider.provider_yahoo),
                                 ("FINVIZ", float_provider.provider_finviz)):
                try:
                    value, reason = lookup(stock.symbol)
                except (OSError, ValueError, RuntimeError):
                    continue
                if positive(value) and reason == "OK":
                    shares, source = value, name
                    break
            item = news.get(stock.symbol) or {}
            batch[stock] = (stock, self.native_scope, datetime.now(timezone.utc), shares,
                            source, deepcopy(item.get("catalyst_evidence")))
        if (self.native_client.client_id, self.native_client._position_connection_epoch) != self.native_scope:
            raise ValueError("native connection changed during acquisition")
        self._native_batch = batch
        return tuple(batch)

    def acquire_native_rows(self, scanner_provider, quotes, session_label):
        """Use scanner-owned intraday history and the original quote, in rank order."""
        from src.scanner import scanner_runner as scanner

        if self.native_client is None or getattr(scanner_provider, "source_name", None) != "IBKR":
            raise ValueError("native IBKR SIM providers required")
        rows = []
        for rank, (stock, quote) in enumerate(quotes, 1):
            if stock not in self._native_batch or quote is None:
                continue
            row = scanner._build_symbol_context(scanner_provider, stock.symbol, session_label,
                float_cache={}, universe_rank=rank, quote_override=quote)
            if not row or row.get("snapshot_error"):
                continue
            scanner._populate_pct_change(row, scanner_provider)
            # Only explicit observations from this quote may clear a halt.
            for flag_name in ("halted", "ssr"):
                value = getattr(quote, flag_name, None)
                if type(value) is bool:
                    row[flag_name] = value
            rows.append((stock, row))
        return tuple(rows)

    def _native_evidence_row(self, stock, raw, batch, clock):
        from zoneinfo import ZoneInfo
        from src.strategies.ross_momentum.policy.catalyst_lifecycle import revalidate_handoff
        from src.scanner.scanner_runner import _strict_ross_rvol_20d

        row = dict(raw, float_shares=None, float_source=None, float_asof=None,
                   catalyst_present=False, catalyst_summary=None, catalyst_evidence=None,
                   ross_catalyst_valid=False, qualifying_evidence_ids=())
        reasons = []
        if (raw.get("symbol") != stock.symbol or raw.get("con_id") != stock.con_id
                or raw.get("con_id_is_synthetic")):
            reasons.append("ROSS_NATIVE_CONTRACT_MISMATCH")
        if raw.get("halted") is not False or raw.get("ssr") is True:
            reasons.append("ROSS_NATIVE_RESTRICTION_UNRESOLVED")
        evidence = batch.get(stock)
        if not evidence:
            reasons.append("ROSS_NATIVE_EVIDENCE_MISSING")
        else:
            bound, scope, acquired, shares, source, handoff = evidence
            ny = ZoneInfo("America/New_York")
            if (bound != stock or scope != self.native_scope or acquired > clock
                    or acquired.astimezone(ny).date() != clock.astimezone(ny).date()):
                reasons.append("ROSS_NATIVE_EVIDENCE_SCOPE_OR_TIME")
            else:
                if positive(shares) and source in ("YAHOO", "FINVIZ"):
                    row.update(float_shares=shares, float_source=source, float_asof=acquired.isoformat(),
                               data_quality_flags=[f for f in row.get("data_quality_flags") or ()
                                                   if f != "FLOAT_UNKNOWN"])
                else:
                    reasons.append("ROSS_FLOAT_UNVERIFIED")
                try:
                    result = revalidate_handoff(stock.symbol, handoff)
                    expiry = _utc(result.get("valid_until_utc"))
                    ids = result.get("evidence_ids")
                    valid = (result.get("qualified") is True and ids and expiry > clock
                             and result.get("dilution_veto") is False)
                except (ValueError, TypeError, OSError, RuntimeError):
                    valid = False
                if valid:
                    row.update(catalyst_present=True, ross_catalyst_valid=True,
                               catalyst_evidence=handoff, qualifying_evidence_ids=tuple(ids),
                               catalyst_expiry=expiry)
                else:
                    reasons.append("ROSS_CATALYST_UNVERIFIED")
        ratio, reason = _strict_ross_rvol_20d(row, sim_clock=clock)
        row.update(rvol_20d=ratio, rvol_20d_reason=reason)
        if reason:
            reasons.append(reason)
        if reasons:
            row["execution_eligible"] = False
        self.evidence_blocks[stock] = tuple(reasons)
        return stock, row

    def restore_checkpoint(self, path, digest, snapshots):
        """Install only into a fresh session and rebind its current risk services."""
        old = self.account
        if self.now or old.trades or old.armed or old.disconnected:
            raise ValueError("restore requires a fresh SIM session")
        restored = ActiveTrading.restore(self.selection, old.risk, path, digest, snapshots, expected_cash=old.cash)
        restored.trading_day_for = old.trading_day_for
        restored.entry_guard = old.entry_guard
        restored.entry_asks = {}
        restored.require_exit_receipts |= old.require_exit_receipts
        self.account = restored
        self.decision_at = restored.decision_at
        self.now = restored.frame_epoch or 0
        old.disconnected = True

    def _setup_results(self, evaluate, jobs):
        """Read independent histories concurrently, then commit in input order."""
        if self.setup_workers == 1 or len(jobs) < 2:
            return list(map(evaluate, jobs))
        with ThreadPoolExecutor(max_workers=self.setup_workers, thread_name_prefix="ross-sim") as pool:
            return list(pool.map(evaluate, jobs))

    def _review_setups(self, review, clock, context_rows):
        jobs = [stock for stock in review if self.selection.sources(stock)]
        monitor = self.monitor
        if self.setup_workers > 1 and len(jobs) > 1:
            monitor = SetupMonitor(deepcopy(self.selection), self.monitor.load_inputs)

        def recognize(stock):
            try:
                return stock, monitor.recognize(stock, clock, context_rows.get(stock))
            except HistoryUnavailable:
                return stock, None

        return self._setup_results(recognize, jobs)

    def _prepare_setups(self, frame, clock):
        # Snapshot membership once. Workers only read this copy and closed
        # history. Risk, cash, reservations and all mutations stay serialized.
        if not frame.preparations:
            return
        busy = {t.plan.stock.key for t in self.account.trades.values() if not t.closed}
        selected = deepcopy(self.selection)
        monitor = SetupMonitor(selected, self.monitor.load_inputs)
        jobs = [(stock, terms) for stock, terms in frame.preparations.items()
                if stock not in self.pending and stock.key not in busy and selected.sources(stock)
                and self.rejected.get(stock.key) != "ROSS_SIM_RISK_OFF"]

        def prepare(job):
            stock, (expires, limit, size) = job
            try:
                return monitor.prepare(stock, now=frame.now, expires=expires, limit=limit,
                                       size=size, decision_at=clock), None
            except HistoryUnavailable:
                return None, "ROSS_SIM_HISTORY_UNAVAILABLE"

        results = self._setup_results(prepare, jobs)
        for (stock, _), (plan, reason) in zip(jobs, results):
            if reason:
                self.rejected[stock.key] = reason
            elif plan is not None and plan.key not in self.account.seen:
                self.pending[stock] = plan

    def advance(self, frame):
        """Refresh membership before confirmation. Removal never touches owned trades."""
        with self.account.lock:
            if self.account.disconnected:
                raise RuntimeError("disconnected SIM account")
            if not isinstance(frame, RossSimFrame) or not positive(frame.now):
                raise ValueError("invalid Ross SIM frame")
            clock = (_utc(frame.decision_at) if frame.decision_at is not None
                     else datetime.fromtimestamp(frame.now, timezone.utc))
            if (int(clock.timestamp()) != frame.now
                    or (self.decision_at is not None and clock <= self.decision_at)):
                raise ValueError("expected a newer Ross SIM frame")
            # Bind the entire exit batch before consuming its clock or issuing
            # any sell. A corrected batch must replay every factual fill.
            requests = tuple(frame.exit_requests.items())
            fills = tuple(frame.exit_fills)
            groups = {}
            try:
                for key, _ in requests:
                    if key not in self.account.trades:
                        raise ValueError("unbound SIM exit request")
                for event in fills:
                    if type(event) is not ExitFill or event.key not in self.account.trades:
                        raise ValueError("unbound SIM exit execution")
                for receipt in frame.exit_receipts:
                    if type(receipt) is not ExitReceipt or receipt.key not in self.account.trades:
                        raise ValueError("unbound SIM exit receipt")
                    groups.setdefault(receipt.key, []).append(receipt)
            except TypeError as exc:
                raise ValueError("invalid SIM exit binding") from exc
            self.account.entry_asks.clear()
            self.account.native_checks.clear()
            self.observations.clear()
            self.last_decisions = {}
            # Count closed 10s decision bars, never per-symbol callback bursts.
            if self.decision_at is None or frame.now // 10 != self.now // 10:
                self.account.risk_tick += 1
            self.now = frame.now
            self.decision_at = self.account.decision_at = clock
            self.account.frame_epoch = frame.now
            self.exit_quantities.clear()
            for key, reason in requests:
                self.account.request_exit(key, reason)
            # A stop can win the cancel race even after a symbol leaves Focus.
            for event in fills:
                self.account.apply_exit_fill(event)
            # A contradictory batch must never release the first sell just
            # because its CLEAR was ordered before a working-stop update.
            for key, updates in groups.items():
                if len(updates) != 1:
                    t = self.account.trades[key]
                    revisions = [u.revision for u in updates if positive(u.revision)]
                    # A mixed batch cannot certify cancellation. Do not let the
                    # next CLEAR reuse a rejection preceding a possible live sell.
                    if (t.exit_phase in {"DRAIN", "WORKING", "REVIEW", "RACE"}
                            and any(positive(u.revision) and u.revision >= t.exit_revision
                                    and u.conflicts_with_exit(t)
                                    for u in updates)):
                        t.exit_phase = "RACE" if t.exit_attempt else "CONFLICT"
                    t.exit_revision = max([t.exit_revision, *revisions])
                    self.account.reasons[key].add("EXIT_CONFLICTING_RECEIPTS")
                    continue
                receipt, = updates
                quantity = self.account.settle_exit(
                    receipt.key, receipt, retry=receipt.key in frame.retry_keys)
                if quantity:
                    self.exit_quantities[receipt.key] = quantity
            if self.account.recovery_only:
                # The settlement frame itself cannot also open a new position.
                if (self.account.resume_after_exits
                        and not any(t.exit_phase or t.frozen for t in self.account.trades.values())):
                    self.account.resume_after_exits = self.account.recovery_only = False
                    self.account.armed.clear()
                self.rejected = {}
                return ()
            ranked, manual = tuple(frame.ranked_rows), tuple(frame.manual_rows)
            self.evidence_blocks.clear()
            if self.native_client is not None:
                batch = self._native_batch
                ranked = tuple(self._native_evidence_row(s, r, batch, clock) for s, r in ranked)
                manual = tuple(self._native_evidence_row(s, r, batch, clock) for s, r in manual)
            self.rejected = self.selection.scan(
                ranked, frame.thresholds, sim_clock=clock, manual_rows=manual,
            )
            quotes = {}
            for stock, row in chain(ranked, manual):
                if self.evidence_blocks.get(stock):
                    self.selection.risk_facts.pop(stock, None)
                    self.rejected[stock.key] = self.evidence_blocks[stock][0]
                    continue
                if stock not in self.selection.risk_facts:
                    continue
                quote = frame.quotes.get(stock)
                reason = None
                if self.native_client is not None:
                    if stock in frame.quotes or stock in frame.first_complete:
                        reason = "ROSS_SIM_AMBIGUOUS_QUOTE"
                    else:
                        evidence = row.get("volume_evidence")
                        if not isinstance(evidence, dict):
                            self.rejected[stock.key] = "ROSS_NATIVE_SCOPE_MISSING"
                            self.selection.risk_facts.pop(stock, None)
                            continue
                        read = self.native_client.first_complete_snapshot
                        scope = dict(client_id=evidence.get("client_id"), connection_epoch=evidence.get("connection_epoch"))
                        request = row.get("quote_request_id")
                        receipt = (read(request, **scope)
                                   if (scope["client_id"], scope["connection_epoch"]) == self.native_scope
                                   else None)
                        quote, reason = first_complete_quote(stock, row, receipt, decision_at=clock)
                        if quote is not None:
                            def current(read=read, request=request, scope=scope, receipt=receipt, quote=quote, row=deepcopy(row)):
                                if read(request, **scope) != receipt:
                                    return False
                                wall = datetime.now(timezone.utc)
                                return (clock <= wall < row["catalyst_expiry"]
                                        and _quote_rejection(quote.stock, row, quote, wall) is None)
                            self.account.native_checks[stock] = current
                            if not current():
                                reason = "ROSS_NATIVE_RECEIPT_EXPIRED"
                elif stock in frame.first_complete:
                    if stock in frame.quotes:
                        reason = "ROSS_SIM_AMBIGUOUS_QUOTE"
                    else:
                        quote, reason = first_complete_quote(
                            stock, row, frame.first_complete[stock], decision_at=clock)
                reason = reason or _quote_rejection(stock, row, quote, clock)
                if reason:
                    self.rejected[stock.key] = reason
                    self.selection.risk_facts.pop(stock, None)
                    continue
                quotes[stock] = quote
                self.account.entry_asks[stock] = quote.ask
            # Read warnings before any pending entry is allowed to consume the quote.
            candidates = {}
            context_rows = dict(chain(ranked, manual))
            # A pending micro trigger needs the registry even when the host
            # supplies no new family terms. Evaluate once per contract.
            review = dict.fromkeys(frame.family_terms)
            for stock, plan in self.pending.items():
                if (frame.now < plan.expires
                        and self.selection.sources(stock) & plan.sources):
                    review[stock] = None
            for stock, observed in self._review_setups(review, clock, context_rows):
                if observed:
                    self.observations[stock] = observed[1]
                if not observed:
                    reason = "ROSS_SIM_HISTORY_UNAVAILABLE" if observed is None else "ROSS_SIM_INVALID_HISTORY"
                elif any(r.detected and (r.signal_class == "RISK_OFF" or "RISK_OFF" in r.risk_flags)
                         for r in observed[1]):
                    reason = "ROSS_SIM_RISK_OFF"
                    invalidated = self.pending.pop(stock, None)
                    if invalidated is not None:
                        self.account.seen.add(invalidated.key)
                        self.account.reasons.setdefault(invalidated.key, set()).add(reason)
                        self.last_decisions[invalidated.key] = (reason,)
                else:
                    candidates[stock] = observed
                    continue
                self.rejected[stock.key] = reason
                quotes.pop(stock, None)
                self.account.entry_asks.pop(stock, None)
                self.selection.risk_facts.pop(stock, None)
            accepted = []
            for stock, plan in tuple(self.pending.items()):
                if frame.now >= plan.expires or not self.selection.sources(stock) & plan.sources:
                    del self.pending[stock]
                    continue
                quote = quotes.get(stock)
                if quote is not None:
                    try:
                        key = self.monitor.confirm_bar(
                            self.account, plan, now=frame.now, quote=quote, decision_at=clock,
                            registry_inputs=candidates[stock][0])
                    except HistoryUnavailable:
                        self.rejected[stock.key] = "ROSS_SIM_HISTORY_UNAVAILABLE"
                        continue
                    if key is not None:
                        accepted.append(key)
                if plan.key in self.account.seen:
                    self.last_decisions[plan.key] = self.account.risk_reasons.get(plan.key, ())
                    del self.pending[stock]
            for stock, observed in candidates.items():
                terms = frame.family_terms.get(stock)
                if (terms is None or stock not in quotes or stock in self.pending
                        or stock not in self.account.armed
                        or any(k[0] == stock.key for k in self.last_decisions)
                        or any(t.plan.stock == stock and not t.closed for t in self.account.trades.values())):
                    continue
                # Insertion order is the host's preference. Never switch to
                # a second setup after a risk veto on the same observation.
                choices = ([(name, *values) for name, values in terms.items()]
                           if isinstance(terms, dict) else [terms])
                for choice in choices:
                    plan = self.monitor.confirmed_family(stock, observed, choice, frame.now)
                    if plan is None or plan.key in self.account.seen:
                        continue
                    key = self.account.confirm(plan, stock, frame.now, quotes[stock].ask, True, plan.family)
                    if key is not None:
                        accepted.append(key)
                    if plan.key in self.account.seen:
                        self.last_decisions[plan.key] = self.account.risk_reasons.get(plan.key, ())
                    break
            self._prepare_setups(frame, clock)
            return tuple(accepted)
