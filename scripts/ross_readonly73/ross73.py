"""Local READ_ONLY sessions on the pinned IBKR checkout. No order-enabled command."""
import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from contextlib import contextmanager

HERE = Path(__file__).resolve().parent
REV = 'b9732ca547e45178a352e07a86671b4c2d93421a'
RVOL_DIGEST = '29e0be34f9f4c8094eaba8c2653e60de0cd81585b8c8e887f8a7b574baa3eba5'
CALENDAR = HERE / 'sessions.json'
DIGEST = 'be26c1d119766cb5d4dbc5c23e43ef29505c894d5430446f87d8562f94393bcc'
ENDPOINT = ('127.0.0.1',7497,73,'READ_ONLY')
UTC = timezone.utc

class Blocked(RuntimeError):
    pass

def require(test, code):
    if not test:
        raise Blocked(code)

def calendar():
    raw=CALENDAR.read_bytes()
    require(hashlib.sha256(raw).hexdigest()==DIGEST,'CALENDAR_CHANGED')
    return json.loads(raw)

def plan(now,cal):
    ny=ZoneInfo('America/New_York')
    for day,details in sorted(cal['coverage']['days'].items()):
        if details['status']!='OPEN' or day<'2026-12-29': continue
        opening=datetime.fromisoformat(day+'T09:30:00').replace(tzinfo=ny)
        start=max(opening+timedelta(minutes=5), now.astimezone(ny).replace(second=0,microsecond=0)+timedelta(minutes=5))
        if start+timedelta(minutes=21)<opening+timedelta(hours=1):
            return start.astimezone(UTC).isoformat()
    raise Blocked('SESSION_PLAN_EXPIRED')

def baseline():
    keep={'SYSTEMROOT','WINDIR','PATH','PATHEXT','TEMP','TMP','TMPDIR','USERPROFILE','HOME',
          'APPDATA','LOCALAPPDATA','HOMEDRIVE','HOMEPATH','PROGRAMDATA','COMSPEC','SYSTEMDRIVE',
          'PROGRAMFILES','PROGRAMFILES(X86)','PROCESSOR_ARCHITECTURE','LANG','LC_ALL','NUMBER_OF_PROCESSORS'}
    return {k:v for k,v in os.environ.items() if k.upper() in keep}

def profile(folder,cal):
    root=folder.resolve()
    # This profile is a separate process. No inherited trading overrides, account or credentials.
    env=baseline()
    # StorageEngine stores getpass.getuser() as run metadata. Windows lacks pwd.
    # Label this isolated workload without sending the operator login to the child.
    env.update(USERNAME='RossReadOnly73', RUN_MODE='READ_ONLY',RUN_MODE_EFFECTIVE='READ_ONLY',
        EXECUTION_ENABLED='false',EXECUTION_ENABLED_EFFECTIVE='false',
        IBKR_READONLY_ENABLED='true',IBKR_API_WRITE_ALLOWED='false',
        IBKR_ORDER_SUBMISSION_ENABLED='false',IBKR_ORDER_TRANSLATION_ENABLED='false',
        IBKR_FALLBACK_ENABLED='false',IBKR_HOST=ENDPOINT[0],IBKR_PORT='7497',IBKR_CLIENT_ID='73',
        IBKR_MARKET_DATA_TYPE='LIVE',IBKR_ORDER_ID_STATE_PATH=str(root/'order-id.json'),
        IBKR_GUARD_PERSIST_PATH=str(root/'submission-guard.json'),
        PERSISTENCE_SQLITE_PATH=str(root/'runtime.sqlite3'),SCANNER_FLOAT_CACHE_FILE=str(root/'float.json'),
        NEWS_CACHE_FILE=str(root/'news.json'),TRACE_LOG_DIR=str(root/'trace'),
        DECISION_TRACE_PATH=str(root/'decisions.jsonl'),PR1090_STOP_FILE=str(root/'STOP'),
        PR1090_EVIDENCE_DIR=str(root), ROSS_PAPER_RELEASE_ENABLED='0',
        FLATTEN_ON_STARTUP='false',FORCE_CLEAN_START='false',LIVE_EXECUTION_PROBE_MODE='false',
        SELECTED_STRATEGY='ross_momentum',ROSS_MOMENTUM_STRATEGY_ENABLED='true',
        STATISTICAL_INTRADAY_MOMENTUM_STRATEGY_ENABLED='false',MEAN_REVERSION_STRATEGY_ENABLED='false',
        RISK_PROFILE='MICRO',NEWS_ENABLED='true',NEWS_MAINTENANCE_ENABLED='true',
        ROSS_ISSUER_QUERY_ENABLED='true',ROSS_REQUIRE_NEWS='true',LEARNING_ENABLED='false',
        MANUAL_FOCUS_ENABLED='false',SCANNER_MODE='LIVE_READONLY',SCANNER_DATA_SOURCE='IBKR',
        SCANNER_TOP_GAINERS_COUNT='15',IBKR_MAX_SYMBOLS_PER_CYCLE='15',TOPN_MAX_SYMBOLS_PER_STRATEGY='15',
        WATCHLIST_MAX_SYMBOLS_PER_STRATEGY='15',FOCUS_MAX_SYMBOLS_PER_STRATEGY='5',
        MARKET_SESSION_COVERAGE=json.dumps(cal['coverage'],separators=(',',':')),
        MARKET_HOLIDAYS=cal['holidays'],MARKET_HALF_DAYS=cal['half_days'],MARKET_EARLY_CLOSE_TIME=cal['early_close'])
    return env

