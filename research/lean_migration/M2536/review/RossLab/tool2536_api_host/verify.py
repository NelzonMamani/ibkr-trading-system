"""Independent retained-native checks plus explicit bounded offline-host contracts."""
from pathlib import Path
from types import SimpleNamespace as NS
from hashlib import sha256
from decimal import Decimal as D
from base64 import b64decode
from collections import Counter
import json, subprocess, sys, inspect
from host import *
H=Path(__file__).resolve().parent
def run():
    counts=Counter();native=Counter()
    def check(value,tag):
        assert value,tag
        counts[tag]+=1
    try:OfflineApiHost()
    except PermissionError:check(True,'offline_gate')
    else:raise AssertionError('ungated')
    for folder,script,flags,output in [
        ('tool2535a_api','compare.py',['--candidate'],'repair_checks.json'),
        ('tool2535a_connection','compare.py',['--candidate'],'repair_checks.json'),
        ('tool2535b_contracts','verify_repair.py',[],'repair_checks.json')]:
        p=H.parent/folder
        a=subprocess.check_output([sys.executable,'-B',str(p/script),*flags],cwd=p)
        assert json.loads(a)==json.loads((p/output).read_bytes())
        native[folder]=json.loads(a)['states']
    h=OfflineApiHost(offline=True)
    # Direct native hash and message output through the real host, not reference fixture injected hashes.
    for l in (H.parent/'tool2535a_api/golden.txt').read_text().splitlines():
        if l.startswith('hash|'):
            _,i,out,*_=l.split('|');i=int(i);token=[None,'synthetic','unicode-é',''][i%4]
            check(h.secure_hash(i-10,token)==out,'native_secure_hash')
    for l in (H.parent/'tool2535a_connection/golden.txt').read_text().splitlines():
        if l.startswith('hash|'):
            _,i,out,other=l.split('|');i=int(i);token=[None,'synthetic-é',''][i%3]
            check(h.Hash(i-10,token)==out==other,'native_auth_hash')
            check(h.hash_default(i-10,token)==out,'native_dependent_hash')
            check(h.Globals.UserToken is None,'no_token_retention')
    msgs=['x','  error ','for X: args','No method matches given arguments for GetPrice: (a,b)','for alone','before for A.B: type','for :','for A:1:2']
    gold={}
    for l in (H.parent/'tool2535b_contracts/golden.txt').read_text().splitlines():
        n,i,out=l.split('|')
        if n==IDS['method_name']:gold[int(i)]=b64decode(out).decode()
    for i,m in enumerate(msgs):check(h.method_name(m)==gold[i],'native_method_name')
    # Owned typed data paths and response ownership, known missing charts and offline optimization routing.
    for i in range(120):
        h=OfflineApiHost(offline=True)
        chart=NS(Series=rt.Seq([i]))
        back=NS(BacktestId='old',Completed=i%3==0,Charts=rt.Map(keep=chart,missing=NS(Series=rt.Seq())),Success=None,Errors=None,Debugging=False)
        ok=i%4!=0
        reply=None if i%5==0 else NS(Success=ok,Backtest=back,Errors=rt.Seq(['err']),Debugging=i%2==0)
        do_charts=i%2==0
        h.queue('backtests/read',(True,reply))
        need=reply is not None and ok and do_charts and back.Completed
        if need:h.queue('backtests/chart/read',(True,NS(Success=i%7!=0,Chart=NS(Series=rt.Seq([i+1])))))
        got=h.read_backtest(i,'new',do_charts)
        check(json.loads(h.calls[0][1])=={'projectId':i,'backtestId':'new'},'request_backtest')
        check(len(h.calls)==(2 if need else 1),'chart_request_count')
        if got is None:check(reply is None,'null_response')
        elif not ok:check(got.BacktestId=='new' and got.Success is False,'failed_backtest')
        else:
            check(got.BacktestId=='old' and got.Success is True and got.Errors==['err'],'successful_backtest')
            check(got.Charts['keep'].Series==[i],'preserve_existing_chart')
            check(got.Charts['missing'].Series==([i+1] if need and i%7!=0 else []),'replace_only_good_chart')
        check(back.Success is None,'response_not_mutated')
        args=(i,'name','target','max',D('2.5'),'strategy','compile',rt.HashSet(['p']),rt.Seq(['c']))
        h.queue('optimizations/estimate',(True,NS(Estimate=NS(Label='estimate'))))
        h.queue('optimizations/create',(True,NS(Optimizations=rt.Seq([] if i%2 else [NS(Label='new')]))))
        check(h.estimate(*args).Label=='estimate','estimate_response')
        result=h.create_optimization(*args,D('1.25'),'node',2)
        check((result is None) if i%2 else result.Label=='new','optimization_response')
        check(h.calls[-2][0]=='optimizations/estimate' and h.calls[-1][0]=='optimizations/create' and all(c[2] for c in h.calls[-2:]),'serializer_keyword_route')
        check(json.loads(h.calls[-1][1])['estimatedCost']=='1.25','decimal_payload')
        try:h.queue('remote/live/order',(True,None))
        except PermissionError:check(True,'blocked_nonfixture_endpoint')
        else:raise AssertionError('endpoint escaped')
    # Original chart retry body with virtual clock. No network, sleeps, or native equivalence claim.
    for retries in range(13):
        for success in (True,False):
            h=OfflineApiHost(offline=True)
            steps=min(retries+1,13) if success else 13
            responses=[(True,NS(Chart=None)) for _ in range(steps)]
            if success:responses[-1]=(True,NS(Chart=NS(Label='complete')))
            h.queue('backtests/chart/read',*responses)
            got=h.read_chart(1,'series',0,1,50,'b')
            check(len(h.calls)==steps and h.clock.elapsed_ms==(steps-1)*5000,'virtual_retry_count')
            check((got.Chart is not None)==success,'virtual_retry_terminal')
            check(len({x[1] for x in h.calls})==1,'virtual_retry_payload_stable')
    return {'checkpoint':'M2536','execution_allowed':False,'mismatches':0,'prior_staged_offline_host_methods':sorted(IDS.values()),'native_dependent_original_methods':[DEPENDENT],'source_contract_only_original_methods':[CHART],'retained_native_replay_states':dict(native),'host_assertions':dict(sorted(counts.items())),'total_host_assertions':sum(counts.values()),'scope':'Explicit in-memory API host. Four API and one auth hash plus method-name staged identities bound through exact M2535 resolver. Native hashes and text outputs directly repeated; earlier native API routing fixture rerun separately. New typed backtest/optimization response ownership and virtual chart retry are source-contract tests, not full HTTP/CLR or production parity.'}
if __name__=='__main__':print(json.dumps(run(),indent=2,sort_keys=True))
