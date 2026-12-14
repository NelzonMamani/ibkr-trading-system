from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from src.strategies.pairs_divergence_reversion.economic import EconomicTerms, ETFReference
from src.strategies.pairs_divergence_reversion.economic_replay import open_usd_parity
from src.strategies.pairs_divergence_reversion.paired_replay import LegQuote, ShortLocate, close_pair

T = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
H = timedelta(hours=1)
L = LegQuote(1, T, 104, 105, 50, 50)
R = LegQuote(2, T, 49, 50, 50, 50)
TERMS = EconomicTerms("SHARE_CLASS_PARITY", "1", "2", T, T, T+H, 2, True)
LOC = ShortLocate(1, T, T+H, 10, .05)


def entry(**changes):
    args = dict(left=L, right=R, terms=TERMS, left_currency="USD", right_currency="USD",
                left_shares=10, as_of=T, costs_bps=10, minimum_net_bps=10,
                locate=LOC, fee_per_share=.01)
    return open_usd_parity(**(args | changes))


def test_same_quotes_determine_direction_depth_and_fill():
    opened = entry()
    assert (opened.position.left.shares, opened.position.right.shares) == (-10, 20)
    end = close_pair(opened.position, replace(L, bid=99, ask=100, stamp=T+H),
                     replace(R, bid=50, ask=51, stamp=T+H), as_of=T+H)
    assert end.left_pnl == 40 and end.right_pnl == 0 and 39 < end.net_pnl < 40


def test_etf_valuation_and_adr_ratio():
    refs = tuple(ETFReference(str(i), "IDX", "USD", 1, nav, T) for i, nav in [(1,100),(2,50)])
    assert entry(terms=replace(TERMS, family="SAME_BENCHMARK_ETF_BASIS", right_units_per_left=1),
                 etf_references=refs).position.right.shares == 20
    assert entry(terms=replace(TERMS, family="ADR_LOCAL_PARITY")) is not None


@pytest.mark.parametrize("changes", [dict(right_currency="GBP"), dict(left_shares=9,
    terms=replace(TERMS, right_units_per_left=1.5)), dict(costs_bps=1000),
    dict(right=replace(R,ask_size=19)), dict(locate=replace(LOC,con_id=2)),
    dict(terms=replace(TERMS,left="2",right="1"))])
def test_bad_entry(changes):
    assert entry(**changes) is None
