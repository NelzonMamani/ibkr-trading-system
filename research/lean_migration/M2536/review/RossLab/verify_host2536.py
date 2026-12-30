"""Cross-lane smoke: scoped host calls, no socket, subprocess, or order path."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from hashlib import sha256
from collections import Counter
import sys,json
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from RossLab.host2536 import OfflineMigrationHost

def verify():
    checks=Counter()
    def ck(condition,tag):
        assert condition,tag
        checks[tag]+=1
    def reject(fn,exc,tag):
        try:fn()
        except exc:checks[tag]+=1
        else:raise AssertionError(tag)
    with TemporaryDirectory() as temp:
        p=Path(temp)
        (p/'config.json').write_text(json.dumps({'environment':'backtesting','test-key':11}))
        with patch('socket.socket',side_effect=AssertionError('socket forbidden')),patch('subprocess.Popen',side_effect=AssertionError('process forbidden')):
            reject(lambda:OfflineMigrationHost(p),PermissionError,'offline_gate')
            reject(lambda:OfflineMigrationHost(p,offline=True,execution_allowed=True),PermissionError,'execution_gate')
            h=OfflineMigrationHost(p,offline=True)
            ck(not h.execution_allowed and not h.core.execution_allowed and not h.runtime.execution_allowed and not h.api.execution_allowed,'offline_state')
            ck(len(h.integrated_prior_stage_ids)==57,'stages')
            ck(Counter(h.integrated_prior_stage_ids.values())=={'core':22,'runtime':9,'api':6,'configuration':20},'stage_partition')
            expected=set(json.loads((ROOT/'audit2535/staged_dispatch.json').read_text())['methods'])
            expected.update(json.loads((ROOT/'RossLab/tool2535b_config/staged_checks.json').read_text())['staged_methods'])
            ck(set(h.integrated_prior_stage_ids)==expected,'exact_m2535_identity_union')
            for i in range(100):
                h.config.Set('test-key',str(i))
                n=h.config.GetInt('test-key')
                ck(n==i,'configuration_value')
                lock=h.runtime.new_lock()
                with lock:
                    with lock:
                        ck(h.api.secure_hash(n,'offline')==sha256(f'offline:{i}'.encode()).hexdigest(),'runtime_api')
                        ck(h.core.index_exchange('MISSING','local-fallback')=='local-fallback','core_lookup')
                        command=h.command()
                        command.SetProperty('value',n)
                        ck(command.GetProperty('VALUE')==n,'passive_command')
                        cb=h.callbacks.parse(json.dumps({'id':str(n),'$type':'offline'}))
                        ck(cb.Id==str(n) and cb.Type=='offline','callback_json')
                        reject(command.Run,PermissionError,'block_command')
                        reject(cb.Run,PermissionError,'block_callback')
                reject(lambda:h.runtime.method('unknown'),KeyError,'no_implicit_fallback')
            ck(h.config.GetInt('test-key')==99,'configuration_lifecycle')
            reject(lambda:h.config.SetConfigurationFile('../outside.json'),PermissionError,'config_path_gate')
            ck(not h.execution_allowed,'final_execution_gate')
    return {'checkpoint':'M2536','execution_allowed':False,'mismatches':0,'prior_staged_offline_ids':sorted(h.integrated_prior_stage_ids),'scope':'Cross-lane explicit composition only. Socket and child-process creation blocked in this smoke. Protected offline configuration, reentrant lock, secure synthetic hash, typed index lookup, passive command and callback parse. Native parity and full trading runtime integration are not claimed.','checks':dict(sorted(checks.items())),'total_assertions':sum(checks.values())}
if __name__=='__main__':print(json.dumps(verify(),indent=2,sort_keys=True))
