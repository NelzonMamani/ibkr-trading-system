"""Source-derived contracts using fake API, local queue, and manually stepped timer."""
from pathlib import Path
from types import SimpleNamespace as N
from datetime import datetime,timedelta
from decimal import Decimal as D
import json,inspect,hashlib,sys
HERE=Path(__file__).resolve().parent
sys.path[:0]=[str(HERE),str(HERE.parents[1]/'port')]
from generate import F,render
import providers as p
from third_party.lean.structured import runtime as rt
assert (HERE/'providers.py').read_text()==render()
A=p.cs_8d9b92151a27_1_ApiDataProvider;Q=p.cs_adff90c5a355_3_FakeDataQueue
class Generic:
    def __init__(self,f):self.f=f
    def __getitem__(self,t):return lambda *a:self.f(t,*a)
def api_case(seed,fn):
    events=[];balance=D(0 if seed%4==0 else seed%100+1)
    purchase=rt.numeric.Decimal.MaxValue if seed%3==0 else D(seed%20)
    org=None if seed%3==0 else '' if seed%3==1 else 'known'
    signed=seed%5!=0;returned=None if seed%7==0 else N(OrganizationId='preferred')
    codes=[code for i,code in enumerate((37,137,172,555)) if seed&(1<<i)]
    products=rt.Seq([N(Type='Data',Items=[N(Id=i) for i in codes]),N(Type='Other',Items=[N(Id=37),N(Id=137),N(Id=172)])])
    api=N(ReadAccount=lambda:(events.append('account') or returned),
          ReadDataPrices=lambda o:(events.append('prices:'+str(o)) or N(AgreementUrl='offline://agreement')),
          ReadOrganization=lambda o:(events.append('organization:'+str(o)) or N(Products=products,DataAgreement=N(Signed=signed,SignedTime=datetime(2026,2,3)),Credit=N(Balance=balance))))
    def date(x):
        events.append('date')
        return x.strftime('%m/%d/%Y') if seed%2 else x.strftime('%d/%m/%Y')
    ctx=N(_purchaseLimit=purchase,SecurityType=N(Future='F',FutureOption='FO',Index='I',IndexOption='IO'),
          IApi=object,Composer=N(Instance=N(GetPart=Generic(lambda t:(events.append('api') or api)))),
          Globals=N(OrganizationID=org),ProductType=N(Data='Data'),_subscribedToUsaEquityMapAndFactorFiles=False,
          _subscribedToFutureMapAndFactorFiles=False,_subscribedToIndiaEquityMapAndFactorFiles=False,
          Log=N(Trace=lambda m:events.append(('trace',m)),Error=lambda m:events.append(('error',m))),
          Thread=N(Sleep=lambda sec:events.append(('sleep',sec))),TimeSpan=N(FromSeconds=lambda s:s),
          FormatDateShort=date)
    try:fn(ctx);result='ok'
    except (RuntimeError,ValueError) as e:result=str(e)
    except Exception as e:result=type(e).__name__+':'+str(e)
    return result,events,ctx,balance,purchase,org,signed,returned,codes
def api_oracle(seed,fn):
    r,ev,c,b,limit,org,signed,ret,codes=api_case(seed,fn)
    truth_org=org if org else ret.OrganizationId if ret else None
    exp=['api']
    if not org:exp+=['account',('trace',"ApiDataProvider(): Will use organization Id '"+(truth_org or '')+"'.")]
    exp+=['prices:'+str(truth_org),'organization:'+str(truth_org)]
    assert c.Globals.OrganizationID==truth_org and c._unsupportedSecurityType=={'F','FO','I','IO'}
    assert (c._subscribedToUsaEquityMapAndFactorFiles,c._subscribedToFutureMapAndFactorFiles,c._subscribedToIndiaEquityMapAndFactorFiles)==tuple(k in codes for k in (37,137,172))
    if signed:
        formatted='02/03/2026' if seed%2 else '03/02/2026'
        assert r=='ok'
        assert ev[len(exp)]=='date'
        label=ev[len(exp)+1]
        assert label[0]=='trace' and 'CLI API Access Agreement: On '+formatted+' You Agreed:' in label[1]
        assert 'offline://agreement' in label[1]
        exp+=['date',label,('sleep',3)]
        if b<limit and limit!=rt.numeric.Decimal.MaxValue:exp.append(('error','ApiDataProvider(): Purchase limit is greater than balance. Setting purchase limit to balance : '+str(b)))
        assert c._purchaseLimit==min(b,limit)
    else:
        assert r=='ApiDataProvider(): Must agree to terms at offline://agreement, before using the ApiDataProvider'
        assert c._purchaseLimit==limit
    assert ev==exp,(seed,ev,exp)
    return r,ev,c._purchaseLimit
class Event:
    def __init__(self):self.f=[]
    def __iadd__(self,fn):self.f.append(fn);return self
    def fire(self,*a):
        for f in self.f:f(*a)
class Disposed(Exception):pass
class Timer:
    def __init__(self,ev,stopped=False):self.Elapsed=Event();self.ev=ev;self.disposed=stopped
    def Reset(self):
        self.ev.append('reset')
        if self.disposed:raise Disposed()
