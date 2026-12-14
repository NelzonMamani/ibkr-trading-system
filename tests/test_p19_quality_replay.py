from datetime import date, datetime, timedelta, timezone
from dataclasses import replace
import pytest
from src.domain.market_snapshot import MarketSnapshot
from src.models.data_models import TradeIntent
from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.long_horizon_quality_compounder.strategy import AnnualFilingFact, IssuerProfitabilityReplayCandidate
from src.strategies.long_horizon_quality_compounder.quality_replay import open_quality, review_quality

T = datetime(2026,1,5,15,tzinfo=timezone.utc)
S = timedelta(seconds=1)


def idea(t=T):
    return TradeIntent('XYZ','LONG','LongHorizonQualityCompounderStrategy',0,'Test',
                       synthetic=True,stop_loss_price=90,
                       setup_metadata={'con_id':7,'issuer_cik':23,'decision_at':t,'max_price':102})


def quote(t, bid=100, ask=101, depth=20):
    return MarketSnapshot('XYZ',bid,ask,bid,t,market_timestamp_utc=t,
                          con_id=7,snapshot_complete=True,ask_size=depth,bid_size=depth)


def open_pos(depth=20, **options):
    params=dict(cash=10000, max_risk=100, fee_per_share=.05,as_of=T)
    return open_quality(idea(),quote(T,depth=depth), **(params | options))


def filing(year,profit):
    end = date(year,12,31)
    day = date(year+1,3,1)
    accession=f'0000000023-{year%100:02d}-000007'
    gross = AnnualFilingFact(23,accession,'us-gaap:GrossProfit','USD',profit,'10-K',day,end,date(year,1,1))
    assets = AnnualFilingFact(23,accession,'us-gaap:Assets','USD',100,'10-K',day,end)
    return IssuerProfitabilityReplayCandidate(CandidateIdentity('XYZ',con_id=7,sec_type='STK',currency='USD'),
                                              23,'XYZ',gross,assets)


def test_open_weight_risk_and_cash():
    assert open_pos().shares == 7
    assert open_pos(max_risk=23).shares == 2
    assert open_pos(cash=3) is None
    assert open_pos(max_weight=.09) is None


@pytest.mark.parametrize('bad',[{'con_id':99},{'data_quality_flags':('STALE',)},{'ask':103},{'bid':89}])
def test_bad_entry_or_valuation_rejected(bad):
    assert open_quality(idea(),replace(quote(T),**bad),cash=2000,max_risk=100,fee_per_share=0,as_of=T) is None


def test_hold_and_add_need_fresh_confirmed_decision():
    p=open_pos(depth=2)
    assert review_quality(p,quote(T+S),as_of=T+S,idea=idea()).shares == 2
    assert review_quality(p,quote(T+S),as_of=T+S,idea=idea(T+2*S)).shares == 2
    filled=review_quality(p,quote(T+S),as_of=T+S,idea=idea(T+S))
    assert filled.shares == 7
    assert review_quality(filled,quote(T+S),as_of=T+S,idea=idea(T+S)) == filled


def test_partial_stop_retains_reason_and_cash_matches_fees():
    p=open_pos()
    first=review_quality(p,quote(T+S,80,81,3),as_of=T+S)
    assert (first.shares,first.exit_reason)==(4,'STOP')
    closed=review_quality(first,quote(T+2*S),as_of=T+2*S,idea=idea(T+2*S))
    assert closed.shares == 0
    assert closed.net_realized==pytest.approx(closed.cash-closed.starting_cash)
    assert closed.sale_proceeds==pytest.approx(3*79.95+4*99.95)


def test_filing_deterioration_needs_three_public_consecutive_annuals():
    p=open_pos()
    reports=tuple(filing(y,n) for y,n in [(2023,50),(2024,45),(2025,35)])
    assert review_quality(p,quote(T+S),as_of=T+S,thesis=reports).shares == p.shares
    t=T+timedelta(days=70)
    for invalid in [reports[:2],reports[:-1]+(filing(2025,44),),
                    reports[:-1]+(filing(2026,34),),reports[:-1]+(None,)]:
        assert review_quality(p,quote(t),as_of=t,thesis=invalid).shares == p.shares
    done=review_quality(p,quote(t),as_of=t,thesis=reports)
    assert done.shares == 0 and done.exit_reason == 'FUNDAMENTAL_DETERIORATION'


def test_restarted_campaign_does_not_repeat_entry_or_partial_exit(tmp_path):
    import sqlite3
    from src.strategies.long_horizon_quality_compounder.quality_store import QualityStore
    db = tmp_path / 'replay.sqlite'
    params=dict(cash=10000, max_risk=100, fee_per_share=.05, as_of=T)
    store = QualityStore(db)
    p = store.enter(idea(),quote(T),**params)
    assert QualityStore(db).enter(idea(),quote(T),**params) == p
    hit = quote(T+S,80,81,3)
    partial = QualityStore(db).review(hit, as_of=T+S)
    assert partial.shares == 4 and partial.exit_reason == 'STOP'
    new = QualityStore(db)
    assert new.review(hit, as_of=T+S) == partial
    done = new.review(quote(T+2*S),as_of=T+2*S,idea=idea(T+2*S))
    assert QualityStore(db).position() == done
    assert QualityStore(db).enter(idea(),quote(T),**params) == done
    assert done.shares == 0 and done.net_realized == pytest.approx(done.cash-done.starting_cash)
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT shares FROM p19_campaign_fills ORDER BY seq").fetchall() == [(7,),(-3,),(-4,)]


