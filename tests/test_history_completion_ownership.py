"""Synthetic transport only: actual native/MD/provider/resolver history owners."""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest
from ibapi.client import EClient
from ibapi.contract import Contract
from src.adapters.brokers.ibkr import ibkr_client as native
from src.ibkr.market_data_client import MarketDataClient, HistoricalDataResult, HistoricalVolumeResult
from src.core.acquisition import (AcquisitionCancelled, AcquisitionDeadlineExceeded,
    acquisition_scope, historical_enrichment_attempt, HISTORY_ATTEMPT_MAX_REQUESTS)
from src.scanner.providers.ibkr_provider import IbkrScannerProvider
from src.market_data.reference_resolver import CanonicalReferenceResolver, PersistentReferenceCache
from src.market_data.candidate_identity import CandidateIdentity


def confirmed(bars=()):
    return HistoricalDataResult('COMPLETE_BARS' if bars else 'COMPLETE_EMPTY',tuple(bars),True)


def contract(conid=123):
    c=Contract();c.symbol='SYNTH';c.conId=conid;c.primaryExchange='NASDAQ'
    c.exchange='SMART';c.currency='USD';c.secType='STK';c.localSymbol='SYNTH';c.tradingClass='SCM'
    return c


@pytest.fixture(autouse=True)
def prohibit_acquisition_and_mutation(monkeypatch,tmp_path):
    monkeypatch.setenv('IBKR_ORDER_ID_STATE_PATH',str(tmp_path/'isolated-order-state.json'))
    monkeypatch.delenv('PR1090_STOP_FILE',raising=False)
    def forbidden(*a,**kw):raise AssertionError('No network, broker mutation or execution submission')
    for method in ['connect','reqHistoricalData','cancelHistoricalData','placeOrder','cancelOrder','reqGlobalCancel']:
        monkeypatch.setattr(EClient,method,forbidden)
    from src.execution.execution_engine import ExecutionEngine
    monkeypatch.setattr(ExecutionEngine,'execute_trade',forbidden)


@pytest.fixture
def owner(monkeypatch):
    c=native.IbkrClient('127.0.0.1',7497,999,5,'LIVE',True)
    monkeypatch.setattr(c,'isConnected',lambda:True)
    monkeypatch.setattr(c,'is_connected',lambda:True)
    class Clock:
        value=0.;on_wait=None
        def monotonic(self):return self.value
        def sleep(self,seconds):
            self.value+=seconds
            if self.on_wait:self.on_wait()
    clock=Clock()
    class Event:
        flag=False
        def set(self):self.flag=True
        def is_set(self):return self.flag
        def wait(self,seconds):
            if not self.flag:
                clock.value+=seconds
                if clock.on_wait:clock.on_wait()
            return self.flag
    monkeypatch.setattr(native,'time',clock)
    monkeypatch.setattr(native,'threading',NS(Event=Event))
    sent=[];cancel=[]
    monkeypatch.setattr(EClient,'cancelHistoricalData',lambda self,req:cancel.append(req))
    def send(self,req,*args):sent.append(req)
    monkeypatch.setattr(EClient,'reqHistoricalData',send)
    return NS(client=c,clock=clock,sent=sent,cancel=cancel)


def retired(c):
    assert not c._historical_states and not c._historical_data and not c._historical_events
    assert 'HISTORICAL_DATA' not in c._request_type_by_req_id.values()


@pytest.mark.parametrize('kind',['bars','empty','partial','timeout','error','disconnect','send_error'])
def test_native_only_end_can_confirm_history(owner,monkeypatch,kind):
    o=owner;c=o.client;bar=NS(date='20261027',close=10.,volume=100)
    def send(self,req,*args):
        o.sent.append(req)
        if kind in {'bars','partial','disconnect'}:c.historicalData(req,bar)
        if kind in {'bars','empty'}:c.historicalDataEnd(req,'original-start','original-end')
        if kind=='error':c.error(req,162,'Synthetic history error')
        if kind=='disconnect':c.connectionClosed()
        if kind=='send_error':raise RuntimeError('Synthetic send failure')
    monkeypatch.setattr(EClient,'reqHistoricalData',send)
    result=c.reqHistoricalData(contract())
    expected={'bars':'COMPLETE_BARS','empty':'COMPLETE_EMPTY','partial':'TIMEOUT','timeout':'TIMEOUT',
              'error':'ERROR','disconnect':'DISCONNECTED','send_error':'ERROR'}[kind]
    assert result.status==expected and result.completed==(kind in {'bars','empty'})
    assert result.end_received==(kind in {'bars','empty'})
    assert len(result)==(1 if kind=='bars' else 0)
    if kind=='bars':assert result[0] is bar and result[0].date=='20261027'
    if kind=='partial':assert result.partial_count==1 and o.clock.value==5
    assert o.cancel==([] if kind in {'bars','empty','disconnect'} else o.sent)
    req=result.request_id;retired(c)
    c.historicalData(req,bar);c.historicalDataEnd(req,'late','late')
    retired(c)  # Late callbacks cannot recreate rows/events or confer authority.


@pytest.mark.parametrize('before_send',[True,False])
def test_stop_propagates_and_retires_even_if_sdk_cancel_raises(owner,monkeypatch,before_send):
    o=owner
    def bad_cancel(self,req):o.cancel.append(req);raise RuntimeError('Synthetic cancellation failure')
    monkeypatch.setattr(EClient,'cancelHistoricalData',bad_cancel)
    with pytest.raises(AcquisitionCancelled),acquisition_scope(lambda:before_send or o.clock.value>=.2):
        o.client.reqHistoricalData(contract())
    retired(o.client)
    assert o.cancel==([] if before_send else o.sent)


def test_disconnect_between_registration_and_dispatch_never_sends(owner,monkeypatch):
    c=owner.client;once=[]
    def checkpoint():
        if not once:once.append(True);c.connectionClosed()
    monkeypatch.setattr(native,'checkpoint',checkpoint)
    result=c.reqHistoricalData(contract())
    assert result.status=='DISCONNECTED' and owner.sent==[] and owner.cancel==[]
    retired(c)


def test_raw_ids_cannot_replace_active_or_retired_owners(owner,monkeypatch):
    c=owner.client
    def send(self,req,*args):
        owner.sent.append(req)
        with pytest.raises(RuntimeError,match='used or retired'):
            c.reqHistoricalData(req,contract())
        c.historicalDataEnd(req,'','')
    monkeypatch.setattr(EClient,'reqHistoricalData',send)
    result=c.reqHistoricalData(200,contract())
    assert result.status=='COMPLETE_EMPTY' and owner.sent==[200]
    retired(c);c._request_context_by_req_id.clear()
    with pytest.raises(RuntimeError,match='used or retired'):c.reqHistoricalData(200,contract())
    c.historicalData(200,NS(close=99));c.historicalDataEnd(200,'','');retired(c)
    allocated=c._next_req_id()
    assert c.reqHistoricalData(allocated,contract()).completed


