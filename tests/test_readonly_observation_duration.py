"""Guarded serial manifest/admission controls; no runtime or broker operation."""
import ast
from contextlib import nullcontext
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import shutil
import sys
import time
import types

import pytest

REPO = Path(__file__).resolve().parents[1]
OWNER = REPO/'scripts/certification/natural_readonly_operator.py'


def functions(tmp_path):
    root = tmp_path; repo = root/'s'; repo.mkdir()
    (root/'e').mkdir(); (root/'preparation').mkdir(); (root/'state/startup').mkdir(parents=True)
    (repo/'a').write_bytes(b'one!'); (repo/'b').write_bytes(b'other')
    hook = repo/'scripts/certification/readonly_cache_sitecustomize.py'
    hook.parent.mkdir(parents=True); hook.write_text('# hook')
    (root/'state/startup/sitecustomize.py').write_bytes(hook.read_bytes())
    subprocess.run(['git','init','-q',str(repo)],check=True)
    subprocess.run(['git','-C',str(repo),'add','.'],check=True)
    subprocess.run(['git','-C',str(repo),'-c','user.name=Fixture','-c','user.email=x@example.invalid','commit','-qm','fixture'],check=True)
    expected = subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip()
    ns = dict(root=root,repo=repo,state=root/'state',evidence=root/'e',expected=expected,
              runtime_seconds=900, phase='preflight', hashlib=hashlib, subprocess=subprocess,json=json,
              os=os,sys=sys,Path=Path,time=time,datetime=datetime,timezone=timezone,
              shutil=shutil,CONFIG_REGISTRY={},preflight_timing=lambda _:None)
    tree = ast.parse(OWNER.read_text())
    for node in tree.body:
        if isinstance(node,ast.FunctionDef) and node.name != 'preflight_timing':
            exec(compile(ast.Module(body=[node],type_ignores=[]),str(OWNER),'exec'),ns)
    return ns


def save(ns):
    root=ns['root']; prepared={'binding':ns['binding']()}
    (root/'preparation/prepared.json').write_text(json.dumps(prepared))
    (root/'preparation/prepare-process.process.json').write_text(json.dumps(dict(exited=True,timely_exit_verified=True,exit_code=0)))
    return prepared


def test_serial_equivalence_and_content_edit_despite_same_metadata(tmp_path):
    ns=functions(tmp_path); manifest=ns['complete_manifest']()
    assert manifest == {name:hashlib.sha256((ns['repo']/name).read_bytes()).hexdigest() for name in manifest}
    a=ns['repo']/'a'; before=a.stat(); a.write_bytes(b'two!'); os.utime(a,ns=(before.st_atime_ns,before.st_mtime_ns))
    assert ns['complete_manifest']()!=manifest
    a.unlink()
    assert ns['source_manifest']()['a'] is None
    with pytest.raises(SystemExit):ns['complete_manifest']()


def test_read_failure_propagates(tmp_path,monkeypatch):
    ns=functions(tmp_path); real=Path.read_bytes
    def deny(path):
        if path.name=='a': raise PermissionError('controlled')
        return real(path)
    monkeypatch.setattr(Path,'read_bytes',deny)
    with pytest.raises(PermissionError):ns['complete_manifest']()


@pytest.mark.parametrize('field',['root','head','tree','seconds','config','hook','hook_source','python'])
def test_preparation_bindings_fail_closed(tmp_path,field):
    ns=functions(tmp_path); prepared=save(ns)
    prepared['binding'][field]='changed'
    (tmp_path/'preparation/prepared.json').write_text(json.dumps(prepared))
    with pytest.raises(SystemExit):ns['require_prepared']()


@pytest.mark.parametrize('field,value',[('exited',False),('timely_exit_verified',False),('exit_code',1)])
def test_late_or_unknown_preparation_never_admits(tmp_path,field,value):
    ns=functions(tmp_path);save(ns)
    receipt=dict(exited=True,timely_exit_verified=True,exit_code=0);receipt[field]=value
    (tmp_path/'preparation/prepare-process.process.json').write_text(json.dumps(receipt))
    with pytest.raises(SystemExit):ns['require_prepared']()


