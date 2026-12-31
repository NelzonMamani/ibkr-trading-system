"""One local terminal, one read-only worker at a time. Never start, stop or reconfigure MDC."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from recording import Capture, public_status

RETRY = frozenset({'TRANSPORT_LOST','TRANSPORT_UNAVAILABLE','IBKR_1100','IBKR_1101',
                   'IBKR_502','IBKR_504','IBKR_1300'})
ROTATE_SECONDS = 14340
MIN_FREE = 2 * 1024**3


def now():
    return datetime.now(timezone.utc)


def result_of(folder):
    try:
        raw = json.loads((folder/'report.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def disposition(status, code, rev):
    mutations = status.get('mutations')
    if (not isinstance(mutations, dict) or set(mutations) != {'place','modify','cancel'}
            or any(type(v) is not int or v != 0 for v in mutations.values())
            or status.get('cleanup_verified') is not True
            or type(status.get('blocked_writes')) is not int
            or type(status.get('broker_connections_attempted')) is not int
            or status.get('source') != rev or status.get('mode') != 'READ_ONLY'
            or status.get('client') != 73 or status.get('mdc_client') != 71
            or status.get('paper_ready') is not False or status.get('blocked_writes') != 0
            or status.get('read_only_guards') != 'PASS'):
        return 'BLOCKED'
    if (code == 2 and status.get('status') == 'BLOCKED'
            and status.get('reason') in RETRY and status.get('broker_connections_attempted') in (0,1)):
        return 'BACKOFF'
    if (code == 0 and status.get('status') == 'READ_ONLY_COMPLETED'
            and status.get('paper_account_matched') is True and status.get('broker_connections_attempted') == 1
            and status.get('shutdown') == 'HOOKS_COMPLETE_AND_DISCONNECTED' and not status.get('reason')):
        return 'ROTATE'
    return 'BLOCKED'


def finish(child, folder):
    if child.poll() is None:
        (folder/'STOP').touch()
        try:
            child.wait(timeout=90)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=10)
    return child.returncode


class Reviews:
    """Bounded, asynchronous cache and analytics. No dependency on an active collector."""
    def __init__(self, executor, collect):
        self.pool = executor
        self.collect = collect
        self.waiting = None
        self.next = 0

    def poll(self, capture, *, closing=False):
        if self.waiting is not None:
            if not self.waiting.done() and not closing:
                return
            try:
                capture.add_review(self.waiting.result())
            except Exception as e:
                print('Supplementary MDC review skipped', type(e).__name__, flush=True)
            self.waiting = None
        if not closing and time.monotonic() >= self.next:
            self.waiting = self.pool.submit(self.collect, capture.run/'review', capture.start)
            self.next = time.monotonic()+60


def launch_worker(root, here, env, folder, request):
    child = subprocess.Popen([sys.executable, '-I', '-B', str(here/'worker.py'), 'continuous'],
                             cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
    try:
        with child.stdin as stream:
            stream.write((request+'\n').encode('ascii'))
    except BaseException:
        finish(child, folder)
        raise
    return child


def run_session(capture, root, here, env_for, account, stop, reviews):
    count = failures = 0
    reports = {}
    state = 'INTERRUPTED'
    stop_file = capture.run/'STOP'
    try:
        while not stop.is_set() and not stop_file.exists():
            if shutil.disk_usage(capture.run).free < MIN_FREE:
                state = 'LOW_DISK_SPACE'
                break
            count += 1
            folder = capture.run / f'worker_{count:05d}'
            folder.mkdir()
            capture.track(folder)
            started = time.monotonic()
            notified = False
            child = launch_worker(root, here, env_for(folder), folder, account)
            try:
                while child.poll() is None:
                    if stop.is_set() or stop_file.exists():
                        break
                    if shutil.disk_usage(capture.run).free < MIN_FREE:
                        state = 'LOW_DISK_SPACE'
                        break
                    elapsed = time.monotonic() - started
                    if elapsed >= ROTATE_SECONDS:
                        break
                    if not notified and (folder/'events.jsonl').is_file():
                        with (folder/'events.jsonl').open('rb') as events:
                            notified = any(json.loads(row).get('kind') == 'connected'
                                           for row in events.readlines(4096) if row.endswith(b'\n'))
                        if notified:
                            print('CONNECTED | PAPER read-only | client 73 | waiting for market data', flush=True)
                    reviews.poll(capture)
                    if capture.due(now()):
                        capture.seal(now(), reports)
                        reports = {}
                    stop.wait(2)
            finally:
                code = finish(child, folder)
            result = result_of(folder)
            reports[folder.name] = public_status(result)
            action = disposition(result, code, capture.revision)
            print(folder.name, action, reports[folder.name], flush=True)
            if state == 'LOW_DISK_SPACE':
                break
            if action == 'BLOCKED':
                state = 'BLOCKED'
                break
            if stop.is_set() or stop_file.exists():
                break
            if action == 'ROTATE':
                if time.monotonic() - started < ROTATE_SECONDS - 10:
                    state = 'UNEXPECTED_EARLY_EXIT'
                    break
                failures = 0
                continue
            if time.monotonic() - started > 600:
                failures = 0
            failures += 1
            delay = min(300, 30 * 2**min(4, failures-1))
            print('Transport down. Retrying in', delay, 'seconds. Check PAPER TWS.', flush=True)
            deadline = time.monotonic() + delay
            while not stop.is_set() and not stop_file.exists() and time.monotonic() < deadline:
                reviews.poll(capture)
                if capture.due(now()):
                    capture.seal(now(), reports, state='DISCONNECTED')
                    reports = {}
                stop.wait(2)
        else:
            state = 'STOPPED'
        if state == 'INTERRUPTED' and (stop.is_set() or stop_file.exists()):
            state = 'STOPPED'
    finally:
        reviews.poll(capture, closing=True)
        capture.seal(now(), reports, final=True, state=state)
        print('Collection ended', state, flush=True)
    return 0 if state == 'STOPPED' else 2


def supervise(base, root, here, cal, profile, account_prompt, require, revision):
    require(sys.flags.isolated and sys.flags.dont_write_bytecode, 'USE_PYTHON_ISOLATED')
    from zoneinfo import ZoneInfo
    require(now().astimezone(ZoneInfo('America/New_York')).date().isoformat()
            in cal['coverage']['days'], 'OUTSIDE_CALENDAR')
    require(shutil.disk_usage(base).free >= MIN_FREE, 'LESS_THAN_2_GIB_FREE')
    run = Path(tempfile.mkdtemp(prefix=now().strftime('%Y%m%dT%H%M%SZ-'), dir=base))
    print('Private working directory', run, flush=True)
    check = run / 'check'
    check.mkdir()
    proc = subprocess.run([sys.executable, '-I', '-B', str(here/'worker.py'), 'check'],
                          cwd=root, env=profile(check, cal), input=b'\n', capture_output=True, timeout=100)
    status = result_of(check)
    print('Offline check', public_status(status), flush=True)
    require(proc.returncode == 0 and status.get('status') == 'LOCAL_CHECK_OK'
            and status.get('source') == revision and status.get('read_only_guards') == 'PASS'
            and status.get('storage') == 'LOCAL_DATABASE_OK'
            and status.get('broker_connections_attempted') == status.get('blocked_writes') == 0,
            'LOCAL_CHECK_FAILED')
    sys.path.insert(0, str(here.parents[1]))
    from functools import partial
    from research.ross_selection.incremental import collect
    from research.ross_entry.observer import native_selection, review
    print('ROSS73_ENTRY | READ_ONLY | native selection and sealed MDC entry evidence')
    if status.get('sdk') == '9.81.1.post1':
        print('ROSS73_DAILY_V1 | Engine 1 | live shares / prior 20 sessions | bounded historical lots or MDC shares')
    else:
        print('ROSS73_DAILY_V1 | SDK unit profile unverified | discovery RVOL unavailable')
    print('Confirm PAPER TWS on localhost 7497, Read-Only API ON, no other Ross operator,')
    print('client 73 free and client 71 reserved for MDC. No order entry. Keep Windows awake.')
    require(input('Type READONLY to start, or press Enter to cancel: ') == 'READONLY', 'NOT_CONFIRMED')
    account = account_prompt()
    capture = Capture(base, run, now(), revision, native_review=native_selection)
    print('Ctrl+C to finish and seal the last ZIP. Upload folder', capture.out, flush=True)
    stop = threading.Event()
    previous = signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            return run_session(capture, root, here, lambda folder: profile(folder, cal),
                               account, stop, Reviews(pool, partial(collect, entry_review=review)))
    finally:
        signal.signal(signal.SIGINT, previous)
