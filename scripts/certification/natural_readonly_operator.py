# Operator-only filesystem/preflight/observation phases. Not imported by production.
import hashlib, json, os, shutil, subprocess, sys, zipfile, time
from datetime import datetime, timezone
from pathlib import Path
phase, root_text, expected, *duration_args = sys.argv[1:]
if len(duration_args) != len(set(duration_args)):
    raise SystemExit('Duplicate operator options are not allowed')
opt_ins = ('--benchmark-capture', '--reviewed-calendar', '--premarket', '--ordinary-rth')
if any(arg not in opt_ins for index,arg in enumerate(duration_args)
       if any(value.startswith('--') for value in duration_args[:index])):
    raise SystemExit('Runtime duration must precede opt-in switches')
benchmark_capture = '--benchmark-capture' in duration_args
reviewed_calendar = '--reviewed-calendar' in duration_args
premarket = '--premarket' in duration_args
ordinary_rth = '--ordinary-rth' in duration_args
for option in opt_ins:
    if option in duration_args:
        duration_args.remove(option)
if globals().get('benchmark_capture', False) and not reviewed_calendar:
    raise SystemExit('Benchmark capture requires the exact reviewed calendar opt-in')
if len(duration_args) > 1:
    raise SystemExit('At most one bounded runtime duration is allowed')
runtime_seconds = int(duration_args[0]) if duration_args else 180
if not 180 <= runtime_seconds <= 1800:
    raise SystemExit('Runtime duration must be between180 and1800 seconds')
if globals().get('benchmark_capture', False) and runtime_seconds != 180:
    raise SystemExit('Benchmark capture runtime must remain180 seconds')
if premarket and (not reviewed_calendar or benchmark_capture or runtime_seconds != 900):
    raise SystemExit('PRE requires the reviewed calendar, 900 seconds and no benchmark capture.')
if ordinary_rth and (reviewed_calendar or premarket or benchmark_capture or runtime_seconds != 900):
    raise SystemExit('Ordinary RTH requires 900 seconds without other session or capture enrollment.')
if (premarket or ordinary_rth) and any(os.environ.get(key, '').strip() for key in (
        'FORCE_SESSION', 'SESSION_OVERRIDE', 'MARKET_SESSION_OVERRIDE',
        'SESSION_PHASE_OVERRIDE', 'READONLY_BENCHMARK_CAPTURE')):
    raise SystemExit('Observation enrollment conflicts with an inherited session or benchmark override.')
if phase not in ('prepare', 'preflight', 'observe', 'package', 'seal'):
    raise SystemExit('Unknown operator phase')
root = Path(root_text); repo = root/'s'; evidence = root/'e'; state = root/'state'
# Bootstrap and import costs are inside the outer process budget. Record them
# before repository imports; no provider/broker operation is performed here.
_timing_started = time.monotonic()
_timing_rows = []
def preflight_timing(stage):
    if phase not in ('prepare', 'preflight', 'package'):
        return
    timing_dir = root/'preparation' if phase == 'prepare' else evidence
    timing_dir.mkdir(parents=True, exist_ok=True)
    _timing_rows.append({'stage': stage, 'utc': datetime.now(timezone.utc).isoformat(),
                         'elapsed_seconds': time.monotonic() - _timing_started})
    target = timing_dir/(phase+'-timing.json')
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps({'pid': os.getpid(), 'stages': _timing_rows}, indent=2))
    temporary.replace(target)
preflight_timing('python_entry_before_repository_imports')
sys.path.insert(0, str(repo)); os.chdir(repo)
if hasattr(sys.modules.get('sitecustomize'), 'offline'):
    raise SystemExit('Offline pytest hook present: observation must use a separate process.')
from scripts.certification.pr1040_real_readonly_runtime_observation_adapter import build_safe_readonly_env, assert_safe_runtime_env, benchmark_private_console
from src.config.config_registry import CONFIG_REGISTRY
preflight_timing('adapter_and_registry_imports_complete')