def observe_block():
    node=next(n for n in ast.walk(ast.parse(OWNER.read_text())) if isinstance(n,ast.If) and ast.unparse(n.test)=="phase == 'observe'")
    return compile(ast.Module(body=node.body,type_ignores=[]),str(OWNER),'exec')


@pytest.mark.parametrize('case',['valid','stale','reused','parent','operator','hook','late','session','interrupted','pre-valid','pre-admission','pre-receipt'])
def test_real_observe_entry_only_dispatches_after_single_use_admission(tmp_path,monkeypatch,case):
    ns=functions(tmp_path); ns['premarket']=case.startswith('pre-');save(ns)
    controller={'pid':os.getppid(),'token':'fixture'}
    if os.name == 'nt':
        from src.runtime.process_identity import WindowsProcessHandle
        handle = WindowsProcessHandle(controller['pid'])
        try: controller['creation_token'] = handle.creation_token
        finally: handle.close()
    (tmp_path/'runner.json').write_text(json.dumps(controller));monkeypatch.setenv('READONLY_ADMISSION_TOKEN','fixture')
    original=tmp_path/'original';original.write_bytes(b'state')
    (tmp_path/'operator-state-source.json').write_text(json.dumps({'path':str(original),'sha256':ns['digest'](original)}))
    admission={'binding':ns['binding'](),'controller':controller,'operator_receipt':ns['digest'](tmp_path/'operator-state-source.json'),
               'issued_monotonic':time.monotonic()-(30 if case=='stale' else 0),'issued_utc':time.time()}
    pre_window = {'phase': 'PRE', 'target_session': '2026-11-18', 'fingerprint': 'reviewed'}
    if ns['premarket'] and case != 'pre-admission':
        admission['premarket_window'] = pre_window
    (tmp_path/'admission.json').write_text(json.dumps(admission))
    (tmp_path/'e/preflight-process.process.json').write_text(json.dumps(dict(exited=True,timely_exit_verified=case!='late',exit_code=0)))
    (tmp_path/'e/preflight-result.json').write_text('{"status":"PASS"}')
    preflight = dict(seconds=900,head=ns['expected'])
    if ns['premarket'] and case != 'pre-receipt':
        preflight['premarket_window'] = pre_window
    (tmp_path/'e/preflight.json').write_text(json.dumps(preflight))
    if case=='interrupted':(tmp_path/'e/preflight.stop').touch()
    if case=='operator':original.write_bytes(b'changed')
    if case=='hook':(tmp_path/'state/startup/sitecustomize.py').write_text('changed')
    if case=='parent':monkeypatch.setenv('READONLY_ADMISSION_TOKEN','wrong')
    if case=='reused':(tmp_path/'admission-consumed').touch()
    called=[]
    def dispatch(args, **kwargs):called.append((args, kwargs));return 0
    def session():
        if case=='session':raise SystemExit('closed')
        return pre_window if ns['premarket'] else None
    ns.update(supervisor=types.SimpleNamespace(require_clean_certification_worktree=lambda _:None,main=dispatch),
              session_check=session,install_console_protection=lambda:None,
              write_json=lambda path,value:path.write_text(json.dumps(value)))
    with pytest.raises((SystemExit,FileExistsError)) as result:exec(observe_block(),ns)
    assert bool(called)==(case in {'valid','pre-valid'})
    if called:
        assert result.value.code==0 and (tmp_path/'admission-consumed').exists()
        assert called[0][1] == {'full_core_admitted': True, **({'premarket_window': pre_window} if ns['premarket'] else {})}


def test_session_requires_entire_supervisor_window(tmp_path,monkeypatch):
    ns=functions(tmp_path)
    from src.config import system_config
    seen=[]
    def session(now):seen.append(now);return 'RTH' if len(seen)==1 else 'AH'
    monkeypatch.setattr(system_config,'get_current_market_session',session)
    with pytest.raises(SystemExit):ns['session_check']()
    assert (seen[1]-seen[0]).total_seconds()==1260


def test_stop_prevents_partial_manifest(tmp_path):
    ns=functions(tmp_path)
    (tmp_path/'e/preflight.stop').touch()
    with pytest.raises(SystemExit):ns['complete_manifest']()


