from dataclasses import replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import pytest
from src.strategies.regime_adaptive_meta_allocator.market_regimes import METHODS, MarketDay, MarketPanel, VolIndexClose, ClosingDepth, classify


def market_fixture(method, desired='RISK_ON', *, as_of=None):
    """Causal inputs for both directions of each classifier; dates represent supplied toy schedule."""
    ny = ZoneInfo('America/New_York')
    if as_of is None:
        as_of = datetime(2026, 11, 2, 9, 35, tzinfo=ny)
    t = as_of.astimezone(ny).replace(hour=16,minute=0,second=0,microsecond=0)
    if t >= as_of:
        t -= timedelta(days=1)
    closes = []
    while len(closes)<252:
        if t.weekday()<5:
            closes.append(t)
        t -= timedelta(days=1)
    closes.reverse()
    direction = 1 if desired == 'RISK_ON' else -1
    days = []
    for i, t in enumerate(closes):
        sign = 1 if i%2 else -1
        moves = .0002*sign
        drift = .003*direction
        if method in ('VOLATILITY_LEVEL','DOWNSIDE_VOLATILITY','IMPLIED_REALIZED_SPREAD'):
            moves = sign*(.003 if direction>0 else .03)
        if method == 'VOLATILITY_ACCELERATION':
            moves = sign*(.008 if i<232 else (.005 if direction>0 else .02))
        unit = .003 if i<232 else .009
        if method == 'CORRELATION_CONTAGION' and direction<0:
            peers = tuple((j,drift + sign*.002*j) for j in (1,2,3))
        else:
            peers = ((1,drift + sign*unit),(2,drift - sign*unit),
                     (3,drift + unit*(1 if i%4 in (0,1) else -1)))
        days.append(MarketDay(t,t+timedelta(seconds=1), drift+moves, peers))
    vols = tuple(VolIndexClose(symbol,"SPX",closes[-1],days[-1].known_at,val,"simulation")
                 for symbol, val in (("VIX", 18 if direction > 0 else 24),("VIX3M",21)))
    depth = []
    for row in days[-21:]:
        stressed = row.at == closes[-1] and direction<0
        for cid in (1,2,3):
            depth.append(ClosingDepth(cid,row.at,row.known_at,99.99,100.04 if stressed else 100.01,
                                      30 if stressed else 100,40 if stressed else 100,"simulation"))
    return MarketPanel(99,frozenset({1,2,3}),closes[0]-timedelta(days=3),'simulation',
                       tuple(closes),closes[0]-timedelta(days=3),tuple(days),"SPX",vols,tuple(depth)),as_of


@pytest.mark.parametrize('method', sorted(METHODS))
@pytest.mark.parametrize('desired',['RISK_ON','RISK_OFF'])
def test_synthetic_regime(method, desired):
    panel,now = market_fixture(method,desired)
    assert classify(method,panel,as_of=now)==desired


@pytest.mark.parametrize('fault',['late_last','missing','reorder','survivorship','incomplete','future_schedule'])
def test_invalid_or_unavailable_panel(fault):
    p,now = market_fixture('BREADTH_PARTICIPATION')
    d = p.days
    if fault=='late_last':
        p=replace(p,days=d[:-1]+(replace(d[-1],known_at=now+timedelta(seconds=1)),))
    elif fault=='missing':
        p=replace(p,days=d[:-2]+d[-1:])
    elif fault=='reorder':
        p=replace(p,days=d[:-2]+(d[-1],d[-2]))
    elif fault=='survivorship':
        p=replace(p,membership_known_at=now)
    elif fault=='future_schedule':
        p=replace(p,schedule_known_at=now+timedelta(seconds=1))
    else:
        p=replace(p,days=d[:-1]+(replace(d[-1],peer_returns=d[-1].peer_returns[:2]),))
    assert classify('BREADTH_PARTICIPATION',p,as_of=now) is None


def test_drawdown_has_distinct_entry_and_recovery_boundaries():
    p,now=market_fixture('DRAWDOWN_RECOVERY')
    rows=tuple(replace(d,benchmark_return=0.) for d in p.days[:-2])
    fallen=replace(p.days[-2],benchmark_return=-.20)
    partial=replace(p.days[-1],benchmark_return=.10)
    assert classify('DRAWDOWN_RECOVERY',replace(p,days=rows+(fallen,partial)),as_of=now)=='RISK_OFF'
    assert classify('DRAWDOWN_RECOVERY',replace(p,days=rows+(fallen,replace(partial,benchmark_return=.22))),as_of=now)=='RISK_ON'


@pytest.mark.parametrize('method',['VIX_TERM_STRUCTURE','IMPLIED_REALIZED_SPREAD','QUOTED_LIQUIDITY_STRESS'])
def test_supplemental_feed_cannot_be_substituted_or_released_later(method):
    p,now=market_fixture(method)
    if method=='QUOTED_LIQUIDITY_STRESS':
        assert classify(method,replace(p,liquidity=p.liquidity[:-1]),as_of=now) is None
        p=replace(p,liquidity=p.liquidity[:-1]+(replace(p.liquidity[-1],known_at=now+timedelta(days=1)),))
    else:
        assert classify(method,replace(p,benchmark_symbol='OTHER'),as_of=now) is None
        p=replace(p,vol_quotes=(replace(p.vol_quotes[0],known_at=now+timedelta(days=1)),)+p.vol_quotes[1:])
    assert classify(method,p,as_of=now) is None


def test_unbounded_integer_feed_values_rejected():
    panel,now = market_fixture('VIX_TERM_STRUCTURE')
    bad_quote = replace(panel.vol_quotes[0],points=10**1000)
    assert classify('VIX_TERM_STRUCTURE',replace(panel,vol_quotes=(bad_quote,)+panel.vol_quotes[1:]),as_of=now) is None
    def bad(size):
        return replace(panel,liquidity=(replace(panel.liquidity[0],bid_shares=size),)+panel.liquidity[1:])
    assert classify('QUOTED_LIQUIDITY_STRESS',bad(10**1000),as_of=now) is None


@pytest.mark.parametrize("method", ["VIX_TERM_STRUCTURE", "IMPLIED_REALIZED_SPREAD"])
def test_refuses_non_string_current_volatility_symbol(method):
    panel, now = market_fixture(method)
    assert classify(method, panel, as_of=now) == "RISK_ON"
    malformed = replace(panel.vol_quotes[0], symbol=["VIX"])
    damaged = replace(panel, vol_quotes=(malformed, *panel.vol_quotes))
    assert classify(method, damaged, as_of=now) is None


@pytest.mark.parametrize("method", ["VIX_TERM_STRUCTURE", "IMPLIED_REALIZED_SPREAD"])
def test_ignores_future_older_and_unrelated_volatility_quotes(method):
    panel, now = market_fixture(method)
    quote = panel.vol_quotes[0]
    future = replace(quote, symbol=["VIX"], known_at=now + timedelta(seconds=1))
    prior_close = panel.days[-2]
    older = replace(quote, symbol=["VIX"], at=prior_close.at, known_at=prior_close.known_at)
    unrelated = replace(quote, symbol="OTHER")
    augmented = replace(panel, vol_quotes=(future, older, unrelated, *panel.vol_quotes))
    assert classify(method, augmented, as_of=now) == "RISK_ON"