def pre_log_counts(path):
    """Count complete PRE log markers only. Not unique symbols, approvals or broker outcomes."""
    import re
    from collections import Counter

    scanner = re.compile(r'\[SCANNER\]\[SUMMARY\] session=PRE candidates=([0-9]{1,6}) '
                         r'survivors=[0-9]{1,6} watchlist=([0-9]{1,6}) true_gate_pass_count=')
    focus = re.compile(r'\[ROSS\]\[FOCUS\]\[SUMMARY\] evaluated=[0-9]{1,6} accepted=([0-9]{1,6}) '
                       r'rejected=[0-9]{1,6} ranked_out=[0-9]{1,6}')
    intent = re.compile(r'\[ROSS\]\[INTENT_RESULT\] symbol=\S+ outcome=(CREATED|NOT_CREATED) reason=(\S+)')
    blocker = re.compile(r'\[ROSS\]\[BLOCKER\] symbol=\S+ (?:blocker=\S+ )?reason=(\S+)')
    reasons = {'CONFLICT_FLAG', 'NO_TRIGGER_OR_SETUP', 'TRIGGER_OWNER_MISMATCH',
               'AH_LIVE_POLICY', 'TRIGGER_WITHOUT_INTENT'}
    counts = dict(scanner_rows=0, candidate_occurrences=0, watchlist_occurrences=0,
                  focus_rows=0, focus_accepted_occurrences=0, intent_created_markers=0,
                  intent_not_created_markers=0)
    blockers = Counter()
    partial = False
    try:
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 64 * 1024 * 1024:
            return {'status': 'UNAVAILABLE'}
        with path.open('rb') as stream:
            while raw := stream.readline(8192):
                if not raw.endswith(b'\n'):
                    partial = True
                    while raw and not raw.endswith(b'\n'):
                        raw = stream.readline(8192)
                    continue
                line = raw.decode('utf-8').rstrip('\r\n')
                if match := scanner.match(line):
                    counts['scanner_rows'] += 1
                    counts['candidate_occurrences'] += int(match[1])
                    counts['watchlist_occurrences'] += int(match[2])
                elif match := focus.fullmatch(line):
                    counts['focus_rows'] += 1
                    counts['focus_accepted_occurrences'] += int(match[1])
                elif match := intent.fullmatch(line):
                    if match[1] == 'NOT_CREATED':
                        counts['intent_not_created_markers'] += 1
                    elif match[2] == 'INTENT_CREATED':
                        counts['intent_created_markers'] += 1
                    else:
                        partial = True
                elif match := blocker.fullmatch(line):
                    blockers[match[1] if match[1] in reasons else 'OTHER'] += 1
                elif line.startswith(('[SCANNER][SUMMARY]', '[ROSS][FOCUS][SUMMARY]',
                                      '[ROSS][INTENT_RESULT]', '[ROSS][BLOCKER]')):
                    partial = True
    except (OSError, UnicodeError):
        return {'status': 'UNAVAILABLE'}
    status = 'MARKERS_ONLY' if any(counts.values()) or blockers else 'NO_MARKERS'
    return dict(counts, blocker_markers=dict(blockers), status='PARTIAL' if partial else status)


def _december_benchmark_review():
    # The evidence commit precedes the integration that references it.
    return (
        'docs/ross/READ_ONLY_BENCHMARK_CALENDAR_REVIEW_20261130.json',
        'af70a9ab1984bef0a864e39b94730b494a7e6f65',
        'aa3b2a1d03339b9971b7b740f9fbc83ecd0b6aad',
        'b02d2a55bd6a46cba8920592d318264cdea22834c1c55fd0b620bd0bb758b613',
    )

def reviewed_calendar_environment(checkout, enabled, safe_env, source_head):
    """Use the built-in reviewed input for this READ_ONLY profile and date.

    No caller-supplied calendar/configuration or ambient enrollment authority.
    Calendar owners must still be identical to the receipt's reviewed source;
    the caller separately pins the accepted harness commit passed as expected.
    """
    ordinary = globals().get('ordinary_rth', False)
    if not enabled and not ordinary:
        return {}, {'enabled': False}
    assert_safe_runtime_env(safe_env)
    if (safe_env.get('IBKR_CLIENT_ID') != '71' or safe_env.get('IBKR_HOST') != '127.0.0.1'
            or safe_env.get('IBKR_PORT') != '7497'):
        raise SystemExit('Reviewed calendar requires the existing exact local client71 scope.')
    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=checkout, text=True).strip()
    if head != source_head:
        raise SystemExit('Reviewed-calendar source pin differs from the owned checkout.')
    path = 'docs/ross/PR1226_OFFICIAL_CALENDAR_REVIEW_20261114.json'
    review_commit = '196c45f0c34749aa17d74c67022656d0e6837f60'
    reviewed_hash = 'd487d73d2e0f9ef44a4345dbf4269da9e945589333c10fface07cc393cab99cd'
    holidays, half_days = '2026-11-26', '2026-11-27'
    benchmark = globals().get('benchmark_capture', False)
    if benchmark or ordinary or globals().get('premarket', False):
        from src.utils.time_utils import to_ny_time
        benchmark_date = to_ny_time(datetime.now(timezone.utc)).date().isoformat()
        if benchmark_date > '2026-12-31':
            raise SystemExit('Benchmark date is outside reviewed calendar coverage.')
        if benchmark_date >= '2026-12-01':
            path, review_commit, review_blob, reviewed_hash = _december_benchmark_review()
            holidays, half_days = '2026-12-25', '2026-12-24'
            try:
                git = ['git', '--no-replace-objects']
                subprocess.check_output([*git, 'merge-base', '--is-ancestor', review_commit, head],
                    cwd=checkout, stderr=subprocess.DEVNULL)
                for revision in (review_commit, head):
                    actual_blob = subprocess.check_output([*git, 'rev-parse', revision+':'+path],
                        cwd=checkout, text=True, stderr=subprocess.DEVNULL).strip()
                    if actual_blob != review_blob:
                        raise SystemExit('December benchmark calendar Git blob differs from reviewed input.')
            except subprocess.CalledProcessError:
                raise SystemExit('December benchmark calendar evidence commit is not bound to this checkout.') from None
    raw = (checkout/path).read_bytes()
    normalized = raw.replace(b'\r\n', b'\n')
    if b'\r' in normalized or hashlib.sha256(normalized).hexdigest() != reviewed_hash:
        raise SystemExit('Reviewed calendar evidence bytes differ; no admission.')
    reviewed = json.loads(normalized)
    for item in reviewed['files'].values():
        if hashlib.sha256(item['utf8'].encode('utf-8')).hexdigest() != item['sha256']:
            raise SystemExit('Reviewed calendar embedded input hash differs.')
    manifest = json.loads(reviewed['files']['source_manifest.json']['utf8'])
    for path, wanted in manifest['blobs'].items():
        actual = subprocess.check_output(['git', 'rev-parse', source_head+':'+path], cwd=checkout, text=True).strip()
        if actual != wanted:
            raise SystemExit('Calendar/configuration source owner changed since receipt review.')
    coverage = reviewed['files']['calendar_receipt.json']['utf8']
    updates = dict(ROSS_NEXT_SESSION_CATALYST_ENABLED='false' if benchmark else 'true', MARKET_SESSION_COVERAGE=coverage,
                   MARKET_HOLIDAYS=holidays, MARKET_HALF_DAYS=half_days, MARKET_EARLY_CLOSE_TIME='13:00')
    if ordinary:
        updates['ROSS_NEXT_SESSION_CATALYST_ENABLED'] = 'false'
    return updates, {'enabled': enabled,
        **({'phase': 'RTH'} if ordinary else {}), 'review_commit': review_commit,
        'reviewed_source': manifest['commit'], 'source_head': head,
        'evidence_sha256': reviewed_hash, 'checkout_bytes_sha256': hashlib.sha256(raw).hexdigest(),
        'calendar_sha256': reviewed['files']['calendar_receipt.json']['sha256']}

