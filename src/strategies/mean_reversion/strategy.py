"""Mean Reversion strategy adapter for StrategyRunner."""

from __future__ import annotations

from collections import Counter
from typing import List

from src.config.runtime_config import RunMode
from src.domain.market_snapshot import MarketSnapshot
from src.models.data_models import PatternResult, TradeIntent
from src.market_data.session_pct_change import normalize_session_label
from src.strategy.base_strategy import BaseStrategy
from src.strategies.mean_reversion.adapters import (
    build_market_regime_facts,
    _parse_timestamp,
    build_scanner_facts,
    policy_decision_to_model_intent,
)
from src.strategies.mean_reversion.mean_reversion_strategy_policy import (
    MeanReversionPolicyConfig,
    MeanReversionStrategyPolicy,
)


class MeanReversionStrategy(BaseStrategy):
    """Adapter that evaluates scanner facts via MeanReversionStrategyPolicy."""

    name = "MeanReversionStrategy"
    trader_type = "QUANT"

    def __init__(self, policy_config: MeanReversionPolicyConfig | None = None) -> None:
        self._policy_config = policy_config or MeanReversionPolicyConfig()
        self._policy = MeanReversionStrategyPolicy(cfg=self._policy_config, risk_engine=None)

    def evaluate(self, pattern_results: List[PatternResult]) -> List[TradeIntent]:
        print(
            "[MEAN_REVERSION] "
            f"Pattern-based evaluation not supported; received {len(pattern_results)} result(s)."
        )
        return []

    def process_watchlist(
        self,
        *,
        watchlist: List[object],
        snapshots: dict[str, MarketSnapshot],
        session_label: str,
        timestamp_utc: str,
        mode: RunMode,
        session_phase: str,
    ) -> List[TradeIntent]:
        now = _parse_timestamp(timestamp_utc)
        normalized_session = normalize_session_label(session_label)
        print(
            "[MEAN_REVERSION][CYCLE] start "
            f"timestamp={timestamp_utc} mode={mode.value} session={normalized_session} "
            f"session_phase={session_phase} utc={now.isoformat() if now else 'UNKNOWN'}"
        )
        regime = build_market_regime_facts(None)
        candidates = []
        symbol_counts: Counter[str] = Counter()
        contract_counts: Counter[int] = Counter()
        for entry in watchlist:
            symbol = getattr(entry, "symbol", None)
            if not isinstance(symbol, str) or not symbol.strip():
                continue
            symbol_key = symbol.strip().upper()
            symbol_counts[symbol_key] += 1
            con_id = getattr(entry, "con_id", None)
            if type(con_id) is int and con_id > 0:
                contract_counts[con_id] += 1
            else:
                con_id = None
            candidates.append((entry, symbol, symbol_key, con_id))

        intents: List[TradeIntent] = []
        for entry, symbol, symbol_key, con_id in candidates:
            duplicate_symbol = symbol_counts[symbol_key] > 1
            duplicate_contract = con_id is not None and contract_counts[con_id] > 1
            if duplicate_symbol or duplicate_contract:
                reason = "DUPLICATE_WATCHLIST_SYMBOL" if duplicate_symbol else "DUPLICATE_WATCHLIST_CONTRACT"
                print(f"[MEAN_REVERSION][EVAL] symbol={symbol} decision=SKIP reason={reason}")
                continue
            snapshot = snapshots.get(symbol)
            facts = build_scanner_facts(
                entry,
                snapshot,
                timestamp_utc=timestamp_utc,
                session_label=session_label,
            )
            decision = self._policy.evaluate_symbol(facts, regime)
            intent = policy_decision_to_model_intent(
                decision,
                facts=facts,
                strategy_name=self.name,
                trader_type=self.trader_type,
                data_quality_flags=getattr(entry, "data_quality_flags", None),
            )
            if intent is not None:
                intents.append(intent)
                print(
                    "[MEAN_REVERSION][SIGNAL] "
                    f"symbol={symbol} side={intent.direction} stop={intent.stop_loss_price} "
                    f"target={intent.take_profit_price}"
                )
            else:
                print(
                    "[MEAN_REVERSION][EVAL] "
                    f"symbol={symbol} decision=SKIP reason={decision.reason}"
                )

        if mode == RunMode.READ_ONLY:
            print(
                "[MEAN_REVERSION][ORDERS] HARD_DISABLED mode=READ_ONLY "
                f"signals={len(intents)}"
            )
        elif mode == RunMode.PAPER:
            print("[MEAN_REVERSION][ORDERS] intents_ready mode=PAPER")
        elif mode == RunMode.LIVE:
            print("[MEAN_REVERSION][ORDERS] intents_ready mode=LIVE")
        else:
            print("[MEAN_REVERSION][ORDERS] intents_ready mode=SIM")
        print(
            "[MEAN_REVERSION][SUMMARY] "
            f"considered={len(candidates)} signals={len(intents)}"
        )
        return intents
