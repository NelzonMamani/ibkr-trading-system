import inspect,hashlib,json
from compare import A,ROWS,HERE
from repair import candidate_source
def manifest():
 orig=json.loads((HERE/'checks.json').read_text())
 candidate=json.loads((HERE/'repair_checks.json').read_text())
 defects=json.loads((HERE/'defects.json').read_text())
 out={}
 for n in (25,60,63,64):
  fn=A[n]; i=ROWS['Api/Api.cs',n][0]; name=i['function']
  assert name not in orig['calls'] and name in defects['excluded'] and name in candidate['calls']
  raw=inspect.getsource(fn);fixed=candidate_source(fn)
  out[name]={'original_path':'port/third_party/lean/structured/'+i['module']+'.py','original_function':name,'original_source_sha256':hashlib.sha256(raw.encode()).hexdigest(),'candidate_path':'RossLab/tool2535a_api/repair.py','candidate_source_sha256':hashlib.sha256(fixed.encode()).hexdigest(),'candidate_factory':'candidate','native_reference_path':'RossLab/tool2535a_api/golden.txt','matching_calls':candidate['calls'][name],'original_mismatch_count':len(defects['excluded'][name]),'production_integrated':False}
 assert set(out)==set(candidate['calls'])-set(orig['calls'])
 return {'scope':'Four only isolated repaired original functions, candidates tested against same native fixture; not production integrated. SHA256 over inspect.getsource(original) and exact candidate_source(fn) output.', 'staged_methods':out,'mismatches':0}
if __name__=='__main__':print(json.dumps(manifest(),sort_keys=True,separators=(',',':')))