env = dict(os.environ)
env.pop('PR1108_CACHE_PROBE_TRACE', None)
env.pop('PYTHONHOME', None)
env.pop('PYTHONSTARTUP', None)
env.pop('READONLY_BENCHMARK_CAPTURE', None)
for key in ('FORCE_SESSION', 'SESSION_OVERRIDE', 'MARKET_SESSION_OVERRIDE'):
    env.pop(key, None)
for entry in CONFIG_REGISTRY.values():
    for key in entry.get('env', ()):
        env.pop(key, None)
for key in tuple(env):
    if key.startswith('PR1090_') or key.startswith('ROSS_'):
        env.pop(key, None)
env = build_safe_readonly_env(env)
env.update(PYTHONPATH=os.pathsep.join((str(state/'startup'),str(repo))), PYTHONUNBUFFERED='1',
    PR1108_YFINANCE_CACHE=str(state/'yfinance'),
    IBKR_HOST='127.0.0.1', IBKR_PORT='7497', IBKR_CLIENT_ID='71',
    IBKR_ORDER_TRANSLATION_ENABLED='false', LIVE_EXECUTION_PROBE_MODE='false',
    IBKR_FALLBACK_ENABLED='false', ROSS_ISSUER_QUERY_ENABLED='true', ROSS_REQUIRE_NEWS='true',
    NEWS_ENABLED='true', NEWS_MAINTENANCE_ENABLED='true',
    SCANNER_TOP_GAINERS_COUNT='50', TOPN_MAX_SYMBOLS_PER_STRATEGY='50',
    WATCHLIST_MAX_SYMBOLS_PER_STRATEGY='15', FOCUS_MAX_SYMBOLS_PER_STRATEGY='5',
    IBKR_ORDER_ID_STATE_PATH=str(state/'order-id.json'),
    IBKR_GUARD_PERSIST_PATH=str(state/'submission-guard.json'),
    SCANNER_FLOAT_CACHE_FILE=str(state/'float.json'), NEWS_CACHE_FILE=str(state/'news.json'),
    PERSISTENCE_SQLITE_PATH=str(state/'runtime.sqlite3'), DECISION_TRACE_PATH=str(state/'decision-trace.jsonl'))
calendar_updates, calendar_enrollment = reviewed_calendar_environment(repo, reviewed_calendar, env, expected)
env.update(calendar_updates)
if globals().get('benchmark_capture', False):
    env.update(READONLY_BENCHMARK_CAPTURE='BENCHMARK_CAPTURE_V1', IBKR_MARKET_DATA_TYPE='LIVE',
        NEWS_ENABLED='false', NEWS_MAINTENANCE_ENABLED='false', ROSS_ISSUER_QUERY_ENABLED='false',
        ROSS_REQUIRE_NEWS='false')
assert_safe_runtime_env(env)
original_state = Path(os.environ.get('IBKR_ORDER_ID_STATE_PATH') or Path.home()/'.ibkr_order_id_state.json')
os.environ.clear(); os.environ.update(env)
from src.ibkr.evidence_safety import capture_console, install_console_protection, scan_artifacts, write_json
from scripts.certification import pr1090_terminal_observation_supervisor as supervisor
from src.ibkr.mutation_audit import require_zero_attempts, snapshot
preflight_timing('supervisor_imports_complete')
def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
def check_stop():
    stops = {'prepare': root/'preparation/STOP_REQUESTED', 'preflight': evidence/'preflight.stop',
             'package': evidence/'package.stop', 'seal': root/'seal.stop'}
    if phase in stops and stops[phase].exists():
        raise SystemExit('Owned phase stop requested; no admission.')