def test_calendar_binding_is_hash_seed_independent(tmp_path):
    code = """import ast,json,sys
from datetime import date,time
source=ast.parse(open(sys.argv[1]).read())
node=next(n for n in source.body if isinstance(n,ast.FunctionDef) and n.name=='canonical_config')
exec(compile(ast.Module(body=[node],type_ignores=[]),'<owner>','exec'))
print(json.dumps(canonical_config({'dates':{date(2026,12,25),date(2026,11,26)},'times':{'09:30','16:00'}}),sort_keys=True))
"""
    results = [subprocess.check_output([sys.executable,'-c',code,str(OWNER)],env=dict(os.environ,PYTHONHASHSEED=str(seed)),text=True) for seed in (1,2,3)]
    assert len(set(results))==1

@pytest.mark.parametrize('case',['valid','content-edit','missing','session-expired','inventory','cache-unowned','hook-change','operator-delete','operator-edit'])
def test_entire_final_preflight_body_requires_fresh_manifest_and_final_guards(tmp_path,monkeypatch,case):
    for key in ('NEWS_ENABLED','NEWS_MAINTENANCE_ENABLED','ROSS_ISSUER_QUERY_ENABLED'):
        monkeypatch.setenv(key,'true')
    ns=functions(tmp_path);save(ns)
    m0=ns['complete_manifest']();(tmp_path/'preparation/source-prepared.json').write_text(json.dumps(m0))
    original=tmp_path/'original';original.write_bytes(b'operator')
    if case=='content-edit':
        a=ns['repo']/'a';stat=a.stat();a.write_bytes(b'two!');os.utime(a,ns=(stat.st_atime_ns,stat.st_mtime_ns))
    if case=='missing':(ns['repo']/'a').unlink()
    from scripts.certification import readonly_cache_probe
    def probe(*args, **kwargs):
        assert kwargs == {"require_news_dependencies": True}
        if case=='cache-unowned':raise RuntimeError('controlled cleanup unavailable')
        if case=='hook-change':(tmp_path/'state/startup/sitecustomize.py').write_text('different')
    monkeypatch.setattr(readonly_cache_probe,'run_cache_probe',probe)
    sessions=[]; guards=[]; inventories=[]
    def session():
        sessions.append(True)
        if case=='session-expired' and len(sessions)==2:raise SystemExit('session expired during hashing')
    def inventory():
        inventories.append(True)
        return {'completed':not(case=='inventory' and len(inventories)==2),'runtimes':[]}
    def write(path,value):path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(value))
    def copy_state(source,target):
        shutil.copy2(source,target)
        if case=='operator-delete':original.unlink()
        if case=='operator-edit':original.write_bytes(b'changed')
    ns['shutil']=types.SimpleNamespace(copy2=copy_state)
    ns.update(os=types.SimpleNamespace(name='nt',environ=os.environ),sys=types.SimpleNamespace(version_info=(3,13,3),executable=sys.executable),
        require_controller=lambda:{'pid':1,'token':'fixture'},require_prepared=lambda:json.loads((tmp_path/'preparation/prepared.json').read_text()),
        session_check=session,verify_write_guards=lambda:guards.append(True),
        supervisor=types.SimpleNamespace(require_clean_certification_worktree=lambda _:None,runtime_inventory=inventory),
        write_json=write,capture_console=lambda _:nullcontext(),env={},original_state=original)
    node=next(n for n in ast.walk(ast.parse(OWNER.read_text())) if isinstance(n,ast.If) and ast.unparse(n.test)=="phase == 'preflight'")
    if case=='valid':exec(compile(ast.Module(body=node.body,type_ignores=[]),str(OWNER),'exec'),ns)
    else:
        with pytest.raises((SystemExit,RuntimeError)):exec(compile(ast.Module(body=node.body,type_ignores=[]),str(OWNER),'exec'),ns)
    assert (tmp_path/'admission.json').exists()==(case=='valid')
    assert json.loads((tmp_path/'preparation/source-prepared.json').read_text())==m0
    if case=='valid':
        assert len(sessions)==2 and len(guards)==2 and len(inventories)==2
        assert json.loads((tmp_path/'e/source-before.json').read_text())==m0
        assert (tmp_path/'state/order-id.json').read_bytes()==b'operator'