def test_request_order_ambiguity_preserved_without_cancelling_ambiguous_id(owner,monkeypatch):
    c=owner.client
    def send(self,req,*args):
        owner.sent.append(req)
        c._order_state_registry[req]={}
        c._mark_request_id_conflict(req)
    # Use the established callback entry to discover a real order ownership ID.
    from ibapi.order import Order
    from ibapi.order_state import OrderState
    def send(self,req,*args):
        owner.sent.append(req)
        c.openOrder(req,contract(),Order(),OrderState())
    monkeypatch.setattr(EClient,'reqHistoricalData',send)
    with pytest.raises(RuntimeError,match='ambiguous|conflict|Conflicting|Ambiguous'):
        c.reqHistoricalData(contract())
    assert owner.cancel==[];retired(c)


@pytest.fixture
def chain(owner,monkeypatch,tmp_path):
    c=owner.client
    md=MarketDataClient(connection_manager=NS(get_client=lambda:c),allow_direct_connection=False);md.ib=c
    provider=object.__new__(IbkrScannerProvider);provider.market_data_client=md
    monkeypatch.setattr(provider,'_qualify_identity_contract',lambda identity:contract())
    monkeypatch.setattr(provider,'qualifyContracts',lambda *args:[contract()])
    monkeypatch.setattr(provider,'_qualified_contract_for_symbol',lambda symbol:contract())
    monkeypatch.setattr(provider,'get_quote',lambda *a,**kw:NS(volume=2000,close=9.))
    resolver=CanonicalReferenceResolver(PersistentReferenceCache(tmp_path/'reference.json'))
    identity=CandidateIdentity.from_mapping({'symbol':'SYNTH','conId':123,'exchange':'SMART','primaryExchange':'NASDAQ'})
    return NS(md=md,provider=provider,resolver=resolver,identity=identity,owner=owner)


@pytest.mark.parametrize('outcome',['empty','bars','timeout','error'])
def test_actual_provider_resolver_chain_deduplicates_only_this_attempt(chain,monkeypatch,outcome):
    x=chain;o=x.owner;c=o.client;requests=[]
    def send(self,req,con,end,duration,size,what,rth,*args):
        requests.append((con.conId,end,duration,size,what,rth));o.sent.append(req)
        if outcome=='bars' and not rth:c.historicalData(req,NS(date='20261027',close=10.,volume=100))
        if outcome in {'empty','bars'}:c.historicalDataEnd(req,'','')
        if outcome=='error':c.error(req,162,'Synthetic failure')
    monkeypatch.setattr(EClient,'reqHistoricalData',send)
    def run():
        with historical_enrichment_attempt() as scope:
            stats=x.provider.get_intraday_stats('SYNTH')
            result=x.resolver.resolve(identity=x.identity,provider=x.provider,session_label='RTH_MID',
                current_volume=2000,intraday_avg_volume_20d=stats.average_daily_volume_20d,
                intraday_history_end_received=stats.historical_end_received,current_last_price=10.,
                rth_open_price=9.,rth_close_price=9.,ibkr_change_pct=None,persisted_pct_change=None)
            same=x.resolver.resolve(identity=x.identity,provider=x.provider,session_label='RTH_MID',
                current_volume=2000,intraday_avg_volume_20d=stats.average_daily_volume_20d,
                intraday_history_end_received=stats.historical_end_received,current_last_price=10.,
                rth_open_price=9.,rth_close_price=9.,ibkr_change_pct=None,persisted_pct_change=None)
            assert same is result
            assert result.historical_outcome==({'empty':'COMPLETE_EMPTY','bars':'COMPLETE_BARS','timeout':'TIMEOUT','error':'ERROR'}[outcome])
            if outcome=='bars':assert stats.average_daily_volume_20d==result.avg_volume_20d==100
            else:assert stats.average_daily_volume_20d is None and result.avg_volume_20d is None
            count=len(requests)
            assert count in (2,4)
        assert not scope
    run();per_attempt=4 if outcome in {'empty','bars'} else 2
    assert len(requests)==len(set(requests))==per_attempt
    first=list(requests);requests.clear();run()
    assert requests==first and len(requests)==per_attempt  # no persistent negative/positive history cache


def test_exact_identity_durations_and_bounded_inflight_reservation(chain,monkeypatch):
    x=chain;c=x.owner.client;requests=[];nested=[]
    def send(self,req,con,*args):
        requests.append((con.conId,args))
        if len(requests)==1:
            nested.append(x.md.daily_bars_from_history(con,lookback_days=20,use_rth=False))
        c.historicalDataEnd(req,'','')
    monkeypatch.setattr(EClient,'reqHistoricalData',send)
    with historical_enrichment_attempt() as scope:
        x.md.daily_bars_from_history(contract(),lookback_days=20,use_rth=False)
        assert nested[0].status=='IN_PROGRESS' and len(requests)==1
        result=x.md.daily_bars_from_history(contract(),lookback_days=25,use_rth=False)
        assert result.completed
        x.md.daily_bars_from_history(contract(456),lookback_days=25,use_rth=False)
        assert len({r[0] for r in requests})==2
        assert {r[1][1] for r in requests}>={'20 D','25 D'}
    assert not scope


def test_unwitnessed_sdk_list_never_becomes_usable_history(chain,monkeypatch):
    x=chain
    monkeypatch.setattr(x.owner.client,'reqHistoricalData',lambda *a,**kw:[NS(date='20261027',close=999,volume=999)])
    result=x.md.daily_bars_from_history(contract())
    assert result.status=='UNVERIFIED' and not result
    monkeypatch.setattr(x.provider,'get_daily_bars',lambda *a,**kw:[NS(date='20261027',close=999,volume=999)])
    result=x.resolver._request_historical_daily_bars(x.provider,x.identity,session_label='RTH_MID')
    assert result.status=='UNVERIFIED' and not result
    monkeypatch.setattr(x.provider,'get_average_daily_volume',lambda *a,**kw:(999,20))
    volume=x.resolver._provider_adv20_fallback(x.provider,x.identity)
    assert isinstance(volume,HistoricalVolumeResult) and volume.history.status=='UNVERIFIED' and tuple(volume)==(None,None)