def source_manifest():
    preflight_timing('source_enumeration_begin')
    check_stop()
    paths = subprocess.check_output(['git','ls-files','-z'], cwd=repo).decode().split('\0')
    preflight_timing('source_enumeration_complete_hashing_begin')
    manifest = {}
    for name in paths:
        check_stop()
        if name:
            manifest[name] = digest(repo/name)
    check_stop()
    preflight_timing('source_hashing_complete')
    return manifest
# These records are local bindings, never reusable admission authority.
def canonical_config(value):
    # Registry calendars contain sets; repr(set) is process/hash-seed dependent.
    if isinstance(value, dict):
        return {str(key): canonical_config(item) for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (set, frozenset)):
        return sorted((canonical_config(item) for item in value), key=lambda item: json.dumps(item, sort_keys=True))
    if isinstance(value, (list, tuple)):
        return [canonical_config(item) for item in value]
    if hasattr(value, 'isoformat'):
        return {'type': type(value).__name__, 'iso': value.isoformat()}
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError('Unsupported configuration binding type')

def binding():
    from src.config.config_resolver import get_config
    actual_head = subprocess.check_output(['git','rev-parse','HEAD'], cwd=repo, text=True).strip()
    if actual_head != expected:
        raise SystemExit('Pinned source root does not match expected commit.')
    updates, enrollment = reviewed_calendar_environment(repo, globals().get('reviewed_calendar', False), os.environ, expected)
    if any(os.environ.get(key) != value for key, value in updates.items()):
        raise SystemExit('Reviewed calendar environment changed after admission.')
    if globals().get('premarket', False):
        enrollment['phase'] = 'PRE'
    return {'root': str(root.resolve()), 'head': actual_head,
        'calendar_enrollment': enrollment, 'runtime_profile': 'BENCHMARK_CAPTURE_V1' if globals().get('benchmark_capture', False) else None,
        'tree': subprocess.check_output(['git','rev-parse','HEAD^{tree}'], cwd=repo, text=True).strip(),
        'seconds': runtime_seconds, 'config': {key: canonical_config(get_config(key)) for key in CONFIG_REGISTRY},
        'hook': digest(state/'startup/sitecustomize.py'),
        'hook_source': digest(repo/'scripts/certification/readonly_cache_sitecustomize.py'),
        'python': str(Path(sys.executable).resolve())}

def complete_manifest():
    manifest = source_manifest()
    if not manifest or any(value is None for value in manifest.values()):
        raise SystemExit('Tracked source missing or not a regular readable file.')
    return manifest

def require_prepared():
    saved = json.loads((root/'preparation/prepared.json').read_text())
    if saved['binding'] != binding():
        raise SystemExit('Preparation root/pin/tree/config/hook/duration binding changed.')
    receipt = json.loads((root/'preparation/prepare-process.process.json').read_text(encoding='utf-8-sig'))
    if not (receipt['exited'] and receipt['timely_exit_verified'] and receipt['exit_code'] == 0):
        raise SystemExit('Preparation OS exit is not verified timely success.')
    if saved['binding']['hook'] != saved['binding']['hook_source']:
        raise SystemExit('Prepared hook differs from tracked hook source.')
    return saved

def session_check():
    from src.config.system_config import get_current_market_session
    now = datetime.now(timezone.utc)
    # Same configured calendar/session owner, including holidays and early close.
    # Reserve the whole supervisor envelope, not just runtime, before RTH ends.
    from datetime import timedelta
    if globals().get('reviewed_calendar', False):
        reviewed_calendar_environment(repo, True, os.environ, expected)
        if globals().get('premarket', False):
            return supervisor.require_premarket_window(now, runtime_seconds)
        from src.market_data.session_pct_change import covered_opening_window
        start = covered_opening_window(now)
        end = covered_opening_window(now + timedelta(seconds=runtime_seconds + 360))
        if (start is None or end is None or start.phase != 'RTH_OPEN' or end.phase != 'RTH_OPEN'
                or start.fingerprint != end.fingerprint):
            raise SystemExit('Full opt-in observation envelope must stay in one reviewed RTH_OPEN window.')
        if globals().get('benchmark_capture', False) and (now-start.current_open).total_seconds() < 16*60:
            raise SystemExit('Benchmark capture requires16 completed current-session minutes.')
    if globals().get('ordinary_rth', False):
        from src.config.config_resolver import get_config
        from src.utils.time_utils import to_ny_time
        date = to_ny_time(now).date().isoformat()
        coverage = json.loads(get_config('MARKET_SESSION_COVERAGE'))
        if coverage['days'].get(date, {}).get('status') != 'OPEN':
            raise SystemExit('Ordinary RTH date is outside the reviewed exchange calendar.')
    if (get_current_market_session(now) != 'RTH' or
            get_current_market_session(now + timedelta(seconds=runtime_seconds + 360)) != 'RTH'):
        raise SystemExit('Requires normal configured RTH with runtime and finalization time remaining; no session override.')