def test_actual_wrong_source_pin_rejected(tmp_path):
    ns=functions(tmp_path);ns['expected']='a'*40
    with pytest.raises(SystemExit):ns['binding']()


def test_actual_prepare_body_is_filesystem_only_and_captures_full_m0(tmp_path):
    ns=functions(tmp_path)
    shutil.rmtree(tmp_path/'e');shutil.rmtree(tmp_path/'state')
    def forbidden(*args,**kwargs):raise AssertionError('Session/operator/broker admission forbidden in preparation')
    writes=[]
    def write(path,value):writes.append(path.name);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(value))
    ns.update(phase='prepare',os=types.SimpleNamespace(name='nt',environ=os.environ),
        sys=types.SimpleNamespace(version_info=(3,13,3),executable=sys.executable),
        supervisor=types.SimpleNamespace(require_clean_certification_worktree=lambda _:None),
        session_check=forbidden,require_controller=forbidden,write_json=write)
    node=next(n for n in ast.walk(ast.parse(OWNER.read_text())) if isinstance(n,ast.If) and ast.unparse(n.test)=="phase == 'prepare'")
    exec(compile(ast.Module(body=node.body,type_ignores=[]),str(OWNER),'exec'),ns)
    m0=json.loads((tmp_path/'preparation/source-prepared.json').read_text())
    assert m0==ns['complete_manifest']()
    assert not (tmp_path/'e').exists() and not (tmp_path/'operator-state-source.json').exists()
    assert not (tmp_path/'state/order-id.json').exists()
    assert writes==['source-prepared.json','prepared.json']


@pytest.mark.parametrize('duration',['179','1801','nan','900.0'])
def test_actual_operator_duration_parser_remains_fail_closed(tmp_path,duration):
    result=subprocess.run([sys.executable,str(OWNER),'observe',str(tmp_path),'a'*40,duration],
                          capture_output=True,text=True,timeout=10)
    assert result.returncode != 0
    assert ('Runtime duration must be between180 and1800' in result.stderr or
            'invalid literal for int()' in result.stderr)
    assert not (tmp_path/'e').exists()


@pytest.mark.parametrize('case', ['valid', 'feedparser-missing', 'requests-missing', 'broken-parser', 'optimized-broken-parser', 'optimized-broken-requests'])
def test_effective_runtime_child_requires_news_before_admission(tmp_path, case):
    from scripts.certification.readonly_cache_probe import run_cache_probe
    startup = tmp_path/'startup'; startup.mkdir()
    package = startup/'yfinance'; package.mkdir()
    (package/'__init__.py').write_text('')
    (package/'cache.py').write_text('_readonly_cache_isolated=True\n_readonly_cache_locations=[]\n')
    (startup/'sitecustomize.py').write_text('def probe_stage(stage): pass\n')
    # Child-only import failures reproduce an otherwise healthy parent console.
    if case in {'feedparser-missing', 'requests-missing'}:
        name = case.split('-')[0]
        (startup/(name+'.py')).write_text("raise ModuleNotFoundError('controlled child-only dependency absence')\n")
    if case in {'broken-parser', 'optimized-broken-parser'}:
        (startup/'feedparser.py').write_text("from types import SimpleNamespace\n__version__='broken-child'\ndef parse(value): return SimpleNamespace(entries=[])\n")
    if case == 'optimized-broken-requests':
        (startup/'requests.py').write_text("__version__='broken-child'\nSession=None\n")
    evidence=tmp_path/'e'; evidence.mkdir()
    child_env=dict(os.environ, PYTHONPATH=str(startup), PR1108_YFINANCE_CACHE=str(tmp_path/'cache'))
    child_env.pop('PYTHONHOME', None)
    if case.startswith('optimized-'):
        child_env['PYTHONOPTIMIZE']='1'
    if case == 'valid':
        receipt=run_cache_probe(sys.executable,REPO,evidence,child_env,require_news_dependencies=True)
        assert 'CHILD_NEWS_DEPENDENCIES_VERIFIED' in receipt['stdout']
    else:
        with pytest.raises(RuntimeError,match='required news'):
            run_cache_probe(sys.executable,REPO,evidence,child_env,require_news_dependencies=True)
    receipt=json.loads((evidence/'child-cache-probe.json').read_text())
    assert receipt['required_news_dependencies'] and receipt['child_exited']
    assert not receipt['timed_out'] and receipt['exit_code']==(0 if case=='valid' else 1)
    assert not (evidence/'preflight-result.json').exists()


