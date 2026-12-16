from dataclasses import dataclass
from math import isfinite
from typing import Dict, List


@dataclass
class StrategyPerformanceSnapshot:
    strategy_name: str
    attempts: int
    opened: int
    blocked: int
    closed: int
    total_trades: int
    wins: int
    losses: int
    flats: int
    gross_pnl: float
    net_pnl: float
    total_commissions: float

    @property
    def win_rate(self) -> float:
        return self.wins / self.total_trades if self.total_trades else 0.0


class StrategyPerformanceTracker:
    """
    In-memory tracker that aggregates closed trade events by strategy.

    This tracker is intentionally deterministic and side-effect free, relying
    only on the event payloads provided to `record_trade_close`.
    """

    def __init__(self) -> None:
        self._by_strategy: Dict[str, Dict[str, float | int]] = {}

    def record_trade_attempt(self, strategy_name: str) -> None:
        bucket = self._bucket_for(strategy_name)
        bucket["attempts"] += 1

    def record_trade_open(self, event_payload: dict) -> None:
        if not isinstance(event_payload, dict):
            return
        bucket = self._bucket_for(str(event_payload.get("strategy_name") or "UNKNOWN"))
        bucket["opened"] += 1

    def record_trade_blocked(self, event_payload: dict) -> None:
        if not isinstance(event_payload, dict):
            return
        bucket = self._bucket_for(str(event_payload.get("strategy_name") or "UNKNOWN"))
        bucket["blocked"] += 1

    def record_trade_close(self, event_payload) -> None:
        if not isinstance(event_payload, dict):
            return

        strategy_name = str(event_payload.get("strategy_name") or "UNKNOWN")
        # TradeOutcomeFactory has already applied commission to its net result.
        # Older strategy events supply only a pre-commission realised amount.
        net = event_payload.get("net_realised_pnl")
        gross = event_payload.get("gross_realised_pnl")
        if net is None and gross is None:
            gross = event_payload.get("realised_pnl")
            if gross is None:
                gross = event_payload.get("pnl")
        commission = event_payload.get("commission", 0.0)
        if any(isinstance(v, bool) for v in (net, gross, commission)):
            return
        try:
            fee = round(float(commission), 4)
            if net is None:
                gross_value = round(float(gross), 2)
                net_value = round(gross_value - fee, 2)
            else:
                net_value = round(float(net), 2)
                gross_value = (round(float(gross), 2) if gross is not None
                               else round(net_value + fee, 2))
        except (TypeError, ValueError, OverflowError):
            return
        if not all(isfinite(v) for v in (gross_value, net_value, fee)):
            return
        # When both values are authoritative, reject contradictory accounting
        # instead of silently recording a bucket whose gross-fees != net.
        if gross is not None and net is not None and round(gross_value - fee, 2) != net_value:
            return
        bucket = self._bucket_for(strategy_name)
        bucket["closed"] += 1
        bucket["total_trades"] += 1
        bucket["gross_pnl"] += gross_value
        bucket["total_commissions"] += fee
        bucket["net_pnl"] += net_value
        if net_value > 0:
            bucket["wins"] += 1
        elif net_value < 0:
            bucket["losses"] += 1
        else:
            bucket["flats"] += 1

    def snapshot(self) -> List[StrategyPerformanceSnapshot]:
        snapshots = [
            StrategyPerformanceSnapshot(
                strategy_name=strategy_name,
                attempts=bucket["attempts"],
                opened=bucket["opened"],
                blocked=bucket["blocked"],
                closed=bucket["closed"],
                total_trades=bucket["total_trades"],
                wins=bucket["wins"],
                losses=bucket["losses"],
                flats=bucket["flats"],
                gross_pnl=bucket["gross_pnl"],
                net_pnl=bucket["net_pnl"],
                total_commissions=bucket["total_commissions"],
            )
            for strategy_name, bucket in self._by_strategy.items()
        ]
        return sorted(snapshots, key=lambda snap: snap.strategy_name)

    def _bucket_for(self, strategy_name: str) -> Dict[str, float | int]:
        return self._by_strategy.setdefault(
            strategy_name,
            {
                "attempts": 0,
                "opened": 0,
                "blocked": 0,
                "closed": 0,
                "total_trades": 0,
                "wins": 0,
                "losses": 0,
                "flats": 0,
                "gross_pnl": 0.0,
                "net_pnl": 0.0,
                "total_commissions": 0.0,
            },
        )