def verify_write_guards():
    from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
    from ibapi.client import EClient
    from src.ibkr.read_only_guard import assert_read_only_allows
    for action in ('PLACE_ORDER','MODIFY_ORDER','CANCEL_ORDER'):
        try: assert_read_only_allows(action)
        except RuntimeError: pass
        else: raise SystemExit('Write guard not enforced.')
    if not all(getattr(getattr(EClient, name), '_mutation_audited', False)
               for name in ('placeOrder','cancelOrder','reqGlobalCancel')):
        raise SystemExit('Independent SDK attempt instrumentation missing.')
    if not getattr(IbkrClient.submit_order, '_mutation_audited', False):
        raise SystemExit('Native submit-order attempt instrumentation missing.')
    require_zero_attempts(snapshot())

def operator_unchanged():
    saved = json.loads((root/'operator-state-source.json').read_text())
    return digest(Path(saved['path'])) == saved['sha256']

def require_controller():
    controller = json.loads((root/'runner.json').read_text(encoding='utf-8-sig'))
    if controller['token'] != os.environ.get('READONLY_ADMISSION_TOKEN'):
        raise SystemExit('Admission requires the original live runner; no resume.')
    parent = os.getppid()
    if os.name == 'nt':
        from src.runtime.process_identity import require_live_windows_ancestor
        # A venv redirector may intervene. Parent links need retained-handle OS
        # facts, not the full argv/CIM query used by the startup handshake.
        require_live_windows_ancestor(controller['pid'], controller['creation_token'])
    elif parent != controller['pid']:
        raise SystemExit('Admission controller changed.')
    return controller

if phase == 'prepare':
    preparation = root/'preparation'
    if (preparation/'prepared.json').exists() or evidence.exists() or state.exists():
        raise SystemExit('Preparation already attempted; fresh root required.')
    if os.name != 'nt' or sys.version_info[:3] != (3, 13, 3):
        raise SystemExit('Requires the accepted Windows Python 3.13.3 interpreter.')
    supervisor.require_clean_certification_worktree(expected)
    state.mkdir()
    startup = state/'startup'; startup.mkdir()
    shutil.copy2(repo/'scripts/certification/readonly_cache_sitecustomize.py', startup/'sitecustomize.py')
    m0 = complete_manifest()
    write_json(preparation/'source-prepared.json', m0)
    write_json(preparation/'prepared.json', {'binding': binding(), 'comparison_only': True})
