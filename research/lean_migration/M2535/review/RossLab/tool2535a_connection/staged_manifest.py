import inspect,hashlib,json
from compare import H,ROWS,HERE
from repair import candidate_source
def manifest():
 orig=json.loads((HERE/'checks.json').read_text());candidate=json.loads((HERE/'repair_checks.json').read_text());defects=json.loads((HERE/'defects.json').read_text())
 fn=H[1];i=ROWS['Common/Api/Authentication.cs',1][0];name=i['function'];dependent=H[0].__name__
 assert set(candidate['calls'])-set(orig['calls'])=={name,dependent}
 return {'scope':'One isolated source repair and one unmodified dependent overload verified after that repair; not production integrated.','staged_methods':{name:{'original_path':'port/third_party/lean/structured/'+i['module']+'.py','original_function':name,'original_source_sha256':hashlib.sha256(inspect.getsource(fn).encode()).hexdigest(),'candidate_path':'RossLab/tool2535a_connection/repair.py','candidate_source_sha256':hashlib.sha256(candidate_source(fn).encode()).hexdigest(),'candidate_factory':'candidate','native_reference_path':'RossLab/tool2535a_connection/golden.txt','matching_calls':candidate['calls'][name],'original_mismatch_count':len(defects['excluded'][name]),'production_integrated':False}},'unmodified_dependency_pass':{dependent:{'dependency':name,'matching_calls':candidate['calls'][dependent],'production_integrated':False}},'mismatches':0}
if __name__=='__main__':print(json.dumps(manifest(),sort_keys=True,separators=(',',':')))
