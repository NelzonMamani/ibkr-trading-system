"""Run an explicitly synthetic P17 weekday setup and its partial, costed exit."""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone


def synthetic_inputs():
    from src.domain.market_snapshot import MarketSnapshot
    from src.strategies.time_based_seasonality.calendar_windows import CalendarRule, CalendarSchedule
    from src.strategies.time_based_seasonality.edge import MatchedOccurrence, ReturnWindow, SeasonalStudy
    from src.strategies.time_based_seasonality.intraday_clock import ClockPrice
    from src.strategies.time_based_seasonality.signal import CalendarSelection, PriceConfirmation, SeasonalCandidate

    cid, symbol = 101, "DEMO"
    minute = timedelta(minutes=1)
    opening = datetime(2026, 12, 7, 14, 30, tzinfo=timezone.utc)
    closing = opening + timedelta(hours=6,minutes=30)
    decided = opening
    first = date(2026,12,1)
    days = [first + timedelta(days=i) for i in range(31)]
    schedule = CalendarSchedule(opening-timedelta(days=31),
                                tuple((d,d.weekday()<5 and d!=date(2026,12,25)) for d in days))
    def occurrence(year):
        # Matched synthetic Mondays/Tuesdays, same duration, registered before holdout.
        start = datetime(year, 2, 1, 14, 30, tzinfo=timezone.utc)
        start += timedelta(days=(-start.weekday())%7)
        control = start+timedelta(days=1)
        return MatchedOccurrence(ReturnWindow(start,start+(closing-opening),100,101,start+(closing-opening)),
                                 ReturnWindow(control,control+(closing-opening),100,100,control+(closing-opening)))

    split = datetime(2019,1,1,tzinfo=timezone.utc)
    study = SeasonalStudy(cid,"SF_TIME_BASED_SEASONALITY/WEEKDAY:0",split,split,
                          tuple(occurrence(y) for y in range(2013,2019)),
                          tuple(occurrence(y) for y in range(2019,2026)),1,5)
    rule = CalendarRule("WEEKDAY",0)
    selection = CalendarSelection(rule,schedule,opening,closing)
    marks = tuple(ClockPrice(cid,opening+(i-5)*minute,opening+(i-5)*minute,p)
                  for i,p in enumerate((99.,99.2,99.5,99.8),start=1))
    candidate = SeasonalCandidate(symbol,cid,selection,study,PriceConfirmation(marks))
    entry = MarketSnapshot(symbol,100.,100.01,100.,decided,con_id=cid,bid_size=10,ask_size=10,
                           snapshot_complete=True,market_timestamp_utc=decided,received_at_utc=decided,
                           source="SYNTHETIC")
    return candidate, entry


def synthetic_demo():
    from src.config.runtime_config import RunMode
    from src.strategies.time_based_seasonality.seasonal_replay import open_seasonal, manage_seasonal
    from src.strategies.time_based_seasonality.strategy import TimeBasedSeasonalityStrategy

    candidate, entry = synthetic_inputs()
    symbol = candidate.symbol
    decided = entry.asof_utc
    minute = timedelta(minutes=1)
    strategy = TimeBasedSeasonalityStrategy()
    intents = strategy.process_watchlist(watchlist=[candidate],snapshots={symbol:entry},session_label="RTH",
                                         timestamp_utc=decided.isoformat(),mode=RunMode.SIM,session_phase="RTH_OPEN")
    if len(intents) != 1:
        raise RuntimeError("Demo seasonal selection did not yield one intent")
    position = open_seasonal(intents[0],entry,cash=2000,max_risk=10,fee_per_share=.01,as_of=decided)
    if position is None:
        raise RuntimeError("Demo intent did not qualify for synthetic fill")
    # Stagger two executable bid receipts to show a partially filled stop and its unwind.
    for i, size in enumerate((1,10),start=1):
        at = decided+i*minute
        bid = position.stop-.1
        mark = replace(entry,asof_utc=at,market_timestamp_utc=at,received_at_utc=at,
                       bid=bid,ask=bid+.02,bid_size=size)
        position = manage_seasonal(position,mark,as_of=at)
    return dict(evidence="SYNTHETIC_OFFLINE_ONLY_NO_EMPIRICAL_PERFORMANCE",broker_orders=0,
                setup=intents[0].setup_family_id,shares_entered=position.initial_shares,
                remaining_shares=position.shares,exit_reason=position.exit_reason,
                net_pnl=round(position.net_realized,6))