elif phase == 'preflight':
    preflight_stage = 'initialization'
    try:
        evidence.mkdir(exist_ok=True)
        require_controller()
        prepared = require_prepared()
        with (benchmark_private_console(root/'private'/'preflight') if globals().get('benchmark_capture', False) else capture_console(evidence/'preflight')):
            preflight_stage = 'platform'
            preflight_timing(preflight_stage)
            if os.name != 'nt' or sys.version_info[:3] != (3, 13, 3):
                raise SystemExit('Requires the accepted Windows Python 3.13.3 interpreter.')
            preflight_stage = 'source_integrity'
            preflight_timing(preflight_stage)
            supervisor.require_clean_certification_worktree(expected)
            preflight_stage = 'initial_runtime_inventory'
            preflight_timing(preflight_stage)
            inventory = supervisor.runtime_inventory()
            write_json(evidence/'initial-runtime-inventory.json', inventory)
            if not inventory['completed']:
                raise SystemExit('Initial runtime inventory incomplete: '+inventory.get('error_type','UNKNOWN')+
                    '; elapsed='+str(inventory.get('elapsed_seconds','unknown'))+
                    's; timeout='+str(inventory.get('timeout_seconds',15))+'s; no launch.')
            if inventory['runtimes']:
                raise SystemExit('Pre-existing Ross runtime; no launch.')
            if globals().get('benchmark_capture', False):
                supervisor.benchmark_conflict_check(root)
            preflight_stage = 'session'
            preflight_timing(preflight_stage)
            from src.config.config_resolver import get_config
            session_check()
            preflight_stage = 'news_maintenance_configuration'
            preflight_timing(preflight_stage)
            news_config = {key:get_config(key) for key in ('NEWS_ENABLED','NEWS_MAINTENANCE_ENABLED',
                          'ROSS_ISSUER_QUERY_ENABLED','NEWS_REFRESH_SECONDS_RTH','NEWS_TOTAL_BUDGET_S')}
            if not globals().get('benchmark_capture', False) and not all(news_config[key] is True for key in ('NEWS_ENABLED','NEWS_MAINTENANCE_ENABLED','ROSS_ISSUER_QUERY_ENABLED')):
                raise SystemExit('Canonical news maintenance configuration not enabled; no launch.')
            write_json(evidence/'news-maintenance-config.json', news_config)
            preflight_stage = 'write_guards'
            preflight_timing(preflight_stage)
            verify_write_guards()
            # Cache-location configuration only. Child startup must fail closed if
            # this cannot be installed; no provider fetch or event-loop-policy edit.
            preflight_stage = 'child_cache_isolation'
            preflight_timing(preflight_stage)
            hook = state/'startup/sitecustomize.py'
            from scripts.certification.readonly_cache_probe import run_cache_probe
            probe_dir = root/'private'/'cache-probe' if globals().get('benchmark_capture', False) else evidence
            run_cache_probe(sys.executable, repo, probe_dir, env, require_news_dependencies=not globals().get('benchmark_capture', False),
                **({'require_capture_dependencies':True} if globals().get('benchmark_capture',False) else {}))
            if globals().get('benchmark_capture', False):
                if any(path.stat().st_size > 512*1024 for path in probe_dir.glob('*.log')):
                    raise SystemExit('Private cache-probe log limit exceeded; no capture admission.')
                raw_probe = json.loads((probe_dir/'child-cache-probe.json').read_text())
                write_json(evidence/'child-cache-probe.json', {key: raw_probe.get(key) for key in
                    ('child_exited','exit_code','pid','timed_out','elapsed_seconds')})
            write_json(evidence/'operator-startup-config.json', {'scope': 'yfinance cache location only',
                'sha256': digest(hook), 'source': hook.read_text(), 'path': str(hook)})
            preflight_stage = 'baseline_finalization'
            preflight_timing(preflight_stage)
            m1 = complete_manifest()
            if m1 != json.loads((root/'preparation/source-prepared.json').read_text()):
                raise SystemExit('Fresh source M1 differs from M0; preparation is never refreshed.')
            supervisor.require_clean_certification_worktree(expected)
            if prepared['binding'] != binding():
                raise SystemExit('Final guard/config/hook binding changed.')
            premarket_window = session_check()
            inventory = supervisor.runtime_inventory()
            write_json(evidence/'admission-runtime-inventory.json', inventory)
            if not inventory['completed'] or inventory['runtimes']:
                raise SystemExit('Final runtime inventory unavailable or occupied.')
            verify_write_guards()
            preflight_timing('operator_state_begin')
            operator_before = digest(original_state)
            if operator_before is not None:
                shutil.copy2(original_state, state/'order-id.json')
            operator_after = digest(original_state)
            if operator_before != operator_after or digest(state/'order-id.json') != operator_after:
                raise SystemExit('Operator state changed during capture.')
            (root/'operator-state-source.json').write_text(json.dumps({'path': str(original_state), 'sha256': operator_after}))
            preflight_timing('operator_state_complete')
            write_json(evidence/'source-before.json', m1)
            preflight_timing('source_before_persisted')
            write_json(evidence/'preflight.json', {'head': expected, 'utc': datetime.now(timezone.utc).isoformat(),
                'mode': 'READ_ONLY', 'seconds': runtime_seconds, 'top_n': get_config('TOPN_MAX_SYMBOLS_PER_STRATEGY'),
                'watchlist_k': get_config('WATCHLIST_MAX_SYMBOLS_PER_STRATEGY'), 'focus_m': get_config('FOCUS_MAX_SYMBOLS_PER_STRATEGY'),
                'issuer_query': get_config('ROSS_ISSUER_QUERY_ENABLED'), 'require_news': get_config('ROSS_REQUIRE_NEWS'),
                'write_guards_verified': True, 'sdk_attempt_audit_verified': True, 'PAPER_READY': False,
                **({'premarket_window': premarket_window} if globals().get('premarket', False) else {})})
        preflight_timing('guard_checks_and_baselines_complete')
        admitted_binding = binding()
        controller = require_controller()
        if globals().get('premarket', False) and session_check() != premarket_window:
            raise SystemExit('Reviewed PRE window changed before admission.')
        write_json(evidence/'preflight-result.json', {'status':'PASS', 'stage':'complete', 'exit_code':0})
        write_json(root/'admission.json', {'binding': admitted_binding, 'controller': controller,
            'operator_receipt': digest(root/'operator-state-source.json'),
            'issued_monotonic': time.monotonic(), 'issued_utc': time.time(),
            **({'premarket_window': premarket_window} if globals().get('premarket', False) else {})})
    except BaseException as exc:
        code = exc.code if isinstance(exc, SystemExit) and isinstance(exc.code, int) else 1
        failure = {'status':'FAIL', 'stage':preflight_stage,
            'exit_code':code, 'error_type':type(exc).__name__,
            'reason':'PREFLIGHT_REFUSED' if globals().get('benchmark_capture',False) else (str(exc) if isinstance(exc, SystemExit) else type(exc).__name__),
            'observation_started':False}
        try:
            write_json(evidence/'preflight-result.json', failure)
        except OSError:
            print('Preflight initialization/reporting failed; no observation launch.', file=sys.stderr)
        raise