def test_portfolio_exposure_daily_lock_and_settlement():
    from src.strategies.long_horizon_quality_compounder.quality_portfolio import QualityBook, step_quality_book
    t=T.replace(hour=14, minute=30)
    def market(i,stamp,bid=100,ask=101):
        return replace(quote(stamp,bid,ask),con_id=i,symbol='XYZ'+str(i))
    book=QualityBook(10000)
    names=range(1,8)
    for i in names:
        stamp=t+i*S
        frame={cid:market(cid,stamp) for cid in names}
        candidate=replace(idea(stamp),symbol='XYZ'+str(i),setup_metadata={
            'decision_at':stamp,'issuer_cik':10+i,'con_id':i,'max_price':102})
        book=step_quality_book(book,frame,con_id=i,as_of=stamp,idea=candidate)
    assert len(book.campaigns) == 6 and all(p.shares == 7 for p in book.campaigns)
    stamp=t+20*S
    prices={cid:market(cid,stamp,85,86) for cid in names}
    reduced=step_quality_book(book,prices,con_id=1,as_of=stamp,sale_settles_at=stamp+timedelta(days=1))
    assert reduced.day_locked and reduced.campaigns[0].shares == 0
    assert reduced.settlements == ((stamp+timedelta(days=1),595),)
    # A recovered same-day mark cannot reset the loss lock.
    later=stamp+S
    prices={cid:market(cid,later) for cid in names}
    candidate=replace(idea(later),symbol='XYZ7',setup_metadata={'decision_at':later,'issuer_cik':17,'con_id':7,'max_price':102})
    blocked=step_quality_book(reduced,prices,con_id=7,as_of=later,idea=candidate)
    assert blocked.day_locked and len(blocked.campaigns) == 6


def test_foreign_issuer_same_contract_cannot_change_existing_position():
    p=open_pos(depth=2)
    t=T+S
    wrong=replace(idea(t),setup_metadata=idea(t).setup_metadata | {'issuer_cik':99})
    assert review_quality(p,quote(t),as_of=t,idea=wrong).shares == 2
    t=T+timedelta(days=70)
    foreign=[]
    for year,n in [(2023,50),(2024,45),(2025,35)]:
        row=filing(year,n)
        foreign.append(replace(row,issuer_cik=99,gross_profit=replace(row.gross_profit,issuer_cik=99),
                               assets=replace(row.assets,issuer_cik=99)))
    assert review_quality(p,quote(t),as_of=t,thesis=foreign).shares == 2


def test_two_issuer_restart_lock_settlement_and_duplicate_orders(tmp_path):
    import sqlite3
    from src.strategies.long_horizon_quality_compounder.quality_store import QualityBookStore
    db=tmp_path/'account.sqlite'
    def restart():
        return QualityBookStore(db,initial_cash=10000)
    t=T.replace(hour=14,minute=30)
    def frame(stamp,bid=100,depth=20):
        return {i:replace(quote(stamp,bid,bid+1,depth),symbol=str(i),con_id=i) for i in (7,8)}
    def buy(cid,stamp):
        return replace(idea(stamp),symbol=str(cid),setup_metadata={
            'decision_at':stamp,'issuer_cik':cid,'con_id':cid,'max_price':102})
    for i,cid in enumerate([7,8]):
        stamp=t+i*S
        restart().step(frame(stamp),con_id=cid,as_of=stamp,idea=buy(cid,stamp))
    assert [p.shares for p in restart().book().campaigns]==[7,7]
    stamp=t+3*S
    prices=frame(stamp,80,2)
    due=stamp+timedelta(days=1)
    first=restart().step(prices,con_id=7,as_of=stamp,sale_settles_at=due)
    assert first.day_locked and first.campaigns[0].exit_reason=='STOP'
    assert first.settlements==((due,160),)
    second=restart().step(prices,con_id=8,as_of=stamp,sale_settles_at=due)
    assert second.campaigns[1].shares == 5
    assert second.settlements==((due,160),(due,160))
    assert restart().step(prices,con_id=7,as_of=stamp,sale_settles_at=due)==second
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT shares FROM p19_book_receipt ORDER BY assessed,contract").fetchall()==[(7,),(7,),(-2,),(-2,)]
    with pytest.raises(ValueError):
        QualityBookStore(db,initial_cash=999)


def test_flat_open_mark_then_first_investment_and_fresh_held_marks(tmp_path):
    from src.strategies.long_horizon_quality_compounder.quality_store import QualityBookStore
    db=tmp_path/'flat.sqlite'
    store=QualityBookStore(db,initial_cash=10000)
    opening=T.replace(hour=14,minute=30)
    marked=store.step({},as_of=opening)
    assert marked.opening_equity==10000 and marked.campaigns==()
    assert store.step({},as_of=opening)==marked
    t=opening+timedelta(minutes=5)
    invested=store.step({7:quote(t)},con_id=7,as_of=t,idea=idea(t))
    assert invested.campaigns[0].shares==7
    next_open=opening+timedelta(days=1)
    with pytest.raises(ValueError):
        store.step({7:quote(t)},as_of=next_open)
    assert store.book()==invested
    reviewed=store.step({7:quote(next_open,103,104)},as_of=next_open)
    assert reviewed.opening_equity==invested.cash+7*103 and reviewed.campaigns==invested.campaigns


def test_delayed_observation_cannot_be_followed_by_a_backdated_stop():
    seen = review_quality(open_pos(), quote(T+S), as_of=T+3*S)
    assert review_quality(seen, quote(T+2*S,80,81), as_of=T+2*S) == seen
    assert review_quality(seen, quote(T+4*S,80,81), as_of=T+4*S).shares == 0