def test_attempt_storage_is_bounded_without_eviction_or_late_repopulation(chain,monkeypatch):
    import contextvars
    x=chain;c=x.owner.client;sent=[]
    def send(self,req,*args):sent.append(req);c.historicalDataEnd(req,'','')
    monkeypatch.setattr(EClient,'reqHistoricalData',send)
    with historical_enrichment_attempt() as scope:
        inherited=contextvars.copy_context()
        for n in range(HISTORY_ATTEMPT_MAX_REQUESTS):
            assert x.md.daily_bars_from_history(contract(1000+n),use_rth=False).completed
        assert len(scope)==len(sent)==HISTORY_ATTEMPT_MAX_REQUESTS
        assert x.md.daily_bars_from_history(contract(9999),use_rth=False).status=='ATTEMPT_CAPACITY'
        assert x.md.daily_bars_from_history(contract(1000),use_rth=False).reused
        assert len(sent)==HISTORY_ATTEMPT_MAX_REQUESTS
    assert not scope and scope.closed
    late=inherited.run(lambda:x.md.daily_bars_from_history(contract(1000),use_rth=False))
    assert late.status=='ATTEMPT_CLOSED' and not scope and len(sent)==HISTORY_ATTEMPT_MAX_REQUESTS
    assert x.md.daily_bars_from_history(contract(1000),use_rth=False).completed
    assert len(sent)==HISTORY_ATTEMPT_MAX_REQUESTS+1


@pytest.mark.parametrize('kind',['complete','empty','error','unwitnessed','cancel','disconnect'])
@pytest.mark.parametrize('raise_errors',[False,True])
def test_real_insync_wrapper_requires_end_and_retires_container(monkeypatch,kind,raise_errors):
    from ib_insync import IB, BarData
    async def run():
        ib=IB();ib.RaiseRequestErrors=raise_errors
        monkeypatch.setattr(ib.client,'getReqId',lambda:99)
        monkeypatch.setattr(ib,'isConnected',lambda:kind!='disconnect')
        original_keys=set(vars(ib.wrapper));cancel=[]
        def send(req,*args):
            if kind not in {'empty','unwitnessed','cancel','disconnect'}:
                ib.wrapper.historicalData(req,BarData(date='20261027',close=10,volume=100))
            if kind in {'complete','empty'}:ib.wrapper.historicalDataEnd(req,'','')
            if kind=='error':ib.wrapper.error(req,162,'Synthetic history error')
            if kind=='unwitnessed':ib.wrapper._endReq(req)
            if kind=='disconnect':ib.wrapper.connectionClosed()
        monkeypatch.setattr(ib.client,'reqHistoricalData',send)
        monkeypatch.setattr(ib.client,'cancelHistoricalData',lambda req:cancel.append(req))
        md=MarketDataClient(connection_manager=NS(),allow_direct_connection=False)
        call=md._cancellable_insync_history(ib,contract(),endDateTime='',durationStr='25 D',
            barSizeSetting='1 day',whatToShow='TRADES',useRTH=True,formatDate=1)
        task=asyncio.create_task(call)
        if kind=='cancel':
            await asyncio.sleep(0);task.cancel()
            with pytest.raises(asyncio.CancelledError):await task
        else:
            result=await task
            expected={'complete':'COMPLETE_BARS','empty':'COMPLETE_EMPTY','error':'ERROR','unwitnessed':'UNVERIFIED','disconnect':'DISCONNECTED'}[kind]
            assert result.status==expected and bool(result)==(kind=='complete')
        assert 99 not in ib.wrapper._results and 99 not in ib.wrapper._futures and 99 not in ib.wrapper._reqId2Contract
        assert 'historicalDataEnd' not in vars(ib.wrapper) and 'error' not in vars(ib.wrapper)
        assert '_ross_history_completion' not in vars(ib.wrapper)
        ib.wrapper.historicalData(99,BarData(date='20261027',close=20,volume=200))
        assert 99 not in ib.wrapper._results
        assert cancel==([] if kind in {'complete','empty','disconnect'} else [99])
    asyncio.run(run())


def test_first_bar_waits_for_later_end_and_late_end_cannot_confirm(owner,monkeypatch):
    c=owner.client
    def send(self,req,*args):
        owner.sent.append(req);c.historicalData(req,NS(date='20261027',close=10,volume=100))
    monkeypatch.setattr(EClient,'reqHistoricalData',send)
    owner.clock.on_wait=lambda:c.historicalDataEnd(owner.sent[-1],'','') if owner.clock.value>=.2 else None
    result=c.reqHistoricalData(contract())
    assert result.completed and len(result)==1 and owner.clock.value>=.2
    retired(c)
    owner.clock.on_wait=None
    result=c.reqHistoricalData(contract())
    assert result.status=='TIMEOUT' and not result
    c.historicalDataEnd(result.request_id,'late','late')
    assert result.status=='TIMEOUT';retired(c)


@pytest.mark.parametrize('partial',[False,True])
def test_insync_timeout_does_not_accept_partial_bars(monkeypatch,partial):
    from ib_insync import IB, BarData
    from src.ibkr import market_data_client as module
    async def run():
        ib=IB();monkeypatch.setattr(ib.client,'getReqId',lambda:42)
        def send(req,*args):
            if partial:ib.wrapper.historicalData(req,BarData(date='20261027',close=10,volume=100))
        monkeypatch.setattr(ib.client,'reqHistoricalData',send)
        cancel=[];monkeypatch.setattr(ib.client,'cancelHistoricalData',lambda req:cancel.append(req))
        async def expired(future,timeout):
            assert timeout==60
            raise asyncio.TimeoutError
        monkeypatch.setattr(module.asyncio,'wait_for',expired)
        md=MarketDataClient(connection_manager=NS(),allow_direct_connection=False)
        result=await md._cancellable_insync_history(ib,contract(),endDateTime='',durationStr='25 D',
            barSizeSetting='1 day',whatToShow='TRADES',useRTH=True,formatDate=1)
        assert result.status=='TIMEOUT' and not result and result.partial_count==int(partial)
        assert cancel==[42] and not ib.wrapper._results and not ib.wrapper._futures
    asyncio.run(run())