def queue_case(seed,fn):
    ev=[];clock=N(UtcNow=datetime(2026,12,30,1,0));has_history=seed%2==0
    agg=N(Name='agg');market=N(Name='hours');mapfile=N(Name='map');hist=N(Name='hist');fallback=N(Name='fallback')
    class IMapFileProvider:pass
    class IHistoryProvider:pass
    class HistoryProviderManager:pass
    class IDataAggregator:pass
    def get(t):
        ev.append('part:'+t.__name__)
        return {IMapFileProvider:mapfile,IHistoryProvider:fallback,HistoryProviderManager:hist if has_history else None}[t]
    def resolve(t,n):
        ev.append('resolve:'+n);assert t==IDataAggregator and n=='AggregationManager';return agg
    ctx=N(Composer=N(Instance=N(GetPart=Generic(get),GetExportedValueByTypeName=Generic(resolve))),
          IMapFileProvider=IMapFileProvider,IHistoryProvider=IHistoryProvider,HistoryProviderManager=HistoryProviderManager,
          IDataAggregator=IDataAggregator,LiveOptionChainProvider=lambda:N(Initialize=lambda params:ev.append('option:'+params[0].Name+':'+params[1].Name)),
          ChainProviderInitializeParameters=lambda *x:x,MarketHoursDatabase=N(FromDataFolder=lambda:(ev.append('hours') or market)),
          EventBasedDataQueueHandlerSubscriptionManager=lambda:N(SubscribeImpl=Event(),UnsubscribeImpl=Event()),
          Timer=lambda:Timer(ev,seed%3==0),DateTime=clock,Log=N(Trace=lambda m:ev.append(m)),
          PopulateQueue=lambda:ev.append('populate'),ObjectDisposedException=Disposed,_count=0)
    # Adapter is explicit host type identity for the synthetic CLR interface.
    # rt.cast uses isinstance, so preserve native class relationship.
    class History(IHistoryProvider):
        def __init__(self,name):self.Name=name
    hist=History('hist');fallback=History('fallback')
    def this(*args):return fn(ctx,*args)
    ctx.This=this
    if seed%2:F[1](ctx)
    else:fn(ctx,agg,100+seed)
    assert ctx._aggregator is agg
    assert ctx._dataPointsPerSecondPerSymbol==(500000 if seed%2 else 100+seed)
    assert ctx._marketHoursDatabase is market and len(ctx._symbolExchangeTimeZones)==0
    assert ctx._timer.AutoReset is False and ctx._timer.Enabled is True and ctx._timer.Interval==1000
    assert len(ctx._timer.Elapsed.f)==1
    sm=ctx._subscriptionManager
    assert len(sm.SubscribeImpl.f)==len(sm.UnsubscribeImpl.f)==1 and sm.SubscribeImpl.f[0](None,None) and sm.UnsubscribeImpl.f[0](None,None)
    exp=(['resolve:AggregationManager'] if seed%2 else [])+['part:IMapFileProvider','part:HistoryProviderManager']
    if not has_history:exp.append('part:IHistoryProvider')
    exp+=['option:map:'+('hist' if has_history else 'fallback'),'hours']
    assert ev==exp,(seed,ev,exp)
    for i in range(3):
        delta=(seed+3)*(i+1)
        ctx._count+=delta
        clock.UtcNow+=timedelta(seconds=2)
        ctx._timer.Elapsed.fire(ctx,None)
        exp+=['TICKS PER SECOND:: '+str(delta//2).zfill(6)+('.5' if delta%2 else '.0')+' ITEMS IN QUEUE:: 0','populate','reset']
        assert ev==exp,(seed,i,ev,exp)
    return ev
def run():
    orig_bad=0
    for s in range(128):
        x=api_oracle(s,A)
        old=api_case(s,F[0])
        if (old[0],old[1],old[2]._purchaseLimit)!=x:orig_bad+=1
    queue_orig_bad=0
    for s in range(64):
        queue_case(s,Q)
        try:queue_case(s,F[2])
        except (AttributeError,AssertionError,TypeError):queue_orig_bad+=1
    assert orig_bad==102 and queue_orig_bad==64
    inv={r[0].split('/')[-1]:r[1] for r in json.loads((HERE.parents[1]/'audit2535/source_inventory.json').read_text())['source_file_blob_manifest']}
    def ref(n):
        b=(HERE.parent/n).read_bytes();blob=hashlib.sha1(('blob '+str(len(b))+'\0').encode()+b).hexdigest()
        assert blob==inv[Path(n).name.removesuffix('.reference')]
        return blob
    return dict(checkpoint='M2536',execution_allowed=False,native_differential_cases=0,original_parity_credit=0,
        source_contract_cases=192,source_contract_mismatches=0,methods={
        F[0].__name__:dict(cases=128,original_disagreements=orig_bad,native_git_blob=ref('feed2534_download/ApiDataProvider.cs.reference'),
            original_source_sha256=hashlib.sha256(inspect.getsource(F[0]).encode()).hexdigest(),candidate_source_sha256=hashlib.sha256(inspect.getsource(A).encode()).hexdigest()),
        F[2].__name__:dict(cases=64,original_disagreements=queue_orig_bad,native_git_blob=ref('feed2535_feed/FakeDataQueue.cs.reference'),
            original_source_sha256=hashlib.sha256(inspect.getsource(F[2]).encode()).hexdigest(),candidate_source_sha256=hashlib.sha256(inspect.getsource(Q).encode()).hexdigest()),
        F[1].__name__:dict(cases=32,original_unchanged_dependency=True,credit=False)},
        scope='Source-derived fake API constructor: explicit culture short date binding, preferred or configured org, signed agreement rejection and limit clamp; no data purchases, external account access or real sleep. FakeDataQueue constructor chain/event callbacks, interval and manual time, controlled provider fallbacks, log rate, reset and disposed timer catch. No native differential or actual timer scheduler; CLR midpoint formatting outside scope.')
if __name__=='__main__':print(json.dumps(run(),sort_keys=True,indent=2))
