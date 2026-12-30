"""Replay prior pinned native fixture goldens through exact resolved host calls.

Dependencies remain controlled fixture contexts; separate verify.py proves actual
typed Python host integration without these fixture contexts.
"""
import importlib.util,json,sys,functools
from pathlib import Path
from hashlib import sha256
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from RossLab.core2536_host.host import OfflineCoreHost,METHODS

def load(group):
    path=ROOT/"RossLab"/group
    sys.path.insert(0,str(path))
    try:
        sp=importlib.util.spec_from_file_location(group+"_replay",path/"compare.py")
        module=importlib.util.module_from_spec(sp)
        sp.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(path))

def verify():
    h=OfflineCoreHost(offline=True)
    repairs=load("core2535_repairs")
    def wrapper(k):
        @functools.wraps(h._methods[k])
        def invoke(*args):
            return h._invoke(k,*args)
        return invoke
    # Replaces only a local fixture's dispatch dictionary; generated modules untouched.
    repairs.R={k:wrapper(k) for k in repairs.R}
    actual=repairs.tests()
    saved=json.loads((ROOT/"RossLab/core2535_repairs/repair_checks.json").read_text())
    assert actual==saved["groups"],(actual,saved["groups"])
    matcher=load("core2535_matcher")
    matcher.fixed=wrapper("cs_9947dddc6391_2_MatchOnce")
    checks,candidates=matcher.verify()
    expected=json.loads((ROOT/"RossLab/core2535_matcher/checks.json").read_text())
    assert checks["states"]==expected["states"]
    assert checks["calls"]==expected["calls"]
    assert candidates["candidate_mismatches"]==0
    assert set(h.calls)==METHODS
    return {"source_commit":saved["source_commit"],"execution_allowed":False,"mismatches":0,
        "prior_native_golden_rows_replayed":sum(actual.values())+checks["states"],
        "prior_native_repair_groups":actual,"prior_native_matcher_rows":checks["states"],
        "prior_native_original_mismatch_control":candidates["raw_mismatches"],
        "resolved_host_method_calls":dict(sorted(h.calls.items())),
        "scope":"Prior pinned native fixture goldens replayed through M2536 resolved functions; not fresh independent native compilation or wider parity. Typed M2536 actual host test is separate."}
if __name__=="__main__":print(json.dumps(verify(),indent=2,sort_keys=True))
