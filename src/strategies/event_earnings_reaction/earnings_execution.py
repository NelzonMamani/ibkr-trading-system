"""Earnings-specific event invalidation for cash-funded equity replay."""
from dataclasses import dataclass
from datetime import datetime
from src.strategies.common.equity_replay_store import BorrowLocate, EquityReplayStore, _clock
from src.strategies.common.intraday_replay import aware_time
from .strategy_policy_v2 import POLICY_V2

@dataclass(frozen=True)
class EventCorrection:
    con_id: int
    event_id: str
    known_at: datetime
    source: str
    reason: str  # WITHDRAWN or MATERIAL_CORRECTION


@dataclass(frozen=True)
class SubsequentEarnings:
    con_id: int
    symbol: str
    prior_event_id: str
    event_id: str
    released_at: datetime
    observed_at: datetime
    source: str



class EarningsStore(EquityReplayStore):
    strategy_name = "EventEarningsReactionStrategy"
    event_key = "earnings_event_id"
    policy = POLICY_V2

    def _revision_exit(self,p,revision,as_of):
        reason,reason_at=None,None
        if (not reason and isinstance(revision,EventCorrection) and revision.con_id==p['cid']
                and revision.event_id==p['event'] and revision.reason in ('WITHDRAWN','MATERIAL_CORRECTION')
                and isinstance(revision.source,str) and revision.source.strip() and _clock(revision.known_at)
                and aware_time(p['entered'])<=revision.known_at<=as_of):
            reason=revision.reason
            reason_at=revision.known_at
        elif (not reason and isinstance(revision,SubsequentEarnings)
                and revision.con_id==p['cid'] and revision.symbol==p['symbol']
                and revision.prior_event_id==p['event'] and revision.event_id!=p['event']
                and isinstance(revision.event_id,str) and revision.event_id.strip()
                and isinstance(revision.source,str) and revision.source.strip()
                and _clock(revision.released_at) and _clock(revision.observed_at)
                and aware_time(p['entered'])<revision.released_at<=revision.observed_at<=as_of):
            reason='NEXT_EARNINGS'
            reason_at=revision.observed_at
        return reason,reason_at