@contextmanager
def single_worker(base):
    # Hold a kernel file lock for the worker lifetime, including graceful shutdown.
    with (base/'session.lock').open('a+b') as handle:
        handle.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            raise Blocked('ANOTHER_LOCAL_CHECK_OR_OBSERVATION_IS_ACTIVE') from None
        yield

@contextmanager
def source(repo):
    # Extract tracked code only. Never checkout, reset, fetch, clean or use the user's .env or state.
    with tempfile.TemporaryDirectory(prefix='ross73-') as name:
        target=Path(name)
        archive=target/'code.zip'
        git=['git','--no-replace-objects','-C',str(repo)]
        res=subprocess.run([*git,'archive','--format=zip','-o',str(archive),REV,'src','scripts/certification'],
                           env=dict(baseline(),GIT_NO_LAZY_FETCH='1',GIT_TERMINAL_PROMPT='0'),capture_output=True,timeout=90)
        require(res.returncode==0,'PINNED_GIT_SOURCE_MISSING: use the original local repository containing '+REV)
        with zipfile.ZipFile(archive) as z:
            require(z.comment==REV.encode(),'ARCHIVE_COMMIT_MISMATCH')
            for entry in z.infolist():
                f=entry.filename
                if entry.is_dir() or not f.endswith(('.py','.json','.csv','.txt','.sql','.toml','.ini','.xml','.yaml','.yml')):continue
                require(not any(x in f for x in ('..',':',chr(92))) and f.startswith(('src/','scripts/certification/')) and
                        (entry.external_attr>>16)&0o170000 != 0o120000,'ARCHIVE_PATH')
                z.extract(entry,target)
        require((target/'src/core/orchestrator.py').is_file(),'INCOMPLETE_CORE')
        metric=target/'src/scanner/ross_readonly_rvol.py'
        require(metric.is_file() and hashlib.sha256(metric.read_bytes().replace(b'\r\n',b'\n')).hexdigest()
                ==RVOL_DIGEST,'RVOL_SOURCE_MISMATCH')
        yield target

def account_prompt():
    require(sys.stdin.isatty(),'INTERACTIVE_TERMINAL_REQUIRED')
    a=getpass.getpass('Expected PAPER account (hidden, stays local): ').strip()
    require(re.fullmatch(r'DUK?[0-9]+',a),'PAPER_ACCOUNT_FORMAT')
    return a