def test_insync_overlapping_owners_restore_hooks_without_touching_foreign_request(monkeypatch):
    from ib_insync import IB
    async def run():
        ib=IB();seq=iter([100,101]);monkeypatch.setattr(ib.client,'getReqId',lambda:next(seq))
        monkeypatch.setattr(ib.client,'reqHistoricalData',lambda *a:None)
        cancel=[];monkeypatch.setattr(ib.client,'cancelHistoricalData',lambda req:cancel.append(req))
        foreign=ib.wrapper.startReq(77,contract(),container=[])
        md=MarketDataClient(connection_manager=NS(),allow_direct_connection=False)
        def operation():return md._cancellable_insync_history(ib,contract(),endDateTime='',durationStr='25 D',
            barSizeSetting='1 day',whatToShow='TRADES',useRTH=True,formatDate=1)
        first=asyncio.create_task(operation());second=asyncio.create_task(operation())
        await asyncio.sleep(0)
        assert set(ib.wrapper._ross_history_completion['owners'])=={100,101}
        ib.wrapper.historicalDataEnd(100,'','');assert (await first).completed
        assert 'historicalDataEnd' in vars(ib.wrapper) and not foreign.done()
        ib.wrapper.historicalDataEnd(101,'','');assert (await second).completed
        assert 'historicalDataEnd' not in vars(ib.wrapper) and 'error' not in vars(ib.wrapper)
        assert not foreign.done() and set(ib.wrapper._results)=={77} and cancel==[]
        foreign.cancel();ib.wrapper._endReq(77)
    asyncio.run(run())


@pytest.mark.parametrize('outcome',['empty','bars','timeout','primary'])
@pytest.mark.parametrize('quote_close',[9.,None])
@pytest.mark.parametrize('session',['PRE','RTH_MID'])
def test_actual_scanner_cycle_projects_reference_without_second_history_attempt(chain,monkeypatch,tmp_path,outcome,quote_close,session):
    from dataclasses import replace
    import json
    from src.scanner import scanner_runner as ross
    from src.scanner.providers.base import QuoteData
    from src.scanner.scanner_contract import scanner_request_from_policy
    from src.strategies.ross_momentum.strategy_policy import RossMomentumPolicy
    from src.config.config_resolver import set_config_overrides
    x=chain;p=x.provider;c=x.owner.client;requests=[]
    set_config_overrides({'RUN_MODE':'READ_ONLY','RUN_MODE_EFFECTIVE':'READ_ONLY','SCANNER_DATA_SOURCE':'IBKR',
        'SCANNER_MODE':'LIVE_READONLY','EXECUTION_ENABLED':False,'NEWS_ENABLED':False,'IBKR_FALLBACK_ENABLED':False})
    monkeypatch.setattr(ross,'_PERSISTENT_PROVIDER',None)
    ross.reset_scanner_runtime_state(clear_persistent_provider=True)
    monkeypatch.setattr(ross,'_REFERENCE_RESOLVER',x.resolver)
    monkeypatch.setattr(p,'connect',lambda:None);monkeypatch.setattr(p,'disconnect',lambda:None)
    monkeypatch.setattr(p,'get_top_gainers',lambda *a,**kw:['SYNTH'])
    monkeypatch.setattr(p,'get_float',lambda *a:5_000_000)
    monkeypatch.setattr(p,'get_quote',lambda *a,**kw:QuoteData(symbol='SYNTH',bid=10.99,ask=11.01,last=11.,vwap=11.,
        open=9.,high=11.5,low=9.,close=quote_close,change_percent=None,volume=2_000_000,
        timestamp_utc=datetime.now(timezone.utc).isoformat(),timestamp_source='LAST_TRADE',data_quality_flags=()))
    p.last_scan_details={'symbol_details':{'SYNTH':{'conId':123,'exchange':'SMART','primaryExchange':'NASDAQ',
        'localSymbol':'SYNTH','tradingClass':'SCM','currency':'USD'}},'returned_rows':1}
    cache=tmp_path/'float.json';cache.write_text(json.dumps({'SYNTH':{'float_value':5_000_000,
        'float_source':'SYNTHETIC','float_asof':datetime.now(timezone.utc).isoformat()}}))
    monkeypatch.setattr(ross,'_resolve_float_cache_path',lambda:cache)
    def send(self,req,con,end,duration,size,what,rth,*args):
        requests.append((con.conId,end,duration,size,what,rth))
        if (outcome=='bars' and not rth) or outcome=='primary':
            c.historicalData(req,NS(date='20261027',close=9.,volume=100_000))
        if outcome!='timeout':c.historicalDataEnd(req,'','')
    monkeypatch.setattr(EClient,'reqHistoricalData',send)
    policy=replace(RossMomentumPolicy().stock_selection,top_gainers_n=1,max_symbols_per_cycle=1,watchlist_limit_k=1,focus_limit_m=1)
    try:
        result=ross.run_scanner_cycle(mode='READONLY',policy=policy,provider=p,disconnect_provider=False,
            scanner_request=scanner_request_from_policy(policy,strategy_name='ross_momentum'),
            forced_session_label=session,forced_session_source='SYNTHETIC_OFFLINE_HISTORY_CONTROL')
        assert result is not None
        assert len(requests)==len(set(requests))==(1 if outcome in {'timeout','primary'} else 2),requests
        assert {'35 D'}=={row[2] for row in requests}
    finally:
        ross.reset_scanner_runtime_state(clear_persistent_provider=True);set_config_overrides(None)


def test_raw_streaming_history_cancels_owned_subscription_after_initial_end(owner,monkeypatch):
    c=owner.client
    def send(self,req,*args):
        owner.sent.append(req);c.historicalData(req,NS(date='20261027',close=10,volume=100));c.historicalDataEnd(req,'','')
    monkeypatch.setattr(EClient,'reqHistoricalData',send)
    result=c.reqHistoricalData(100,contract(),'','25 D','1 day','TRADES',1,1,True,[])
    assert result.completed and len(result)==1 and owner.cancel==[100]
    retired(c);c.historicalData(100,NS(date='20261028',close=11,volume=200));retired(c)


def test_insync_retirement_does_not_finish_or_cancel_replacement_future(monkeypatch):
    from ib_insync import IB
    async def run():
        ib=IB();monkeypatch.setattr(ib.client,'getReqId',lambda:42)
        monkeypatch.setattr(ib.client,'reqHistoricalData',lambda *a:None)
        cancelled=[];monkeypatch.setattr(ib.client,'cancelHistoricalData',lambda req:cancelled.append(req))
        md=MarketDataClient(connection_manager=NS(),allow_direct_connection=False)
        task=asyncio.create_task(md._cancellable_insync_history(ib,contract(),endDateTime='',durationStr='25 D',
            barSizeSetting='1 day',whatToShow='TRADES',useRTH=True,formatDate=1))
        await asyncio.sleep(0)
        old=ib.wrapper._futures[42]
        replacement=asyncio.get_running_loop().create_future();rows=[];other=contract(456)
        ib.wrapper._futures[42]=replacement;ib.wrapper._results[42]=rows;ib.wrapper._reqId2Contract[42]=other
        task.cancel()
        with pytest.raises(asyncio.CancelledError):await task
        assert not replacement.done() and ib.wrapper._futures[42] is replacement
        assert ib.wrapper._results[42] is rows and ib.wrapper._reqId2Contract[42] is other
        assert cancelled==[]
        replacement.cancel();ib.wrapper._endReq(42)
    asyncio.run(run())