elif phase == 'observe':
    if any(path.exists() for path in (evidence/'preflight.stop', evidence/'terminal/STOP_REQUESTED', root/'preparation/STOP_REQUESTED')):
        raise SystemExit('Interrupted admission cannot launch a runtime.')
    controller = require_controller()
    admission = json.loads((root/'admission.json').read_text())
    outer = json.loads((evidence/'preflight-process.process.json').read_text(encoding='utf-8-sig'))
    result = json.loads((evidence/'preflight-result.json').read_text())
    if not (outer['exited'] and outer['timely_exit_verified'] and outer['exit_code'] == 0 and result['status'] == 'PASS'):
        raise SystemExit('Preflight OS admission not verified.')
    elapsed = time.monotonic() - admission['issued_monotonic']
    if not 0 <= elapsed <= 15 or not 0 <= time.time() - admission['issued_utc'] <= 15:
        raise SystemExit('Admission stale; no delayed or resumed launch.')
    if admission['binding'] != binding() or admission['controller'] != controller:
        raise SystemExit('Admission binding changed.')
    require_prepared()
    supervisor.require_clean_certification_worktree(expected)
    if admission['operator_receipt'] != digest(root/'operator-state-source.json') or not operator_unchanged():
        raise SystemExit('Operator state changed before launch.')
    observed_window = session_check()
    if globals().get('premarket', False) and observed_window != admission.get('premarket_window'):
        raise SystemExit('Reviewed PRE window changed after admission.')
    if globals().get('benchmark_capture', False):
        supervisor.benchmark_conflict_check(root)
    # Exclusive single-use claim; an interrupted attempt cannot resume.
    with (root/'admission-consumed').open('x') as claim:
        claim.write('consumed')
    check_stop()
    preflight_receipt = json.loads((evidence/'preflight.json').read_text())
    if preflight_receipt.get('seconds') != runtime_seconds or preflight_receipt.get('head') != expected:
        raise SystemExit('Observation duration/head differs from successful preflight')
    if globals().get('premarket', False) and preflight_receipt.get('premarket_window') != observed_window:
        raise SystemExit('PRE window differs from successful preflight.')
    install_console_protection()
    write_json(evidence/'observation-attempt.json', {'attempted':True})
    raise SystemExit(supervisor.main(['--seconds',str(runtime_seconds),'--output',str(evidence/'terminal'),'--expected-commit',expected] + (['--benchmark-capture'] if globals().get('benchmark_capture', False) else []),
        full_core_admitted=not globals().get('benchmark_capture', False),
        **({'rth_launch_check': session_check} if globals().get('ordinary_rth', False) else {}),
        **({'premarket_window': observed_window} if globals().get('premarket', False) else {})))
