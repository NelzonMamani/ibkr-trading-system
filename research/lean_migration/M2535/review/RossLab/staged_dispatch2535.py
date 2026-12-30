"""Explicit offline-only resolver for verified staged LEAN migration replacements.
Does not monkey-patch, replace production imports, bind a broker or permit execution.
Context-dependent calls still require a correctly bound host. No implicit fallback.
"""
from pathlib import Path
import csv,json,importlib,importlib.util,inspect,hashlib,sys
from functools import lru_cache
H=Path(__file__).resolve().parent;ROOT=H.parent
sys.path.insert(0,str(ROOT/'port'))
GROUPS=[
 ('core2535_repairs','repair_checks.json','staged.py'),
 ('core2535_matcher','repair_checks.json','staged_matcher.py'),
 ('tool2535b_contracts','repair_checks.json','staged.py'),
 ('feed2535_auth','staged_auth_manifest.json','staged_auth.py'),
 ('feed2535_priorstage','repair_checks.json','staged.py'),
 ('feed2535_providerstage','repair_checks.json','staged.py'),
 ('feed2535_feed','repair_checks.json','staged.py'),
]
def digest(f):return hashlib.sha256(inspect.getsource(f).encode()).hexdigest()
@lru_cache(maxsize=1)
def index():
 return {r['function']:r for r in csv.DictReader((ROOT/'port/third_party/lean/structured/index.csv').open())}
@lru_cache(maxsize=None)
def module(folder,file):
 p=H/folder/file
 spec=importlib.util.spec_from_file_location('ross_m2535_'+folder,p)
 obj=importlib.util.module_from_spec(spec);spec.loader.exec_module(obj);return obj
def discover():
 result={}
 for folder,manifest,file in GROUPS:
  p=H/folder/manifest
  if not p.is_file():continue
  data=json.loads(p.read_text())
  if data.get('mismatches')!=0 or data.get('execution_allowed') is not False:raise ValueError('unverified stage '+folder)
  for n,e in data['methods'].items():
   if n in result:raise ValueError('duplicate stage method '+n)
   if not e.get('calls') or n not in index() or index()[n]['module']!=e['module']:raise ValueError('unindexed stage method '+n)
   result[n]=(folder,file,e)
 for folder in ('tool2535a_api','tool2535a_connection'):
  data=json.loads((H/folder/'staged_checks.json').read_text())
  if data['mismatches']!=0:raise ValueError('unverified stage '+folder)
  for n,e in data['staged_methods'].items():
   if n in result or n not in index() or e['production_integrated'] is not False or not e['matching_calls']:raise ValueError('invalid factory stage '+n)
   e=dict(e,module=index()[n]['module'],source_sha256=e['original_source_sha256'],staged_sha256=e['candidate_source_sha256'],factory=True)
   if e['original_path']!='port/third_party/lean/structured/'+e['module']+'.py':raise ValueError('factory path mismatch '+n)
   result[n]=(folder,'repair.py',e)
 return result
def resolve(method_id,*,offline=False):
 if offline is not True:raise PermissionError('staged dispatch is OFFLINE ONLY')
 folder,file,e=discover()[method_id]
 original=getattr(importlib.import_module('third_party.lean.structured.'+e['module']),method_id)
 if digest(original)!=e['source_sha256']:raise ValueError('original source identity mismatch '+method_id)
 candidate=module(folder,file)
 if e.get('factory'):
  source=candidate.candidate_source(original)
  if hashlib.sha256(source.encode()).hexdigest()!=e['staged_sha256']:raise ValueError('factory candidate mismatch '+method_id)
  return candidate.candidate(original)
 fn=getattr(candidate,method_id)
 if digest(fn)!=e['staged_sha256']:raise ValueError('staged source identity mismatch '+method_id)
 return fn
def config_host(*args,offline=False,**kwargs):
 if offline is not True:raise PermissionError('staged configuration is OFFLINE ONLY')
 data=json.loads((H/'tool2535b_config/staged_checks.json').read_text())
 if data['mismatches']!=0:raise ValueError('configuration host unverified')
 return module('tool2535b_config','staged_config.py').Config(*args,**kwargs)
def audit():
 entries=discover()
 for n in entries:assert resolve(n,offline=True).__name__==n
 try:resolve(next(iter(entries)))
 except PermissionError:pass
 else:raise AssertionError('ungated resolver')
 try:resolve('not_a_verified_method',offline=True)
 except KeyError:pass
 else:raise AssertionError('implicit fallback')
 try:config_host()
 except PermissionError:pass
 else:raise AssertionError('ungated config')
 c=config_host(offline=True);assert c.get('algorithm-type-name')=='BasicTemplateAlgorithm'
 return dict(execution_allowed=False,verified_staged_dispatch_methods=len(entries),config_host=True,methods=sorted(entries))
if __name__=='__main__':print(json.dumps(audit(),sort_keys=True,indent=2))