def test_cached_history_revalidates_request_ownership(chain,monkeypatch):
    from ibapi.order import Order
    from ibapi.order_state import OrderState
    x=chain;c=x.owner.client;sent=[]
    def send(self,req,*args):sent.append(req);c.historicalData(req,NS(date='20261027',close=10,volume=100));c.historicalDataEnd(req,'','')
    monkeypatch.setattr(EClient,'reqHistoricalData',send)
    with historical_enrichment_attempt():
        first=x.md.daily_bars_from_history(contract(),use_rth=False)
        assert first.completed
        c.openOrder(first.request_id,contract(),Order(),OrderState())
        again=x.md.daily_bars_from_history(contract(),use_rth=False)
        assert again.status=='REQUEST_ID_CONFLICT' and not again and len(sent)==1


@pytest.mark.parametrize('status',['TIMEOUT','ERROR','CANCELLED','DISCONNECTED','COMPLETE_EMPTY'])
def test_derived_volume_never_exposes_unavailable_or_empty_history(chain,monkeypatch,status):
    history=HistoricalDataResult(status,end_received=status=='COMPLETE_EMPTY')
    malformed=HistoricalVolumeResult(999,20,history)
    assert tuple(malformed)==(None,None)
    monkeypatch.setattr(chain.provider,'_average_daily_volume',lambda *a:(999,20))
    stats=chain.provider.get_intraday_stats('SYNTH')
    assert stats.average_daily_volume_20d is None and stats.historical_end_received is None


@pytest.mark.parametrize('source,witness,eligible', [
    ('HISTORICAL_LAST_RTH_CLOSE',False,False),
    ('PROVIDER_PREV_CLOSE_FALLBACK',False,False),
    ('PERSISTENT_CACHE_PREV_CLOSE',False,False),
    ('UNKNOWN',False,False),
    ('HISTORICAL_LAST_RTH_CLOSE',True,True),
    ('IBKR_PREV_CLOSE',False,True),
    ('QUOTE_CLOSE_FALLBACK',False,True),
])
def test_persistent_broker_history_requires_end_or_independent_quote_origin(chain,monkeypatch,source,witness,eligible):
    from src.market_data.reference_resolver import get_us_eastern_now
    x=chain
    monkeypatch.setattr(x.provider,'get_quote',lambda *a,**kw:NS(close=None))
    monkeypatch.setattr(x.provider,'get_previous_rth_close',lambda *a:None)
    monkeypatch.setattr(x.provider,'get_prev_close',lambda *a:None)
    day=get_us_eastern_now().date().isoformat()
    keys=x.resolver._cache_keys(x.identity,x.provider)
    x.resolver.cache.put(keys,{'identity_key':x.identity.key,'symbol':'SYNTH',
        'reference_price':9.,'reference_source':source,'historical_end_received':witness,
        'cache_trading_date':day,'asof_trading_date':day,'reference_trading_date':day,
        'reference_semantics':'PREVIOUS_COMPLETED_RTH_CLOSE','reference_is_previous_completed_session':True,
        'avg_volume_20d':999,'adv20_end_received':False})
    result=x.resolver.resolve(identity=x.identity,provider=x.provider,session_label='RTH_MID',
        current_volume=2000,intraday_avg_volume_20d=None,current_last_price=10.,
        rth_open_price=None,rth_close_price=None,ibkr_change_pct=None,persisted_pct_change=None)
    assert (result.reference_price==9.) is eligible
    assert result.avg_volume_20d is None


def test_explicit_native_cancel_retires_only_owned_history(owner,monkeypatch):
    c=owner.client
    c.cancelHistoricalData(999)  # Foreign/unowned IDs are never sent to the SDK.
    def send(self,req,*args):
        owner.sent.append(req)
        c.historicalData(req,NS(date='20261027',close=10.,volume=100))
        c.cancelHistoricalData(req)
        c.cancelHistoricalData(req)
        c.historicalDataEnd(req,'late','late')
    monkeypatch.setattr(EClient,'reqHistoricalData',send)
    result=c.reqHistoricalData(contract())
    assert result.status=='CANCELLED' and not result.completed and not result
    assert result.partial_count==1 and owner.cancel==owner.sent
    retired(c)


def test_review_late_conflict_resolver_cycle(chain, monkeypatch):
    x=chain; c=x.owner.client
    def send(self, req, con, *args):
        x.owner.sent.append(req)
        c.historicalData(req,NS(date='20261027',close=10.,volume=100))
        c.historicalDataEnd(req,'','')
    monkeypatch.setattr(EClient,'reqHistoricalData',send)
    with historical_enrichment_attempt():
        stats=x.provider.get_intraday_stats('SYNTH')
        kwargs=dict(identity=x.identity,provider=x.provider,session_label='RTH_MID',current_volume=2000,
            intraday_avg_volume_20d=stats.average_daily_volume_20d,intraday_history_end_received=stats.historical_end_received,
            current_last_price=10.,rth_open_price=9.,rth_close_price=9.,ibkr_change_pct=None,persisted_pct_change=None)
        first=x.resolver.resolve(**kwargs)
        from ibapi.order import Order
        from ibapi.order_state import OrderState
        for req in tuple(x.owner.sent):
            c.openOrder(req,contract(),Order(),OrderState())
        assert all(c._request_id_conflicted(req) for req in x.owner.sent)
        later=x.resolver.resolve(**kwargs)
        assert later.avg_volume_20d is None, 'known ambiguous history admitted through resolver same-attempt cache'


