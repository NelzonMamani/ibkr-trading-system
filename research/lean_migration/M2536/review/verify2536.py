"""Reproduce M2536 offline host checks, exact ledger and optional private Ross controls."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor,as_completed
from tempfile import TemporaryDirectory
import subprocess,sys,json
ROOT=Path(__file__).resolve().parent; LAB=ROOT/'RossLab'; AUD=ROOT/'audit2536'
TASKS=[
 ('core2536_host','verify.py',[],'host_checks.json'),
 ('core2536_host','native_receipt.py',[],'native_checks.json'),
 ('feed2536_runtime','compare.py',[],'host_checks.json'),
 ('feed2536_signals','compare.py',[],'source_contract_checks.json'),
 ('feed2536_providers','compare.py',[],'source_contract_checks.json'),
 ('feed2536_composer','compare.py',[],'source_contract_checks.json'),
 ('tool2536_commands','compare.py',[],'checks.json'),
 ('tool2536_commands','compare.py',['--staged'],'staged_checks.json'),
 ('tool2536_commands','test_host.py',[],'host_checks.json'),
 ('tool2536_config','compare.py',[],'integration_checks.json'),
 ('tool2536_config','test_host.py',[],'host_checks.json'),
 ('tool2536_compression','test_contract.py',[],'source_contract_checks.json'),
 ('tool2536_api_host','verify.py',[],'host_checks.json')]
def check(t):
    folder,script,flags,receipt=t;p=LAB/folder
    a=subprocess.check_output([sys.executable,'-B',str(p/script),*flags],cwd=p,timeout=240)
    assert json.loads(a)==json.loads((p/receipt).read_bytes()),t
    return folder+'/'+receipt
def main():
    if not __debug__:raise SystemExit('assertions required')
    with ThreadPoolExecutor(max_workers=3) as ex:
        for future in as_completed([ex.submit(check,t) for t in TASKS]):print('PASS',future.result(),flush=True)
    a=subprocess.check_output([sys.executable,'-B',str(LAB/'verify_host2536.py')],cwd=ROOT)
    assert json.loads(a)==json.loads((AUD/'composed_host.json').read_bytes())
    print('PASS composed 57 prior staged offline methods',flush=True)
    with TemporaryDirectory() as td:
        a=subprocess.check_output([sys.executable,'-B',str(LAB/'advance2536.py'),td],cwd=ROOT)
        assert json.loads(a)==json.loads((AUD/'migration_summary.json').read_bytes())
        for n in ('functions2536.csv','delta2536.csv','remaining_runtime2536.csv','migration2536.json'):
            assert (Path(td)/n).read_bytes()==(LAB/n).read_bytes(),n
    print('PASS append-only M2536 ledger',flush=True)
    if '--private-controls' in sys.argv:
        a=subprocess.check_output([sys.executable,'-B',str(ROOT/'verify2532.py'),'--controls'],cwd=ROOT)
        assert json.loads(a)==json.loads((AUD/'controls.json').read_bytes())
        print('PASS 19 historical winner controls, no engine modification',flush=True)
    print('Verified',len(TASKS),'offline receipts, composition and ledger',flush=True)
if __name__=='__main__':main()
