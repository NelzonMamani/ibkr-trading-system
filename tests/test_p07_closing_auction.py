from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.power_hour.auction import AuctionObservation, ClosingAuctionEvidence, METHODS
from src.strategies.power_hour.strategy import PowerHourResearchCandidate
from test_opening_drive_strategy_modes import measured_opening
from test_power_hour_replay import _replay, _run


def case(measured_opening, monkeypatch, method, side, early=False, minutes=5, listing="NYSE"):
    original, quote, now, close = _replay(measured_opening, monkeypatch, early_close=early,
                                          minutes_before_close=minutes)
    long = side == "LONG"
    time = original.history.bars[-1].timestamp
    signed = "BUY" if long else "SELL"
    first_side = ("SELL" if long else "BUY") if method == "CLOSING_IMBALANCE_FLIP" else signed
    a = AuctionObservation(101,time+timedelta(seconds=30),time+timedelta(seconds=31),
                           first_side,1200,10000,10.20)
    b = AuctionObservation(105,time+timedelta(seconds=50),time+timedelta(seconds=51),
                           signed,2400 if method == "CLOSING_IMBALANCE_BUILD" else 1300,
                           10000,10.25 if long else 10.15)
    receipt = ClosingAuctionEvidence(original.symbol,original.candidate.con_id,listing,
                                     "NYSE_PILLAR_IMBALANCES" if listing == "NYSE" else "NASDAQ_NOII",
                                     "CLOSING",close,a,b)
    bars = [Candle(10.2,10.30,9.70,10.20,1000,b.timestamp) for b in original.history.bars[:-1]]
    bars.append(Candle(10.25,10.45,10.23,10.40,1500,time))
    if not long:
        bars = [Candle(20-b.open,20-b.low,20-b.high,20-b.close,b.volume,b.timestamp) for b in bars]
    p = bars[-1].close
    identity = replace(original.history.contract_identity,primary_exchange=listing)
    history = replace(original.history,bars=tuple(bars),contract_identity=identity,dispatched_contract_identity=identity)
    entry = PowerHourResearchCandidate(original.candidate,history,1.,original.maximum_hold,6,method,side,auction=receipt)
    return entry, replace(quote,last=p,bid=p-.005,ask=p+.005), now


@pytest.mark.parametrize("method", sorted(METHODS))
@pytest.mark.parametrize("side", ["LONG","SHORT"])
@pytest.mark.parametrize("early,listing", [(False,"NASDAQ"),(True,"NYSE")])
def test_closing_imbalance_price_confirmation(measured_opening,monkeypatch,method,side,early,listing):
    entry,quote,now = case(measured_opening,monkeypatch,method,side,early,listing=listing)
    intent, = _run(StrategyRunner(),entry,quote,now)
    assert intent.direction == side and intent.setup_family_id == "SF_POWER_HOUR_EXPANSION"


@pytest.mark.parametrize("fault", ["wrong_feed","foreign_listing","future","wrong_close","stale","ordering",
                                  "wrong_side","early_publication","late_entry","no_feed","wrong_type","low_ratio"])
def test_closing_imbalance_rejects_bad_evidence(measured_opening,monkeypatch,fault):
    entry,quote,now = case(measured_opening,monkeypatch,"CLOSING_IMBALANCE_BUILD","LONG",
                          minutes={"early_publication":11,"late_entry":1}.get(fault,5))
    r = entry.auction
    bad = {"wrong_feed":replace(r,feed="NASDAQ_NOII"),"foreign_listing":replace(r,listing="NASDAQ",feed="NASDAQ_NOII"),
           "future":replace(r,latest=replace(r.latest,received=now+timedelta(seconds=1))),
           "wrong_close":replace(r,auction_close=r.auction_close+timedelta(days=1)),
           "stale":replace(r,latest=replace(r.latest,published=r.earlier.published+timedelta(seconds=5))),
           "ordering":replace(r,latest=replace(r.latest,sequence=r.earlier.sequence)),
           "wrong_side":replace(r,latest=replace(r.latest,buy_or_sell="SELL")),
           "wrong_type":replace(r,auction_kind="OPENING"),
           "low_ratio":replace(r,latest=replace(r.latest,paired_shares=50000)),
           "no_feed":None}.get(fault,r)
    assert _run(StrategyRunner(),replace(entry,auction=bad),quote,now) == []