@pytest.mark.parametrize('quote_close',[9.,None])
@pytest.mark.parametrize('late_outcome',['conflict','disconnect'])
def test_late_conflict_after_attempt_revalidates_actual_scanner_projection(chain,monkeypatch,quote_close,late_outcome):
    from dataclasses import asdict
    from src.scanner import scanner_runner as ross
    from ibapi.order import Order
    from ibapi.order_state import OrderState
    x=chain;c=x.owner.client
    monkeypatch.setattr(ross,'_REFERENCE_RESOLVER',x.resolver)
    monkeypatch.setattr(x.provider,'get_quote',lambda *a,**kw:NS(close=quote_close,volume=2000))
    def send(self,req,con,*args):
        x.owner.sent.append(req)
        c.historicalData(req,NS(date='20261027',close=10.,volume=100))
        c.historicalDataEnd(req,'','')
    monkeypatch.setattr(EClient,'reqHistoricalData',send)
    with historical_enrichment_attempt() as scope:
        stats=x.provider.get_intraday_stats('SYNTH')
        snapshot=ross._resolve_reference_snapshot(provider=x.provider,symbol='SYNTH',session_label='RTH_MID',
            scan_detail={'conId':123,'exchange':'SMART','primaryExchange':'NASDAQ'},last_price=11.,
            current_volume=2000,intraday_avg_volume_20d=stats.average_daily_volume_20d,
            intraday_history_end_received=True,rth_open_price=None,rth_close_price=None,
            ibkr_change_pct=None,persisted_pct_change=None)
        cached=x.resolver._cycle_cache[x.identity.key]
        assert '_history_ownership_guard' not in asdict(cached)
        assert snapshot['average_daily_volume_20d']==100
    assert not scope and scope.closed
    context={'symbol':'SYNTH','last_price':11.,'session':'RTH_MID','pct_change':20.,
        '_enrichment_reference_snapshot':snapshot,'reference_source':snapshot['reference_source'],
        'avg_volume_20d':100,'scanner_rvol':20.,'time_normalized_rvol':20.,
        'rvol':20.,'relative_volume':20.,'prev_close':snapshot['prev_close']}
    if late_outcome=='conflict':
        for req in tuple(x.owner.sent):c.openOrder(req,contract(),Order(),OrderState())
    else:c.connectionClosed()
    before=list(x.owner.sent)
    ross._populate_pct_change(context,x.provider)
    assert context['avg_volume_20d'] is None and context['rvol'] is None and context['relative_volume'] is None
    assert ross._resolve_rvol_for_focus_gate(context)[1] is None
    assert context['time_normalized_rvol'] is None
    assert context['historical_outcome']==('REQUEST_ID_CONFLICT' if late_outcome=='conflict' else 'DISCONNECTED')
    stored=x.resolver.cache.get(x.identity.key,trading_date=None)
    if quote_close is None:assert stored is None
    else:assert stored['reference_price']==9. and stored['avg_volume_20d'] is None
    assert context['prev_close']==(9. if quote_close is not None else None)
    ross._populate_pct_change(context,x.provider)
    assert x.owner.sent==before


@pytest.mark.parametrize('fault',['none','partial','gap','duplicate','duplicate_extra','wrong_security','old_date','naive','future','invalid','bool_value','corrupt_retained','currency_change'])
def test_premarket_reference_requires_completed_contiguous_bound_original_clock(tmp_path,fault):
    from dataclasses import replace
    from datetime import datetime, timedelta, timezone
    from src.market_data.candidate_identity import CandidateIdentity
    from src.strategies.common.candles.candle_types import Candle
    identity=CandidateIdentity(symbol='PRET',con_id=123,currency='USD')
    now=datetime(2026,11,9,17,0,tzinfo=timezone.utc)
    start=datetime(2026,11,9,9,0,tzinfo=timezone.utc) # NY04:00 after DST.
    bars=[Candle(10.,10.3,9.9,10.2,100,timestamp=start+timedelta(minutes=i)) for i in range(330)]
    source_identity=identity
    if fault=='partial':bars=bars[-50:]
    if fault=='gap':bars.pop(100)
    if fault=='duplicate':bars[100]=bars[99]
    if fault=='duplicate_extra':bars.append(bars[-1])
    if fault=='wrong_security':source_identity=replace(identity,con_id=456)
    if fault=='old_date':bars=[replace(b,timestamp=b.timestamp-timedelta(days=1)) for b in bars]
    if fault=='naive':bars[100]=replace(bars[100],timestamp=bars[100].timestamp.replace(tzinfo=None))
    if fault=='future':bars[100]=replace(bars[100],timestamp=now+timedelta(minutes=1))
    if fault=='invalid':bars[100]=replace(bars[100],high=9.)
    if fault=='bool_value':bars[100]=replace(bars[100],volume=True)
    cache=PersistentReferenceCache(tmp_path/'ref.json')
    result=cache.retain_premarket(identity,HistoricalDataResult('COMPLETE_BARS',tuple(bars),True,contract_identity=source_identity),observed_at=now)
    if fault in {'none','corrupt_retained','currency_change'}:
        assert result['status']=='COMPLETE_PRE' and result['high']==10.3 and result['low']==9.9
        if fault=='corrupt_retained':
            result['high']=99;cache.put(('premarket:'+identity.key,),result)
            assert cache.retain_premarket(identity,HistoricalDataResult('DISCONNECTED'),observed_at=now)['status']=='CONFLICTED'
            return
        if fault=='currency_change':
            changed=HistoricalDataResult('COMPLETE_BARS',(),True,contract_identity=replace(identity,currency='EUR'))
            assert cache.retain_premarket(identity,changed,observed_at=now)['status']=='CONFLICTED'
            return
        # Detached values and a fresh owner survive reconnect/restart observations.
        result['bars'].clear();result['high']=99
        restored=PersistentReferenceCache(cache.path).retain_premarket(identity,HistoricalDataResult('DISCONNECTED'),observed_at=now+timedelta(hours=1))
        assert restored['status']=='COMPLETE_PRE' and restored['high']==10.3 and len(restored['bars'])==330
        assert restored['source_observed_at']==now.isoformat()
        assert cache.premarket_record(replace(identity,con_id=456),observed_at=now) is None
        assert cache.premarket_record(identity,observed_at=now+timedelta(days=1)) is None
        reversed_clock=cache.retain_premarket(identity,HistoricalDataResult('DISCONNECTED'),observed_at=now-timedelta(hours=1))
        assert reversed_clock['status']=='MISSING'
    else:assert result['status'] not in {'COMPLETE_PRE','COMPLETE_TO_OBSERVATION'}


def test_premarket_reference_incremental_retention_and_conflicting_revision(tmp_path):
    from dataclasses import replace
    from datetime import datetime, timedelta, timezone
    from src.market_data.candidate_identity import CandidateIdentity
    from src.strategies.common.candles.candle_types import Candle
    identity=CandidateIdentity(symbol='PRET',con_id=123,currency='USD')
    start=datetime(2026,7,6,8,0,tzinfo=timezone.utc) # NY04:00 during DST.
    bars=[Candle(10.,10.3,9.9,10.2,100,timestamp=start+timedelta(minutes=i)) for i in range(330)]
    cache=PersistentReferenceCache(tmp_path/'ref.json')
    def retain(rows,now,status='COMPLETE_BARS'):
        return cache.retain_premarket(identity,HistoricalDataResult(status,tuple(rows),status=='COMPLETE_BARS',contract_identity=identity),observed_at=now)
    early=retain(bars[:40],start+timedelta(minutes=40))
    assert early['status']=='COMPLETE_TO_OBSERVATION' and early['completed_count']==40
    for end in range(80,331,40):retain(bars[end-50:end],start+timedelta(minutes=end))
    complete=retain(bars[-50:],start+timedelta(minutes=330))
    assert complete['status']=='COMPLETE_PRE' and complete['completed_count']==330
    assert retain([],start+timedelta(hours=7),status='TIMEOUT')['status']=='COMPLETE_PRE'
    bad=replace(bars[-1],high=10.4)
    assert retain([bad],start+timedelta(hours=8))['status']=='CONFLICTED'
    assert retain(bars,start+timedelta(hours=9))['status']=='CONFLICTED'


