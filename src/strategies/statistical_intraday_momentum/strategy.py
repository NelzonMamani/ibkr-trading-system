"""Minimal Statistical Intraday Momentum strategy adapter."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import List

from src.models.data_models import PatternResult, TradeIntent
from src.config.runtime_config import RunMode
from src.market_data.session_pct_change import normalize_session_label
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.statistical_intraday_momentum.strategy_policy import (
    decide_trade_intent,
    default_policy,
)
from src.utils.time_utils import to_ny_time


class StatisticalIntradayMomentum(BaseStrategy):
    """Teaching-safe adapter that emits no trades unless wired to signal inputs."""

    name = "StatisticalIntradayMomentum"
    trader_type = "STATISTICAL"

    def evaluate(self, pattern_results: List[PatternResult]) -> List[TradeIntent]:
        print(
            "[STRATEGY:StatisticalIntradayMomentum] "
            f"Received {len(pattern_results)} pattern result(s); returning []"
        )
        return []

    def evaluate_exit_signals(self, active_trades: List, current_tick: int) -> List[ExitSignal]:
        return []


    @staticmethod
    def _candidate_to_object(entry: object) -> object:
        if not isinstance(entry, dict):
            return entry
        return SimpleNamespace(
            symbol=entry.get("symbol"),
            con_id=entry.get("con_id"),
            data_quality_flags=entry.get("data_quality_flags"),
            data_integrity_flags=entry.get("data_integrity_flags"),
            quote_evidence=entry.get("quote_evidence"),
            last_price=entry.get("last_price"),
            gap_pct=entry.get("gap_pct"),
            pct_change=entry.get("pct_change"),
            rvol=entry.get("rvol"),
            relative_volume=entry.get("relative_volume"),
            dollar_volume=entry.get("dollar_volume"),
            bid=entry.get("bid"),
            ask=entry.get("ask"),
            spread=entry.get("spread"),
            float_millions=entry.get("float_millions"),
        )

    def process_watchlist(
        self,
        *,
        watchlist: List[object],
        snapshots: dict,
        session_label: str,
        timestamp_utc: str,
        mode: RunMode,
        session_phase: str,
    ) -> List[TradeIntent]:
        policy = default_policy()
        try:
            now = (datetime.now(timezone.utc) if timestamp_utc in (None, "")
                   else datetime.fromisoformat(timestamp_utc))
            ny_time = to_ny_time(now) if now.utcoffset() is not None else None
        except (TypeError, ValueError, OverflowError):
            ny_time = None
        if ny_time is None:
            print("[SIMOM][SKIP] INVALID_DISPATCH_CLOCK")
            return []
        canonical_session = normalize_session_label(session_label)
        allowed_sessions = {
            normalize_session_label(session) for session in policy.universe.allowed_sessions
        }
        print(
            "[SIMOM][CYCLE] start "
            f"timestamp={timestamp_utc} mode={mode.value} session={canonical_session} "
            f"session_phase={session_phase} ny_time={ny_time.isoformat()}"
        )
        symbol_rows = []
        for entry in watchlist:
            symbol = entry.get("symbol") if isinstance(entry, dict) else getattr(entry, "symbol", None)
            if isinstance(symbol, str) and symbol.strip():
                symbol_rows.append((symbol, entry))
        watchlist_symbols = [symbol for symbol, _ in symbol_rows]
        print(
            "[SIMOM][INPUT] "
            f"watchlist_k={watchlist_symbols} focus_m={watchlist_symbols[:5]}"
        )
        if not watchlist_symbols:
            print("[SIMOM][SKIP] focus_m empty; no intents evaluated")
            return []
        if canonical_session not in allowed_sessions:
            if mode == RunMode.SIM:
                print(
                    "[SIMOM][WARN] SIM override — session not in allowlist; "
                    f"session={canonical_session} allowlist={sorted(allowed_sessions)}"
                )
            else:
                print(
                    "[SIMOM][SKIP] "
                    f"SESSION_NOT_ALLOWED session={canonical_session} allowlist={sorted(allowed_sessions)}"
                )
                print(
                    "[SIMOM][SUMMARY] "
                    f"considered={len(watchlist_symbols)} signals=0 orders=0 skipped={len(watchlist_symbols)}"
                )
                return []

        # activation_allowed = policy.activation.allow or mode in {
        #     RunMode.SIM,
        #     RunMode.PAPER,
        #     RunMode.READ_ONLY,
        # }
        activation_allowed = (
                policy.activation.allow
                or mode == RunMode.SIM
        )

        if not activation_allowed:
            print(
                "[SIMOM][SKIP] activation disabled by policy "
                f"allow={policy.activation.allow} mode={mode.value}"
            )
            print(
                "[SIMOM][SUMMARY] "
                f"considered={len(watchlist_symbols)} signals=0 orders=0 skipped={len(watchlist_symbols)}"
            )
            return []

        intents: List[TradeIntent] = []
        considered = 0
        skipped = 0
        # A symbol-keyed snapshot cannot disambiguate competing scanner rows.
        # Count before evaluation so input order never selects the quote owner.
        counts = Counter(symbol.strip().upper() for symbol in watchlist_symbols)
        # A contract also has to identify one symbol across the whole scan.
        # Leave missing or malformed IDs to per-row policy. In particular,
        # True and 1.0 must not participate in the count for contract 1.
        candidates = []
        contract_counts = Counter()
        for symbol, entry in symbol_rows:
            candidate = self._candidate_to_object(entry)
            con_id = getattr(candidate, "con_id", None)
            if type(con_id) is int and con_id > 0:
                contract_counts[con_id] += 1
            else:
                con_id = None
            candidates.append((symbol, candidate, con_id))
        for symbol, candidate, con_id in candidates:
            considered += 1
            if counts[symbol.strip().upper()] > 1:
                skipped += 1
                print(f"[SIMOM][EVAL] symbol={symbol} decision=SKIP reasons=['DUPLICATE_WATCHLIST_SYMBOL']")
                continue
            if con_id is not None and contract_counts[con_id] > 1:
                skipped += 1
                print(f"[SIMOM][EVAL] symbol={symbol} decision=SKIP reasons=['DUPLICATE_WATCHLIST_CONTRACT']")
                continue
            snapshot = snapshots.get(symbol)
            intent, reasons = decide_trade_intent(
                candidate=candidate,
                snapshot=snapshot,
                assessed_at=now,
                policy=policy,
                mode=mode,
                strategy_name=self.name,
                trader_type=self.trader_type,
            )
            if intent is not None:
                intents.append(intent)
                print(
                    "[SIMOM][SIGNAL] "
                    f"symbol={symbol} side=LONG type=CONTINUATION confidence={intent.confidence:.2f} "
                    f"stop={intent.stop_loss_price} target={intent.take_profit_price}"
                )
                decision = "PASS"
            else:
                skipped += 1
                decision = "SKIP"
            print(
                "[SIMOM][EVAL] "
                f"symbol={symbol} decision={decision} reasons={reasons or ['NONE']}"
            )

        if mode == RunMode.READ_ONLY:
            print(
                "[SIMOM][ORDERS] HARD_DISABLED mode=READ_ONLY "
                f"signals={len(intents)}"
            )
        elif mode == RunMode.PAPER:
            print("[SIMOM][ORDERS] intents_ready mode=PAPER")
        else:
            print("[SIMOM][ORDERS] intents_ready mode=SIM")
        print(
            "[SIMOM][SUMMARY] "
            f"considered={considered} signals={len(intents)} orders=0 skipped={skipped}"
        )
        return intents