elif phase == 'package':
    # This phase performs filesystem/process checks only. Broker audit belongs
    # exclusively to the existing supervisor after its observed runtime exits.
    evidence.mkdir(exist_ok=True)
    probe_path = evidence/'child-cache-probe.json'
    if globals().get('benchmark_capture', False):
        private_probe = root/'private'/'cache-probe'
        if private_probe.exists():
            # Failed probes never reach the public projection. The original
            # private receipt is the cleanup authority, including unknown exit.
            try:
                probe = json.loads((private_probe/'child-cache-probe.json').read_text())
            except (OSError, ValueError):
                raise SystemExit('Private cache probe cleanup unknown; no archive.')
            if not isinstance(probe, dict) or probe.get('child_exited') is not True:
                raise SystemExit('Private cache probe exit unverified; no archive.')
    elif probe_path.exists() and json.loads(probe_path.read_text()).get('child_exited') is False:
        raise SystemExit('Cache probe still alive; preserve raw evidence, no archive.')
    with (benchmark_private_console(root/'private'/'packaging') if globals().get('benchmark_capture', False) else capture_console(evidence/'packaging')):
        preflight_timing('packaging_begin')
        after = complete_manifest()
        before_path = evidence/'source-before.json'
        preflight_timing('package_source_identity_begin')
        actual_head = subprocess.check_output(['git','rev-parse','HEAD'], cwd=repo, text=True).strip()
        clean = not subprocess.check_output(['git','status','--porcelain'], cwd=repo, text=True).strip()
        unchanged = None if not before_path.exists() else (actual_head == expected and clean and before_path.exists()
                     and json.loads(before_path.read_text()) == after
                     and json.loads((root/'preparation/source-prepared.json').read_text()) == after)
        write_json(evidence/'source-after.json', after)
        preflight_timing('source_after_persisted_inventory_begin')
        inventory = supervisor.runtime_inventory()
        write_json(evidence/'independent-final-runtime-inventory.json', inventory)
        preflight_timing('package_inventory_complete_validation_begin')
        preflight_result_path = evidence/'preflight-result.json'
        preflight_result = json.loads(preflight_result_path.read_text()) if preflight_result_path.exists() else None
        attempted = (evidence/'observation-attempt.json').exists() or (evidence/'terminal').exists()
        terminal_present = (evidence/'terminal'/'terminal_evidence.json').exists()
        mutation_ok = False if terminal_present else None
        blockers = []
        try:
            terminal = json.loads((evidence/'terminal'/'terminal_evidence.json').read_text())
            from src.ibkr.shutdown_evidence import validate_terminal
            require_zero_attempts(terminal.get('mutation_attempts'))
            require_zero_attempts(terminal.get('audit_mutation_attempts'))
            verdict = validate_terminal(terminal, **({'expected_profile':'BENCHMARK_CAPTURE_V1'} if globals().get('benchmark_capture', False) else {}))
            mutation_ok = True
            blockers = verdict['blockers']
        except Exception as exc:
            blockers = ['Missing/unsafe terminal evidence: '+type(exc).__name__]
        outer_path = evidence/'phase-status-before-package.json'
        outer_status = json.loads(outer_path.read_text(encoding='utf-8-sig')) if outer_path.exists() else {}
        if outer_status.get('preflight_timed_out'):
            blockers.insert(0, 'Preflight outer process deadline expired; inner guard PASS is not timely-completion authority.')
        if preflight_result and preflight_result.get('status') == 'FAIL':
            blockers.insert(0, 'Preflight '+preflight_result['stage']+': '+preflight_result['reason'])
        write_json(evidence/'independent-mutation-validation.json', {'passed': mutation_ok,
            'status':'NOT_VERIFIED' if mutation_ok is None else ('PASS' if mutation_ok else 'FAIL'),
            'authority': 'runtime SDK pre-guard counters AND separate supervisor audit counters',
            'not_inferred_from_zero_open_orders': True})
        preflight_timing('package_operator_state_begin')
        saved = root/'operator-state-source.json'
        operator_unchanged = None
        if saved.exists():
            original = json.loads(saved.read_text())
            operator_unchanged = digest(Path(original['path'])) == original['sha256']
        preflight_timing('package_operator_state_complete')
        for name in ('news.json', 'float.json'):
            path = state/name
            if path.is_file():
                write_json(evidence/'cache-exports'/name, json.loads(path.read_text()))
        terminal_ok = bool(mutation_ok and not blockers and unchanged and operator_unchanged and inventory['completed'] and not inventory['runtimes'])
        write_json(evidence/'operator-summary.json', {'head': expected, 'graceful_shutdown': terminal_ok if terminal_present else None, 'terminal_status':'NOT_VERIFIED' if not terminal_present else ('PASS' if terminal_ok else 'FAIL'), 'terminal_checks_passed': terminal_ok,
            'preflight_result':preflight_result, 'preflight_outer_status':outer_status, 'observation_attempted':attempted,
            'source_integrity_status':'NOT_VERIFIED' if unchanged is None else ('PASS' if unchanged else 'FAIL'),
            'order_state_status':'NOT_VERIFIED' if operator_unchanged is None else ('PASS' if operator_unchanged else 'FAIL'),
            'tracked_source_unchanged': unchanged, 'operator_order_state_unchanged': operator_unchanged,
            **({'pre_log_counts': pre_log_counts(evidence/'terminal'/'stdout.log')}
               if globals().get('premarket', False) and attempted else {}),
            'blockers': blockers, 'scanner_pass': ('NOT_RUN_CAPTURE_PROFILE' if globals().get('benchmark_capture',False) else ('REQUIRES_LOG_REVIEW' if attempted else 'NOT_OBSERVED')), 'natural_issuer_acquisition': ('NOT_RUN_CAPTURE_PROFILE' if globals().get('benchmark_capture',False) else ('REQUIRES_LOG_REVIEW' if attempted else 'NOT_OBSERVED')),
            'catalyst': ('NOT_RUN_CAPTURE_PROFILE' if globals().get('benchmark_capture',False) else ('REQUIRES_LOG_REVIEW' if attempted else 'NOT_OBSERVED')), 'downstream_progression': ('NOT_RUN_CAPTURE_PROFILE' if globals().get('benchmark_capture',False) else ('REQUIRES_LOG_REVIEW' if attempted else 'NOT_OBSERVED')), 'PAPER_READY': False})
    preflight_timing('privacy_scan_begin')
    if globals().get('benchmark_capture', False) and sum(p.stat().st_size for p in (root/'private').rglob('*') if p.is_file()) > 64*1024*1024:
        raise SystemExit('Private capture size limit exceeded; retention incomplete, no archive.')
    privacy = scan_artifacts(evidence)
    write_json(evidence/'shareable-evidence-scan.json', privacy)
    if not privacy['passed']:
        raise SystemExit('Privacy scan failed; evidence retained locally, no shareable ZIP.')
    write_json(evidence/'package-result.json', {'status':'PASS' if terminal_ok else 'DIAGNOSTIC_ONLY',
        'expected_exit_code':0 if terminal_ok else 2, 'privacy_scan_passed':True})
    preflight_timing('privacy_scan_complete_archive_begin')
    archive = root/'ross-natural-readonly-upload.zip'
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as out:
        for path in sorted(evidence.rglob('*')):
            if path.is_file(): out.write(path, path.relative_to(evidence))
    # The runner alone announces the archive after successful sealing.
    raise SystemExit(0 if terminal_ok else 2)
elif phase == 'seal':
    # Filesystem-only final archive rebuild, after package process/readers exit.
    # The receipt contains retained actual preflight/observation/package exits.
    status = json.loads((evidence/'phase-status.json').read_text(encoding='utf-8-sig'))
    if status.get('package_exit') not in (0, 2):
        raise SystemExit('Cannot seal an unsuccessful packaging process.')
    if globals().get('benchmark_capture', False) and sum(p.stat().st_size for p in (root/'private').rglob('*') if p.is_file()) > 64*1024*1024:
        raise SystemExit('Private capture size limit exceeded; retention incomplete, no archive.')
    privacy = scan_artifacts(evidence)
    write_json(evidence/'shareable-evidence-scan.json', privacy)
    if not privacy['passed']:
        raise SystemExit('Final receipt privacy scan failed; no shareable ZIP announcement.')
    archive = root/'ross-natural-readonly-upload.zip'
    temporary = root/'ross-natural-readonly-upload.sealing.zip'
    with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as out:
        for path in sorted(evidence.rglob('*')):
            if path.is_file(): out.write(path, path.relative_to(evidence))
    os.replace(temporary, archive)
    raise SystemExit(0)
else:
    raise SystemExit('Unknown operator phase')