@pytest.mark.parametrize("initial_count", [1, 330])
@pytest.mark.parametrize("field,value,conflict", [
    ("currency", "USD", "EUR"), ("primary_exchange", "NASDAQ", "NYSE"),
    ("local_symbol", "PRET", "PRET.A"), ("trading_class", "NMS", "ALT"),
])
def test_pre_reference_remembers_contract_details_across_sparse_receipts(tmp_path, initial_count, field, value, conflict):
    from dataclasses import replace
    from datetime import datetime, timedelta, timezone
    from src.market_data.candidate_identity import CandidateIdentity
    from src.strategies.common.candles.candle_types import Candle

    identity = CandidateIdentity(symbol="PRET", con_id=123)
    start = datetime(2026, 7, 6, 8, tzinfo=timezone.utc)
    bars = [Candle(10., 10.3, 9.9, 10.2, 100, timestamp=start + timedelta(minutes=i)) for i in range(330)]

    def retain(source, rows, end):
        history = HistoricalDataResult("COMPLETE_BARS", tuple(rows), True, contract_identity=source)
        return PersistentReferenceCache(tmp_path / "ref.json").retain_premarket(
            identity, history, observed_at=start + timedelta(minutes=end)
        )

    retain(identity, bars[:initial_count], initial_count)
    enriched = replace(identity, **{field: value})
    retain(enriched, bars[:initial_count], initial_count)
    sparse = retain(identity, bars, 330)
    assert sparse["status"] == "COMPLETE_PRE"
    assert sparse["source_identity"][field] == value
    changed = retain(replace(identity, **{field: conflict}), bars, 331)
    assert changed["reason"] == "PRE_REFERENCE_RETAINED_CONTRACT_CONFLICT"
    assert retain(enriched, bars, 332)["status"] == "CONFLICTED"


def test_reference_cache_instances_preserve_other_existing_namespaces(tmp_path):
    path=tmp_path/'ref.json';first=PersistentReferenceCache(path);second=PersistentReferenceCache(path)
    assert first.get('prev-close',trading_date=None) is None
    second.put(('prev-close',),dict(reference_price=10.))
    first.put(('premarket:conid:123',),dict(high=11.))
    restored=PersistentReferenceCache(path)
    assert restored.get('prev-close',trading_date=None)==dict(reference_price=10.)
    assert restored.get('premarket:conid:123',trading_date=None)==dict(high=11.)



def test_reference_discard_of_missing_cache_preserves_no_publication_default(tmp_path):
    path=tmp_path/'missing'/'ref.json'
    cache=PersistentReferenceCache(path)
    cache.discard(('missing',))
    assert not path.exists() and not path.parent.exists()


@pytest.mark.parametrize('size,what,fmt,streaming,semantics', [
    ('1 min','TRADES',2,False,'UTC_BAR_START'),
    ('1 min','MIDPOINT',2,False,'UTC_BAR_START'),
    ('1 min','TRADES',1,False,None),
    ('custom','TRADES',2,False,None),
    ('1 day','TRADES',1,False,None),
    ('1 min','TRADES',2,True,'UTC_BAR_START'),
])
def test_actual_native_request_metadata_is_wire_owned_and_detached(owner, monkeypatch,
        size,what,fmt,streaming,semantics):
    con=contract();wire=[]
    def send(self,req,actual,end,duration,bar_size,feed,rth,format_date,keep,options):
        wire.append((req,end,duration,bar_size,feed,rth,format_date,keep,options))
        self.historicalData(req,NS(date=1794578400,open=10.,high=11.,low=9.,close=10.,volume=100))
        self.historicalDataEnd(req,'raw-start','raw-end')
    monkeypatch.setattr(EClient,'reqHistoricalData',send)
    result=owner.client.reqHistoricalData(con,endDateTime='',durationStr='1800 S',
        barSizeSetting=size,whatToShow=what,useRTH=False,formatDate=fmt,keepUpToDate=streaming)
    assert result.completed and result.contract_identity.con_id==123
    spec=result.request_spec
    assert (spec.end_date_time,spec.duration_str,spec.bar_size_setting,spec.what_to_show,
        spec.use_rth,spec.format_date,spec.keep_up_to_date)==wire[0][1:8]
    assert spec.timestamp_semantics==semantics and spec.chart_options_empty
    assert datetime.fromisoformat(result.request_dispatched_at_utc)<=datetime.fromisoformat(result.completed_at_utc)
    assert (result.callback_start,result.callback_end)==('raw-start','raw-end')
    con.conId=456;con.symbol='FOREIGN'
    assert result.contract_identity.con_id==123 and result.contract_identity.symbol=='SYNTH'
    from dataclasses import FrozenInstanceError
    with pytest.raises(FrozenInstanceError):spec.bar_size_setting='1 min'


def test_actual_metadata_survives_attempt_reuse_and_conflicting_cache_refuses(chain,monkeypatch):
    from dataclasses import replace
    x=chain;calls=[]
    def send(self,req,*args):
        calls.append(req);self.historicalDataEnd(req,'source-start','source-end')
    monkeypatch.setattr(EClient,'reqHistoricalData',send)
    with historical_enrichment_attempt() as scope:
        first=x.md.daily_bars_from_history(contract(),use_rth=False)
        reused=x.md.daily_bars_from_history(contract(),use_rth=False)
        assert reused.reused and len(calls)==1
        assert reused.request_spec==first.request_spec and reused.contract_identity==first.contract_identity
        assert reused.request_dispatched_at_utc==first.request_dispatched_at_utc
        assert reused.completed_at_utc==first.completed_at_utc
        key=next(iter(scope))
        scope[key]=replace(first,request_spec=replace(first.request_spec,what_to_show='MIDPOINT'))
        conflict=x.md.daily_bars_from_history(contract(),use_rth=False)
        assert conflict.status=='REQUEST_SPEC_CONFLICT' and not conflict.completed and len(calls)==1
        assert conflict.request_spec.what_to_show=='MIDPOINT'  # Never replace the conflicting witness.
        scope[key]=replace(first,contract_identity=replace(first.contract_identity,con_id=456))
        assert x.md.daily_bars_from_history(contract(),use_rth=False).status=='CONTRACT_IDENTITY_CONFLICT'