@pytest.mark.parametrize('case', ['pass', 'missing-dependency', 'timeout'])
def test_real_benchmark_preflight_claims_private_probe_before_startup(tmp_path, monkeypatch, case):
    from test_benchmark_capture_profile import write_capture_probe_startup
    from scripts.certification import readonly_cache_probe, pr1040_real_readonly_runtime_observation_adapter as adapter
    ns = functions(tmp_path)
    startup = tmp_path/'child-startup'; startup.mkdir()
    write_capture_probe_startup(startup, force_fallback=False)
    package = startup/'yfinance'; package.mkdir()
    (package/'__init__.py').write_text('')
    (package/'cache.py').write_text('_readonly_cache_isolated=True\n_readonly_cache_locations=[]\n')
    if case == 'missing-dependency':
        (startup/'ibapi.py').write_text("raise ModuleNotFoundError('controlled child-only SDK absence')\n")
    if case == 'timeout':
        (startup/'ibapi.py').write_text('import threading; threading.Event().wait()\n')
    actual_probe = readonly_cache_probe.run_cache_probe
    def bounded_probe(*args, **kwargs):
        # Only shorten the timeout fixture, keeping the real owner and child.
        return actual_probe(*args, **kwargs, **({'timeout': 1} if case == 'timeout' else {}))
    monkeypatch.setattr(readonly_cache_probe, 'run_cache_probe', bounded_probe)
    def write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True); path.write_text(json.dumps(value))
    manifest = ns['complete_manifest']()
    (tmp_path/'preparation/source-prepared.json').write_text(json.dumps(manifest))
    ns.update(benchmark_capture=True, benchmark_private_console=adapter.benchmark_private_console,
        os=types.SimpleNamespace(name='nt', environ=os.environ),
        sys=types.SimpleNamespace(version_info=(3,13,3), executable=sys.executable, stderr=sys.stderr),
        require_controller=lambda: {}, require_prepared=lambda: {'binding': ns['binding']()},
        session_check=lambda: None, verify_write_guards=lambda: None,
        supervisor=types.SimpleNamespace(require_clean_certification_worktree=lambda _:None,
            runtime_inventory=lambda: {'completed':True, 'runtimes':[]}, benchmark_conflict_check=lambda _:None),
        write_json=write, original_state=tmp_path/'absent-original',
        env=dict(os.environ, PYTHONPATH=os.pathsep.join((str(startup),str(REPO))),
                 PR1108_YFINANCE_CACHE=str(tmp_path/'cache')))
    target = tmp_path/'private'/'cache-probe'
    assert not target.exists()
    node = next(n for n in ast.walk(ast.parse(OWNER.read_text()))
                if isinstance(n, ast.If) and ast.unparse(n.test) == "phase == 'preflight'")
    code = compile(ast.Module(body=node.body, type_ignores=[]), str(OWNER), 'exec')
    if case == 'pass': exec(code, ns)
    else:
        with pytest.raises((RuntimeError, subprocess.TimeoutExpired)): exec(code, ns)
    receipt = json.loads((target/'child-cache-probe.json').read_text())
    assert receipt['child_exited'] is True
    assert receipt['timed_out'] == (case == 'timeout')
    assert receipt['retention_complete'] is True
    assert (target/'child-cache.stderr.log').exists()
    outcome = json.loads((tmp_path/'e/preflight-result.json').read_text())
    assert outcome['status'] == ('PASS' if case == 'pass' else 'FAIL')
    assert (tmp_path/'admission.json').exists() == (case == 'pass')
    if case != 'pass':
        assert outcome['stage'] == 'child_cache_isolation'
        assert outcome['reason'] == 'PREFLIGHT_REFUSED'
        assert outcome['observation_started'] is False
    assert not (tmp_path/'e/observation-attempt.json').exists()
    if case == 'missing-dependency':
        assert 'controlled child-only SDK absence' in receipt['stderr']


