"""Evaluate recorded, normalized P13 observations through StrategyRunner in SIM.

Keep one StrategyRunner across chronological calls to preserve session deduplication.
The order of variants is the caller's priority when multiple patterns qualify together.
"""

from datetime import datetime
from typing import Sequence

from src.config.runtime_config import RunMode
from src.domain.market_snapshot import MarketSnapshot
from src.ibkr.market_data_client import HistoricalDataResult
from src.models.data_models import TradeIntent
from src.strategies.common.intraday_replay import IntradayReplayCandidate
from src.strategies.volatility_contraction_breakout import strategy as p13
from src.strategies.volatility_contraction_breakout.weekly_base import WEEKLY_VARIANTS
from src.strategy.strategy_runner import StrategyRunner


_INTRADAY = {
    "range_break": p13.VolatilityContractionReplayCandidate,
    "range_expansion": p13.VolatilityCoilExpansionReplayCandidate,
    "BANDWIDTH": p13.VolatilityBandWidthReplayCandidate,
    "KELTNER": p13.VolatilityKeltnerReplayCandidate,
    "compression_coil": p13.VolatilityCompressionCoilReplayCandidate,
    "inside_bar": p13.VolatilityInsideBarReplayCandidate,
    "bull_flag": p13.VolatilityBullFlagReplayCandidate,
    "tight_flag": p13.VolatilityTightFlagReplayCandidate,
    "flag_reclaim": p13.VolatilityFlagReclaimReplayCandidate,
}
_SHAPES = {"progressive_vcp", "ascending_triangle", "pennant"}
_DAILY = {"NR4", "NR7", "ID_NR4", "ID_NR7", "INSIDE_DAY", "DAILY_VCP"} | WEEKLY_VARIANTS


def replay_observation(
    runner: StrategyRunner, receipt: IntradayReplayCandidate, quote: MarketSnapshot,
    assessed_at: datetime, *, variants: Sequence[str], reference_bars: int,
    maximum_compression_ratio: float, formation_bars: int = 6,
    daily_history: HistoricalDataResult | None = None,
) -> list[TradeIntent]:
    """Submit one observed symbol and its requested detectors. Never contacts a broker."""
    if isinstance(variants, str) or not variants:
        raise ValueError("Supply an ordered sequence of P13 variants")
    if assessed_at.utcoffset() is None:
        raise ValueError("Supply a timezone-aware replay clock")
    common = dict(candidate=receipt.candidate, history=receipt.history,
                  target_r=receipt.target_r, maximum_hold=receipt.maximum_hold)
    intraday = dict(**common, reference_bars=reference_bars,
                    maximum_compression_ratio=maximum_compression_ratio)
    candidates = []
    for variant in variants:
        if variant in _INTRADAY:
            candidates.append(_INTRADAY[variant](**intraday))
        elif variant in _SHAPES:
            candidates.append(p13.VolatilityShapeReplayCandidate(
                **intraday, shape=variant, formation_bars=formation_bars))
        elif variant in _DAILY:
            if daily_history is None:
                raise ValueError(f"{variant} requires a completed adjusted daily history receipt")
            if variant == "DAILY_VCP":
                candidates.append(p13.DailyVcpReplayCandidate(**common, daily_history=daily_history))
            else:
                candidates.append(p13.NarrowDayReplayCandidate(**common, daily_history=daily_history, variant=variant))
        else:
            raise ValueError(f"Unknown P13 variant {variant!r}")
    return runner.process(
        strategy_key="volatility_contraction_breakout", watchlist=candidates,
        snapshots={receipt.symbol: quote}, session_label="RTH", timestamp_utc=assessed_at.isoformat(),
        mode=RunMode.SIM, session_phase="RTH_OPEN",
    )
