"""Append-only M2535 ledger. Separate native ordinary-return, intentional-throw,
staged replacement, and unresolved methods. No credit for no-op/empty source.
"""
from pathlib import Path
import csv,collections,json,sys
H=Path(__file__).resolve().parent;target=Path(sys.argv[1]) if len(sys.argv)>1 else H
entries=list(csv.DictReader((H/'functions2534.csv').open()))
remaining=list(csv.DictReader((H/'remaining_runtime2534.csv').open()))
old={r['function']:r for r in remaining}
scoped={};exceptions={};staged={};noops={};groups={}
for folder in sorted(H.glob('*2535*')):
 if not folder.is_dir():continue
 for f,category in [('checks.json','original'),('exception_checks.json','exception'),('repair_checks.json','staged'),('staged_checks.json','staged')]:
  p=folder/f
  if not p.exists():continue
  d=json.loads(p.read_text());assert d.get('mismatches',0)==0,folder
  groups[folder.name+'/'+f]=dict(states=d.get('states',0),category=category)
  if category=='original':dest=scoped;calls=d['calls']
  elif category=='exception':dest=exceptions;calls=d.get('exception_calls',d.get('original_calls',d.get('methods')))
  else:
   dest=staged
   if 'methods' in d:calls=d['methods']
   elif isinstance(d.get('staged_methods'),dict):calls=d['staged_methods']
   elif 'staged_methods' in d:calls={n:d['states'] for n in d['staged_methods']}
   elif 'original_method' in d and d.get('corrected_mismatches')==0:calls={d['original_method']:d['states']}
   else:continue
  assert isinstance(calls,dict)
  for n,v in calls.items():
   assert n in old,(n,folder,category)
   assert n not in dest,(n,folder,category)
   c=v if isinstance(v,int) else v.get('calls',v.get('comparison',v.get('matching_calls',0)))
   assert c>0,(n,v)
   dest[n]=dict(group=folder.name,file=f,scope=d.get('scope',''),calls=c)
  groups[folder.name+'/'+f]['methods']=len(calls)
for folder in sorted(H.glob('*2535*')):
 if not folder.is_dir():continue
 for name in ('noop_checks.json','empty_checks.json'):
  p=folder/name
  if not p.is_file():continue
  d=json.loads(p.read_text());calls=d.get('no_op_calls') or {d['method']:d['entry_return_count']}
  for n,c in calls.items():
   assert n in old and c>0 and n not in noops
   noops[n]=dict(group=folder.name,file=name,scope=d['scope'],calls=c)
assert not (noops.keys()&(scoped.keys()|exceptions.keys()|staged.keys()))
assert not (scoped.keys()&exceptions.keys()) and not (scoped.keys()&staged.keys()) and not(exceptions.keys()&staged.keys())
# Keep previous original ledger semantics. Exception-only execution recorded explicitly,
# not credited as successful return or superficial normal entry.
for r in entries:
 n=r['function']
 if n in scoped:
  a=scoped[n];assert r['source_status']=='unverified'
  r.update(test_entry='1',test_return='1',diagnostic_only='0',any_entry='1',any_return='1',no_return_observed='0',test_groups=(r['test_groups']+'|' if r['test_groups'] else '')+'M2535_'+a['group'],checked_scope=a['scope'],comparisons=str(a['calls']),source_status='scoped_reference',direct_check='RossLab/'+a['group']+'/compare.py',exclusion_reason='')
 elif n in exceptions:
  a=exceptions[n];assert r['source_status']=='unverified'
  r.update(test_entry='1',test_return='0',diagnostic_only='0',any_entry='1',any_return='0',no_return_observed='1',test_groups=(r['test_groups']+'|' if r['test_groups'] else '')+'M2535_EXCEPTION_'+a['group'],checked_scope=a['scope'],comparisons=str(a['calls']),source_status='scoped_exception',direct_check='RossLab/'+a['group']+'/compare.py',exclusion_reason='Intentional source rejection; no successful return credit.')
 elif n in noops:
  a=noops[n];assert r['source_status']=='unverified'
  r.update(test_entry='1',test_return='1',diagnostic_only='0',any_entry='1',any_return='1',no_return_observed='0',test_groups=(r['test_groups']+'|' if r['test_groups'] else '')+'M2535_NOOP_'+a['group'],checked_scope=a['scope'],comparisons=str(a['calls']),source_status='source_empty_block',direct_check='RossLab/'+a['group']+'/'+a['file'],exclusion_reason='Native intentional no-op; no ordinary behavior credit.')
 elif n in staged:
  a=staged[n];assert r['source_status']=='unverified'
  # Staged method evidence does not substitute original method status.
  r['exclusion_reason']='M2535 staged replacement only: '+a['group']+'; not activated or counted as original parity. '+r['exclusion_reason']
def save(name,rows,fields=None):
 with (target/name).open('w',newline='',encoding='utf8') as f:
  w=csv.DictWriter(f,fieldnames=fields or list(rows[0]));w.writeheader();w.writerows(rows)
save('functions2535.csv',entries)
save('delta2535.csv',[r for r in entries if r['function'] in scoped or r['function'] in exceptions or r['function'] in noops])
pending=[r.copy() for r in remaining if r['function'] not in scoped and r['function'] not in exceptions and r['function'] not in noops]
for r in pending:
 if r['function'] in staged:
  a=staged[r['function']]
  r.update(evidence='STAGED_REPLACEMENT_VERIFIED_NOT_ACTIVATED',confirmed_blocker_or_status='Verified staged candidate: '+a['group'],planned_action='Explicit offline dispatch/host integration + original host validation; no production activation')
save('remaining_runtime2535.csv',pending)
runt=[r for r in entries if r['path'].split('/')[0] not in ('Algorithm.CSharp','Tests')]
def by_priority(names):return dict(collections.Counter(old[n]['priority'] for n in names))
counts=collections.Counter(r['source_status'] for r in runt)
result=dict(group_details=groups,ordinary_new=len(scoped),exception_new=len(exceptions),verified_noop_new=len(noops),staged_new=len(staged),original_runtime_total=len(runt),original_entry_count=sum(int(r['test_entry']) for r in runt),original_return_count=sum(int(r['test_return']) for r in runt),original_scopes=counts,ordinary_by_priority=by_priority(scoped),exception_by_priority=by_priority(exceptions),staged_by_priority=by_priority(staged),remaining_by_priority=dict(collections.Counter(r['priority'] for r in pending)),unresolved_excluding_stages=len(pending)-len(staged),remaining_original=len(pending),prior_backlog=len(remaining),execution_allowed=False)
assert counts['unverified']==len(pending)==len(old)-len(scoped)-len(exceptions)-len(noops)
assert sum(counts.values())==len(runt)==26127
(target/'migration2535.json').write_text(json.dumps(result,sort_keys=True,indent=2))
print(json.dumps({k:v for k,v in result.items() if k!='group_details'},indent=2,sort_keys=True))