@pytest.mark.parametrize('receipt', [None, '{', 'null', '[]', '{}',
    '{"child_exited":false}', '{"child_exited":null}', '{"child_exited":"true"}',
    '{"child_exited":true}'])
def test_benchmark_package_requires_original_private_cleanup_receipt(tmp_path, receipt):
    private = tmp_path/'private'/'cache-probe'; private.mkdir(parents=True)
    if receipt is not None: (private/'child-cache-probe.json').write_text(receipt)
    evidence = tmp_path/'e'; evidence.mkdir()
    # A favorable public projection cannot conceal unresolved private ownership.
    (evidence/'child-cache-probe.json').write_text('{"child_exited":true}')
    node = next(n for n in ast.walk(ast.parse(OWNER.read_text()))
                if isinstance(n, ast.If) and ast.unparse(n.test) == "phase == 'package'")
    prefix = node.body[:next(i for i, n in enumerate(node.body) if isinstance(n, ast.With))]
    code = compile(ast.Module(body=prefix, type_ignores=[]), str(OWNER), 'exec')
    ns = dict(root=tmp_path, evidence=evidence, benchmark_capture=True, json=json)
    if receipt == '{"child_exited":true}': exec(code, ns)
    else:
        with pytest.raises(SystemExit, match='no archive'): exec(code, ns)
    assert not (tmp_path/'ross-natural-readonly-upload.zip').exists()


def test_pre_log_counts_are_diagnostic_only_and_do_not_export_identifiers(tmp_path):
    count = functions(tmp_path)['pre_log_counts']
    log = tmp_path/'stdout.log'
    assert count(log) == {'status': 'UNAVAILABLE'}
    log.write_text(
        '[SCANNER][SUMMARY] session=PRE candidates=50 survivors=5 watchlist=5 true_gate_pass_count=2 degraded_fallback_survivor_count=3 backfill_count=0 seeded_count=0 focus_eligible_count=2 execution_eligible_count=1 scanner_operational=True qualification_dead=False all_backfilled=False drop_reasons={}\n'
        '[ROSS][FOCUS][SUMMARY] evaluated=5 accepted=2 rejected=2 ranked_out=1\n'
        '[ROSS][INTENT_RESULT] symbol=PRIVATE outcome=NOT_CREATED reason=NO_TRIGGER_OR_SETUP\n'
        '[ROSS][BLOCKER] symbol=PRIVATE blocker=NO_SETUP_DETECTED reason=NO_TRIGGER_OR_SETUP\n'
        '[ROSS][BLOCKER] symbol=PRIVATE reason=TRIGGER_OWNER_MISMATCH\n'
        '[ROSS][BLOCKER] symbol=PRIVATE reason=SECRET\n'
        '[ROSS][INTENT_RESULT] symbol=PRIVATE outcome=CREATED reason=INTENT_CREATED\n'
        '[ROSS][INTENT_RESULT] symbol=PRIVATE outcome=CREATED reason=PAPER_MODE_FORCED_INTENT\n'
        'duplicate [ROSS][INTENT_RESULT] symbol=PRIVATE outcome=CREATED reason=INTENT_CREATED\n'
        '[ROSS][INTENT_RESULT] symbol=PRIVATE outcome=CREATED reason=INTENT_CREATED', encoding='utf-8')
    result = count(log)
    assert result['status'] == 'PARTIAL'
    assert result['scanner_rows'] == 1 and result['candidate_occurrences'] == 50
    assert result['watchlist_occurrences'] == 5 and result['focus_accepted_occurrences'] == 2
    assert result['intent_created_markers'] == result['intent_not_created_markers'] == 1
    assert result['blocker_markers'] == {'NO_TRIGGER_OR_SETUP': 1, 'TRIGGER_OWNER_MISMATCH': 1, 'OTHER': 1}
    assert 'PRIVATE' not in str(result) and 'SECRET' not in str(result)
    log.write_bytes(b'')
    assert count(log)['status'] == 'NO_MARKERS'
    log.write_bytes(b'X' * 8192 + b'[ROSS][BLOCKER] symbol=X reason=SECRET\n')
    assert count(log)['status'] == 'PARTIAL'
    assert not count(log)['blocker_markers']