def preflight(root,cal,state=None,expected=None,planned=None):
    cmd=[sys.executable,'-I','-B',str(root/'scripts/certification/ross_paper_release_operator.py'),
         '--check-only','--calendar',str(CALENDAR),'--calendar-sha256',DIGEST,
         '--planned-start',planned or plan(datetime.now(UTC),cal)]
    if state is not None:cmd+=['--state',str(state.resolve())]
    env=baseline()
    if expected:env['ROSS_PAPER_EXPECTED_ACCOUNT']=expected
    result=subprocess.run(cmd,cwd=root,env=env,capture_output=True,timeout=90)
    try:report=json.loads(result.stdout)
    except ValueError:raise Blocked('PAPER_CHECK_IMPORT_OR_RUNTIME_FAILURE') from None
    require(result.returncode in (0,2) and report.get('paper_ready') is False and
            report.get('native_acceptance')=='PENDING' and isinstance(report.get('checks'),dict),'INVALID_CHECK_REPORT')
    return report

def launch(args):
    cal=calendar()
    base=Path.home()/'RossReadOnly73'
    base.mkdir(exist_ok=True)
    with single_worker(base),source(args.repo) as root:
        if args.continuous:
            require(os.name=='nt','OBSERVE_REQUIRES_WINDOWS_PC')
            sys.path.insert(0,str(HERE))
            from continuous import supervise
            return supervise(base, root, HERE, cal, profile, account_prompt, require, REV)
        if args.paper_check:
            # Offline checks only. The operator's writable branch is never invoked.
            result=preflight(root,cal,args.state,account_prompt(),args.planned_start)
            print(json.dumps(result,indent=2))
            return 2 if result['blocked_checks'] else 0
        run=Path(tempfile.mkdtemp(dir=base,prefix=datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ-')))
        print('Private report directory',run,flush=True)
        request=''
        if args.observe:
            require(os.name=='nt','OBSERVE_REQUIRES_WINDOWS_PC')
            print('Confirm TWS is signed into PAPER, API Read-Only is ON, 7497 is its local port,')
            print('MDC alone uses 71, 73 is free, no other Ross runtime or orders are running,')
            print('and there is market data capacity for this short test.')
            print('Reads paper positions and settled USD status. No order placement or cancellation.')
            require(input('Type READONLY to observe, or press Enter to stop: ')=='READONLY','NOT_CONFIRMED')
            request=account_prompt()
        mode='observe' if args.observe else 'check'
        cmd=[sys.executable,'-I','-B',str(HERE/'worker.py'),mode]
        env=profile(run,cal)
        # Account is never put on the process command line or in the report.
        proc=subprocess.Popen(cmd,cwd=root,env=env,stdin=subprocess.PIPE,
                              stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            proc.communicate((request+'\n').encode(),timeout=330)
        except (KeyboardInterrupt,subprocess.TimeoutExpired):
            (run/'STOP').touch()
            try:proc.wait(timeout=45)
            except subprocess.TimeoutExpired:
                proc.kill();proc.wait()
            raise Blocked('OBSERVATION_INTERRUPTED_REVIEW_LOCAL_REPORT')
        path=run/'report.json'
        require(path.is_file(),'WORKER_INCOMPLETE_CHECK_INTERPRETER_AND_DEPENDENCIES')
        report=json.loads(path.read_text(encoding='utf-8'))
        print(json.dumps(report,indent=2))
        return 0 if proc.returncode==0 and report.get('status') in ('LOCAL_CHECK_OK','READ_ONLY_COMPLETED') else 2

def cli():
    p=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    g=p.add_mutually_exclusive_group()
    g.add_argument('--continuous',action='store_true',help='Collect READ_ONLY with MDC until Ctrl+C, including overnight')
    g.add_argument('--observe',action='store_true',help='Bounded READ_ONLY Core session with local TWS')
    g.add_argument('--paper-check',action='store_true',help='Offline original --check-only; no broker')
    p.add_argument('--repo',type=Path,default=Path.cwd())
    p.add_argument('--state',type=Path,help='Existing private PAPER state directory, only for --paper-check')
    p.add_argument('--planned-start',help='Optional timezone-aware ISO planned start for --paper-check')
    args=p.parse_args()
    if not args.paper_check and (args.state or args.planned_start):p.error('State and time are for --paper-check only')
    try:return launch(args)
    except Blocked as e:print('Stopped.',e);return 2
    except (Exception,KeyboardInterrupt) as e:
        print('Stopped.',type(e).__name__,'Check Python 3.12, Git, tzdata and the original project dependencies.');return 2

if __name__=='__main__':raise SystemExit(cli())