@pytest.mark.parametrize('outcome',['timeout','error'])
def test_native_unfinished_request_preserves_dispatch_without_fabricated_end(owner,monkeypatch,outcome):
    def send(self,req,*args):
        if outcome=='error':self.error(req,162,'Synthetic failure')
    monkeypatch.setattr(EClient,'reqHistoricalData',send)
    result=owner.client.reqHistoricalData(contract(),barSizeSetting='1 min',formatDate=2)
    assert result.status==outcome.upper() and not result.completed
    assert result.request_spec.bar_size_setting=='1 min' and result.request_dispatched_at_utc
    assert result.completed_at_utc is None and result.callback_start is None and result.callback_end is None


def test_insync_metadata_binds_effective_wire_end_and_synchronous_callback(monkeypatch):
    from ib_insync import IB, util, BarData
    async def run():
        ib=IB();monkeypatch.setattr(ib.client,'getReqId',lambda:902)
        wire=[];con=contract()
        end=datetime(2026,11,13,15,5,tzinfo=timezone.utc)
        def send(req,actual,wire_end,duration,size,what,rth,fmt,stream,options):
            wire.append((wire_end,duration,size,what,rth,fmt,stream,options))
            ib.wrapper.historicalData(req,BarData(date='1794578400',open=10.,high=11.,low=9.,close=10.,volume=100))
            ib.wrapper.historicalDataEnd(req,'raw-async-start','raw-async-end')
        monkeypatch.setattr(ib.client,'reqHistoricalData',send)
        monkeypatch.setattr(ib.client,'cancelHistoricalData',lambda req:pytest.fail('Completed request cancellation'))
        md=MarketDataClient(connection_manager=NS(),allow_direct_connection=False)
        result=await md._cancellable_insync_history(ib,con,endDateTime=end,durationStr='1800 S',
            barSizeSetting='1 min',whatToShow='TRADES',useRTH=False,formatDate=2)
        assert result.status=='COMPLETE_BARS' and result.contract_identity==CandidateIdentity.from_contract(con)
        assert isinstance(result[0].date,datetime) and result[0].date.utcoffset().total_seconds()==0
        assert result.raw_bar_timestamps==(result[0].date,) and result.source_bar_count==1
        assert result.request_spec.end_date_time==wire[0][0]==util.formatIBDatetime(end)
        assert result.request_spec.timestamp_semantics=='UTC_BAR_START'
        assert datetime.fromisoformat(result.request_dispatched_at_utc)<=datetime.fromisoformat(result.completed_at_utc)
        assert (result.callback_start,result.callback_end)==('raw-async-start','raw-async-end')
        con.conId=456
        assert result.contract_identity.con_id==123
    asyncio.run(run())


def test_cached_mutable_sdk_bar_cannot_replace_original_completion_facts(chain,monkeypatch):
    x=chain;calls=[]
    def send(self,req,*args):
        calls.append(req)
        self.historicalData(req,NS(date='20261112',open=10.,high=11.,low=9.,close=10.,volume=100))
        self.historicalDataEnd(req,'start','end')
    monkeypatch.setattr(EClient,'reqHistoricalData',send)
    with historical_enrichment_attempt():
        first=x.md.daily_bars_from_history(contract(),use_rth=False)
        assert first.raw_source_bars[0]['close']==10.
        first[0].close=999.
        later=x.md.daily_bars_from_history(contract(),use_rth=False)
        assert later.status=='SOURCE_BAR_CONFLICT' and not later.completed and len(calls)==1
        assert later.raw_source_bars[0]['close']==10.


def test_provider_retains_legacy_volume_without_falling_back_from_explicit_unknown_units(chain, monkeypatch):
    provider = chain.provider
    monkeypatch.setattr(provider, "_average_daily_volume", lambda symbol: (None, None))
    legacy = provider.get_intraday_stats("SYNTH")
    assert legacy.current_intraday_volume == 2000
    assert legacy.volume_data_quality_flag == "IBKR_SNAPSHOT_UNIT_UNVERIFIED"

    monkeypatch.setattr(
        provider, "get_quote",
        lambda symbol: NS(volume=2000, volume_evidence={"raw_value": 2000, "unit": "UNKNOWN"}),
    )
    unknown = provider.get_intraday_stats("SYNTH")
    assert unknown.current_intraday_volume is None
    assert unknown.volume_data_quality_flag == "IBKR_SNAPSHOT_UNIT_UNVERIFIED"


@pytest.mark.parametrize('kind,expected', [
    ('callback', 'error_source=SDK_CALLBACK error_code=162'),
    ('local', 'error_source=REQUEST_EXCEPTION error_code=NONE'),
    ('complete', 'error_source=NONE error_code=NONE'),
])
def test_history_result_attributes_errors_without_message(owner, monkeypatch, capsys, kind, expected):
    def send(client, req, *args):
        if kind == 'callback':
            client.error(req, 162, 'synthetic detail')
        elif kind == 'local':
            raise RuntimeError('synthetic detail')
        else:
            client.historicalDataEnd(req, 'start', 'end')

    monkeypatch.setattr(EClient, 'reqHistoricalData', send)
    result = owner.client.reqHistoricalData(contract())
    lines = [line for line in capsys.readouterr().out.splitlines() if '[HIST_RESULT]' in line]
    assert len(lines) == 1
    assert result.status == ('COMPLETE_EMPTY' if kind == 'complete' else 'ERROR')
    assert expected in lines[0]
    assert 'synthetic detail' not in lines[0]
    retired(owner.client)


@pytest.mark.parametrize("delay", [5.0, 5.001])
@pytest.mark.parametrize("kind", ["bar", "end", "error"])
def test_expired_history_callback_cannot_beat_owner_timeout(owner, monkeypatch, capsys, delay, kind):
    def send(client, req, *args):
        owner.clock.value += delay
        if kind == "bar":
            client.historicalData(req, NS(date="20261027", close=10., volume=100))
        elif kind == "end":
            client.historicalDataEnd(req, "start", "end")
        else:
            client.error(req, 162, "expired history detail")

    monkeypatch.setattr(EClient, "reqHistoricalData", send)
    result = owner.client.reqHistoricalData(contract())
    assert result.status == "TIMEOUT"
    assert not result.end_received and not result.bars and result.partial_count == 0
    assert owner.cancel == [result.request_id]
    summary, = [line for line in capsys.readouterr().out.splitlines() if "[HIST_RESULT]" in line]
    assert "timeout_source=REQUEST_BUDGET error_source=NONE error_code=NONE" in summary
    retired(owner.client)
