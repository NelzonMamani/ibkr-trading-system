"""M2536 append-only migration classification. Offline host integration is not original-body credit."""
from pathlib import Path
import csv,json,collections,sys
H=Path(__file__).resolve().parent; O=Path(sys.argv[1]) if len(sys.argv)>1 else H
def load(f):return json.loads(f.read_text())
def read(f):return list(csv.DictReader(f.open()))
old={r['function']:r for r in read(H/'remaining_runtime2535.csv')}
rows=read(H/'functions2535.csv')
ordinary={};staged={};source_only={};dependencies={}
def put(d,n,v):
    assert n in old and n not in d,(n,v)
    d[n]=v
integrated=set(load(H/'core2536_host/status.json')['methods'])
integrated.update(load(H/'feed2536_runtime/host_checks.json')['integrated_offline_ids'])
integrated.update(load(H/'tool2536_api_host/host_checks.json')['prior_staged_offline_host_methods'])
integrated.update(load(H/'tool2536_config/integration_checks.json')['host_integrated_calls'])
assert len(integrated)==57 and integrated=={n for n,r in old.items() if r['evidence']=='STAGED_REPLACEMENT_VERIFIED_NOT_ACTIVATED'}
for f in sorted(H.glob('*2536*')):
    if not f.is_dir():continue
    p=f/'checks.json'
    if p.is_file():
        d=load(p);assert d['mismatches']==0 and d.get('execution_allowed',False) is False
        for n,c in d['calls'].items():put(ordinary,n,dict(calls=c,scope=d['scope'],group=f.name,file=p.name))
    p=f/'staged_checks.json'
    if p.is_file():
        d=load(p);assert d['mismatches']==0
        for n,c in d['methods'].items():put(staged,n,dict(group=f.name,file=p.name,scope=d.get('scope',''),calls=c['calls']))
    p=f/'source_contract_checks.json'
    if p.is_file():
        d=load(p);assert d.get('source_contract_mismatches',d.get('mismatches'))==0
        for n,c in (d.get('methods') or {n:{'calls':c} for n,c in d['source_contract_calls'].items()}).items():
            put(dependencies if c.get('original_unchanged_dependency') else source_only,n,dict(group=f.name,file=p.name,scope=d['scope'],calls=c.get('cases',c.get('calls',0))))
api=load(H/'tool2536_api_host/host_checks.json')
for n in api['native_dependent_original_methods']:put(ordinary,n,dict(calls=api['host_assertions']['native_dependent_hash'],scope='Original forwarding overload; retained exact native goldens reproduced through explicit offline staged hash dependency.',group='tool2536_api_host',file='host_checks.json'))
for n in api['source_contract_only_original_methods']:put(source_only,n,dict(group='tool2536_api_host',file='host_checks.json',scope='Virtual chart retry source-contract, no independent native differential credit.',calls=api['host_assertions']['virtual_retry_count']))
lock=load(H/'feed2536_runtime/host_checks.json')
put(source_only,lock['lock_source_contract_id'],dict(group='feed2536_runtime',file='host_checks.json',scope='Python RLock source-contract; modern native CLR Lock not compared.',calls=len(lock['lock_runtime_checks'])))
sets=[set(ordinary),set(staged),set(source_only),set(dependencies),integrated]
for i,a in enumerate(sets):
    for b in sets[i+1:]:assert not a&b,a&b
for r in rows:
    n=r['function']
    if n in ordinary:
        e=ordinary[n];assert r['source_status']=='unverified'
        r.update(test_entry='1',test_return='1',diagnostic_only='0',any_entry='1',any_return='1',no_return_observed='0',test_groups=(r['test_groups']+'|' if r['test_groups'] else '')+'M2536_'+e['group'],direct_check='RossLab/'+e['group']+'/'+e['file'],checked_scope=e['scope'],comparisons=str(e['calls']),source_status='scoped_reference',exclusion_reason='')
    elif n in integrated:
        r['exclusion_reason']='M2536 scoped offline host integration verified. Original generated body and production parity remain uncredited. '+r['exclusion_reason']
    elif n in staged or n in source_only or n in dependencies:
        e=(staged.get(n) or source_only.get(n) or dependencies[n])
        r['exclusion_reason']='M2536 '+('native staged candidate' if n in staged else 'source-contract-only')+' evidence: '+e['group']+'; not original parity. '+r['exclusion_reason']
pending=[]
for n,r in old.items():
    if n in ordinary:continue
    r=r.copy()
    if n in integrated:
        r.update(evidence='OFFLINE_HOST_INTEGRATED_NOT_PRODUCTION',confirmed_blocker_or_status='M2536 verified scoped offline host binding for prior staged candidate',planned_action='Production host/domain equivalence and activation review; no trading')
    elif n in staged:
        e=staged[n];r.update(evidence='NEW_NATIVE_STAGED_REPLACEMENT_NOT_PRODUCTION',confirmed_blocker_or_status=e['group'],planned_action='Verify integration/full runtime separately; no original parity')
    elif n in source_only or n in dependencies:
        e=source_only.get(n) or dependencies[n];r.update(evidence='SOURCE_CONTRACT_ONLY_NO_NATIVE_PARITY',confirmed_blocker_or_status=e['group']+': '+e['scope'],planned_action='Independent pinned native differential, then host integration if needed')
    pending.append(r)
def write(f,values):
    with (O/f).open('w',newline='') as p:
        wr=csv.DictWriter(p,fieldnames=list(values[0]));wr.writeheader();wr.writerows(values)
write('functions2536.csv',rows);write('delta2536.csv',[r for r in rows if r['function'] in ordinary]);write('remaining_runtime2536.csv',pending)
runtime=[r for r in rows if r['path'].split('/')[0] not in ('Algorithm.CSharp','Tests')]
counts=collections.Counter(r['source_status'] for r in runtime)
assert len(runtime)==26127 and counts['unverified']==len(pending)==len(old)-len(ordinary)
result=dict(checkpoint='M2536',original_total=len(runtime),ordinary_new=len(ordinary),ordinary_new_methods=ordinary,prior_staged_offline_host_integrated=len(integrated),prior_staged_ids=sorted(integrated),new_native_staged=len(staged),new_native_staged_methods=staged,new_source_contract_only=len(source_only),source_contract_methods=source_only,source_contract_dependent_methods=dependencies,original_scopes=counts,remaining_original=len(pending),remaining_by_priority=dict(collections.Counter(r['priority'] for r in pending)),unresolved_excluding_offline_and_new_stage=len(pending)-len(integrated)-len(staged),execution_allowed=False)
(O/'migration2536.json').write_text(json.dumps(result,indent=2,sort_keys=True)+'\n')
print(json.dumps({k:v for k,v in result.items() if not isinstance(v,(list,dict)) or k in ('original_scopes','remaining_by_priority')},indent=2,sort_keys=True))
