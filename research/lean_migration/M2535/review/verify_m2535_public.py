"""Reconcile saved M2535 native comparisons and preserved source ledger offline."""
from pathlib import Path
import json,sys,subprocess,tempfile,os,concurrent.futures,hashlib
ROOT=Path(__file__).resolve().parent;LAB=ROOT/'RossLab';AUD=ROOT/'audit2535'
def replay(folder,script,args,output):
 before=(folder/output).read_bytes()
 additional={k:(folder/k).read_bytes() for k in ('repair_checks.json','empty_checks.json') if (folder/k).is_file()} if folder.name in ('feed2535_feed','feed2535_auth') else {}
 p=subprocess.run([sys.executable,'-B',str(folder/script),*args],cwd=folder,check=True,capture_output=True,text=True,timeout=240)
 a=json.loads(p.stdout);b=json.loads(before);assert (folder/output).read_bytes()==before,(folder.name,output,'changed')
 for k,v in additional.items():assert (folder/k).read_bytes()==v,(folder.name,k,'changed')
 if folder.name=='feed2535_json' and output=='exception_checks.json':assert a==json.loads((folder/'checks.json').read_text())
 else:assert a==b,(folder.name,script,output)
 return folder.name+'/'+output
def specs():
 for folder in sorted(LAB.glob('*2535*')):
  if not folder.is_dir():continue
  if (folder/'checks.json').is_file():yield folder,'compare.py',[],'checks.json'
  if (folder/'exception_checks.json').is_file():
   # feed2535_json exposes separate exception report through switch.
   if folder.name=='feed2535_json':yield folder,'compare.py',['--exceptions'],'exception_checks.json'
   else:yield folder,'compare.py',[],'exception_checks.json'
  if folder.name in ('core2535_repairs',):yield folder,'compare.py',[],'repair_checks.json'
  if folder.name=='core2535_matcher':yield folder,'compare.py',['--defects'],'repair_checks.json'
  if folder.name=='tool2535b_contracts':yield folder,'verify_repair.py',[],'repair_checks.json'
  if folder.name=='tool2535b_config':yield folder,'compare.py',[],'staged_checks.json'
  if folder.name in ('feed2535_priorstage','feed2535_providerstage'):yield folder,'compare_stage.py',[],'repair_checks.json'
  if folder.name in ('feed2535_feed','feed2535_auth'):
   yield folder,'compare.py',['--save' if folder.name=='feed2535_feed' else '--defects'],'checks.json'
  if folder.name in ('tool2535a_api','tool2535a_connection'):
   yield folder,'compare.py',['--candidate'],'repair_checks.json'
   yield folder,'staged_manifest.py',[],'staged_checks.json'
  if (folder/'defects.json').is_file() and folder.name.startswith('tool2535a_'):
   yield folder,'compare.py',['--defects'],'defects.json'
def verify_saved():
 tasks=list(specs());errors=[]
 with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
  futures={ex.submit(replay,*t):t for t in tasks}
  for f in concurrent.futures.as_completed(futures):
   try:print('PASS',f.result(),flush=True)
   except Exception as e: errors.append((futures[f][0].name,futures[f][3],str(e)));print('FAIL',errors[-1],flush=True)
 if errors:raise RuntimeError(errors)
 with tempfile.TemporaryDirectory() as t:
  subprocess.run([sys.executable,'-B',str(LAB/'advance2535.py'),t],check=True,stdout=subprocess.DEVNULL)
  for f in ('functions2535.csv','delta2535.csv','remaining_runtime2535.csv','migration2535.json'):
   assert (Path(t)/f).read_bytes()==(LAB/f).read_bytes(),f
 from RossLab.staged_dispatch2535 import audit
 assert audit()==json.loads((AUD/'staged_dispatch.json').read_text())
 print('Verified',len(tasks),'saved comparison reports and exact ledger; private winner replay excluded from the public package',flush=True)
if __name__=='__main__':verify_saved()
