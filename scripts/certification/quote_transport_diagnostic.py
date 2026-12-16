"""Prepared operator-only quote diagnostic. Importing does not acquire data."""
import ast
import contextlib
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def manifest(repo):
    names = subprocess.check_output(['git', 'ls-files', '-z'], cwd=repo, timeout=10).decode().split('\0')
    return {name: digest(repo/name) for name in names if name}


def require_diagnostic_session(profile, session):
    allowed = ('PRE', 'RTH') if profile == 'live-volume' else ('RTH',)
    if session not in allowed:
        required = 'PRE or RTH' if profile == 'live-volume' else 'RTH'
        raise RuntimeError(f'Normal configured {required} required; no override')


def qualify_scanner_volume_contract(client, contract):
    """Enrich the chosen scanner identity, never substitute another result."""
    from src.core.acquisition import checkpoint
    from src.domain.volume_evidence import US_PRIMARY_EXCHANGES

    fields = ('conId', 'symbol', 'secType', 'currency', 'primaryExchange', 'localSymbol', 'tradingClass')
    expected = {name: getattr(contract, name, None) for name in fields}
    checkpoint()
    resolved = getattr(client.resolve_contract(expected['symbol']), 'contract', None)
    checkpoint()
    if (resolved is None or type(getattr(resolved, 'conId', None)) is not int
            or any(getattr(resolved, name, None) != expected[name]
                   for name in ('conId', 'symbol', 'secType', 'currency'))
            or any(expected[name] and getattr(resolved, name, None) != expected[name]
                   for name in ('primaryExchange', 'localSymbol', 'tradingClass'))):
        raise RuntimeError('PAPER_RELEASE_VOLUME_CALIBRATION_CONTRACT_MISMATCH')
    if getattr(resolved, 'primaryExchange', None) not in US_PRIMARY_EXCHANGES:
        raise RuntimeError('PAPER_RELEASE_VOLUME_CALIBRATION_CONTRACT_UNSUPPORTED')
    qualified = copy.copy(resolved)
    qualified.exchange = 'SMART'
    return qualified


def broker_error_facts(errors):
    """Retain bounded numeric diagnostics, never broker error text or payloads."""
    events = errors if isinstance(errors, (list, tuple)) else ()
    codes = sorted({event["code"] for event in events
                    if isinstance(event, dict) and type(event.get("code")) is int
                    and -(2**31) <= event["code"] < 2**31})
    return {"broker_error_count": len(events), "broker_error_codes": codes[:32],
            "broker_error_codes_truncated": len(codes) > 32,
            "broker_error_codes_unavailable": bool(events and not codes)}


def _resolve_volume_contract(client, symbol):
    contract = client.resolve_contract(symbol).contract
    if (contract.symbol != symbol or contract.secType != "STK" or contract.currency != "USD"
            or type(contract.conId) is not int or contract.conId <= 0):
        raise RuntimeError("PAPER_RELEASE_VOLUME_CALIBRATION_CONTRACT_UNSUPPORTED")
    return contract


def _quote_fields(ticker):
    from src.ibkr.market_data_client import _clean

    fields = {key: _clean(getattr(ticker, key, None)) for key in ('bid', 'ask', 'last', 'close', 'volume')}
    return {key: value if value is not None and (value >= 0 if key == 'volume' else value > 0) else None
            for key, value in fields.items()}


def _finish_volume_probe(client, contract, result, volume_sample, put, put_private):
    if result.get("native_volume_sample_status") != "LIVE_TICK8_CAPTURED_UNITS_UNVERIFIED":
        return
    history = client.reqHistoricalData(contract, durationStr="20 D", barSizeSetting="1 day",
                                       whatToShow="TRADES", useRTH=1, formatDate=1)
    if history.volume_basis is None:
        result["native_volume_sample_status"] = "PAPER_RELEASE_VOLUME_HISTORICAL_PROBE_UNVERIFIED"
    else:
        put_private("volume-probe.json", {
            "watchlist": volume_sample,
            "history": {**history.volume_basis,
                        "bars": [[row["date"], row["volume"]] for row in history.raw_source_bars]},
        })
    put('acquisition.json', result)


def _stream_callback_refusal(ticker, trace):
    if ticker.brokerErrors or trace['callbacks'].get('error:accepted'):
        return 'broker_error'
    if (getattr(ticker, 'volumeNonLiveTypeObserved', False)
            or any(trace['tick_counts'].get(f'{tick}:accepted') for tick in (*range(66, 77), 88))):
        return 'stream_nonlive'
    return None


def _acquire_live_volume_stream(client, put, put_private, symbol):
    """One owned stream, stopped before requesting the comparison history."""
    from src.config.system_config import get_current_market_session
    from src.core.acquisition import acquisition_deadline, checkpoint, wait_event
    from src.domain.volume_evidence import US_PRIMARY_EXCHANGES, native_stock_volume_rejection
    from src.ibkr.market_data_client import _copy_snapshot_ticker, _returned_market_data_type

    result = {'scan_outcome': 'UNAVAILABLE', 'selected': [], 'quotes': [], 'PAPER_READY': False,
              'volume_acquisition': 'LIVE_STREAM'}
    with acquisition_deadline(time.monotonic() + 65):
        contract = _resolve_volume_contract(client, symbol)
        if contract.primaryExchange not in US_PRIMARY_EXCHANGES:
            raise RuntimeError("PAPER_RELEASE_VOLUME_CALIBRATION_CONTRACT_UNSUPPORTED")
        result['selected'].append({'symbol': symbol, 'con_id': contract.conId})
        require_diagnostic_session('live-volume', get_current_market_session())
        deadline = time.monotonic() + 40
        requested_at = datetime.now(timezone.utc)
        ticker = client.reqMktData(contract, genericTickList='', snapshot=False, regulatorySnapshot=False)
        req = ticker.reqId
        sample = None
        reason = 'interrupted'
        try:
            while True:
                checkpoint()
                with client._lock, client._quote_trace._lock:
                    client._raise_if_request_id_conflicted(req)
                    if (not client.is_connected() or req not in client._active_market_req_ids
                            or client._ticker_by_req_id.get(req) is not ticker
                            or client._request_type_by_req_id.get(req) != 'MARKET_DATA'):
                        raise RuntimeError('Live volume stream ownership lost')
                    client._market_update_event.clear()
                    observed = _copy_snapshot_ticker(ticker)
                    refusal = _stream_callback_refusal(observed, client._quote_trace.requests[req])
                    now = datetime.now(timezone.utc)
                if observed.snapshotEnd:
                    raise RuntimeError('Unexpected snapshot end on live volume stream')

                fields = _quote_fields(observed)
                precision = observed.timestampInput
                stamp = observed.lastTime
                has_trade_time = (isinstance(stamp, datetime) and stamp.utcoffset() is not None
                                  and precision.get('tick_type') == 45
                                  and precision.get('decoded_utc') == stamp.isoformat())
                sample = client.snapshot_volume_evidence(observed)
                rejection = native_stock_volume_rejection(
                    sample, client_id=client.client_id, connection_epoch=client._position_connection_epoch,
                    con_id=contract.conId, symbol=symbol, now=now)
                if refusal:
                    rejection = 'ROSS_VOLUME_DATA_NOT_LIVE'
                elif rejection is None:
                    received = datetime.fromisoformat(sample['received_at_utc'])
                    if sample['request_id'] != req or sample['server_version'] != client.serverVersion():
                        rejection = 'ROSS_VOLUME_SCOPE_MISMATCH'
                    elif not has_trade_time or stamp < requested_at or received < stamp:
                        rejection = 'ROSS_VOLUME_STALE_OR_UNTIMED'
                remaining = deadline - time.monotonic()
                if remaining > 0 and rejection is None and all(value is not None for value in fields.values()):
                    require_diagnostic_session('live-volume', get_current_market_session())
                    reason = 'stream_fresh_sample'
                    break
                if refusal or remaining <= 0:
                    reason = refusal or 'timeout'
                    break
                wait_event(client._market_update_event, min(0.1, remaining))

            available = reason == 'stream_fresh_sample'
            result['quotes'].append({
                'symbol': symbol, 'con_id': contract.conId, 'request_id': req,
                'requested_type': 'LIVE', 'returned_type': _returned_market_data_type(observed),
                'snapshot_complete': False, 'market_timestamp_utc': stamp.isoformat() if has_trade_time else None,
                'age_seconds': (now - stamp).total_seconds() if has_trade_time else None,
                'field_presence': {key: value is not None for key, value in fields.items()},
                'diagnostic_fields_available': available, 'canonical_qualification': 'NOT_PERFORMED',
                'completion_reason': reason, **broker_error_facts(observed.brokerErrors),
            })
            result['native_volume_sample_status'] = ('LIVE_TICK8_CAPTURED_UNITS_UNVERIFIED' if available else
                rejection or 'PAPER_RELEASE_VOLUME_NATIVE_PROBE_INCOMPLETE')
            put_private('native-volume.json', sample)
        finally:
            try:
                client.record_quote_completion(req, reason)
            finally:
                client.cancelMktData(req)
            put('acquisition.json', result)
        with client._lock, client._quote_trace._lock:
            trace = client._quote_trace.requests[req]
            cleanup = trace.get('cleanup') or {}
            if (cleanup.get('cancel_outcome') != 'SDK_CANCEL_RETURNED_NOT_BROKER_ACK'
                    or any(cleanup.get(key) is not False for key in
                           ('active_after', 'ticker_present_after', 'event_present_after'))):
                raise RuntimeError('Live volume stream retirement unverified')
            if available and trace['callbacks'].get('error:accepted'):
                raise RuntimeError('Owned broker error before stream retirement')
            if available and _stream_callback_refusal(ticker, trace):
                raise RuntimeError('Nonlive callbacks before stream retirement')
        _finish_volume_probe(client, contract, result, sample, put, put_private)
    return result


def acquire(client, put, *, put_private=None, requested_type="DELAYED", volume_symbol=None,
            live_volume_stream=False):
    if live_volume_stream:
        if not volume_symbol or requested_type != 'LIVE' or put_private is None:
            raise RuntimeError('Live volume stream requires one explicit calibration contract')
        return _acquire_live_volume_stream(client, put, put_private, volume_symbol)
    from ibapi.scanner import ScannerSubscription
    from src.core.acquisition import acquisition_deadline, checkpoint, wait_event
    from src.domain.quote_freshness import snapshot_acquisition_rejection
    from src.ibkr.market_data_client import _returned_market_data_type, _resolve_snapshot_timestamp
    from src.config.config_resolver import get_config
    subscription = ScannerSubscription()
    subscription.instrument, subscription.locationCode, subscription.scanCode = 'STK', 'STK.US.MAJOR', 'TOP_PERC_GAIN'
    subscription.numberOfRows, subscription.abovePrice, subscription.belowPrice = 50, 1, 20
    result = {'scan_outcome': 'UNAVAILABLE', 'selected': [], 'quotes': [], 'PAPER_READY': False}
    retry_stale_snapshot = bool(volume_symbol and put_private is not None and requested_type == "LIVE")
    # Reserve one additional snapshot wait only for the explicit calibration contract.
    with acquisition_deadline(time.monotonic() + (37 if retry_stale_snapshot else 25)):
        if volume_symbol:
            contract = _resolve_volume_contract(client, volume_symbol)
            selected = [contract]
            result["selected"].append({"symbol": volume_symbol, "con_id": contract.conId})
        else:
            try:
                rows = client.reqScannerData(subscription)  # Exactly ONE; never robust_scan.
            finally:
                scan_receipt = dict(client.last_scanner_request)
                error = scan_receipt.pop('error', None)
                scan_receipt['error_present'] = error is not None
                scan_receipt['error_code'] = (error[0] if isinstance(error, tuple) and
                                              error and type(error[0]) is int else None)
                put('scanner.json', scan_receipt)
            receipt = client.last_scanner_request
            if not (receipt.get('completion_status') == 'COMPLETE' and receipt.get('end_received')
                    and receipt.get('wait_signalled') and receipt.get('error') is None
                    and receipt.get('connected') and client.is_connected()
                    and receipt.get('row_count') == len(rows)):
                raise RuntimeError('Scanner completion/ownership proof unavailable')
            result['scan_outcome'] = 'CONFIRMED_EMPTY' if not rows else 'COMPLETE_NONEMPTY'
            put('acquisition.json', result)
            if not rows:
                return result  # No quote, retry, substitute or fallback.
            selected, seen = [], set()
            for row in sorted(rows, key=lambda r: r.rank):
                c = row.contractDetails.contract
                if (c.secType != 'STK' or c.currency != 'USD' or type(c.conId) is not int
                        or c.conId <= 0 or not c.symbol or len(c.symbol) > 64 or c.conId in seen):
                    continue
                seen.add(c.conId)
                c = copy.copy(c)
                c.exchange = 'SMART'  # Normal routing instruction, not issuer identity.
                if put_private is not None:
                    # The pinned SDK scanner schema omits primaryExchange.
                    # Resolve only this selected identity, before any live quote.
                    c = qualify_scanner_volume_contract(client, c)
                selected.append(c)
                result['selected'].append({'rank': row.rank, 'symbol': c.symbol, 'con_id': c.conId,
                                           'primary_exchange': c.primaryExchange, 'route': c.exchange})
                if len(selected) == 1:
                    break
            put('acquisition.json', result)
        for c in selected:
            retry_scope = None
            for attempt in range(2 if retry_stale_snapshot else 1):
                checkpoint()
                if attempt:
                    from src.config.system_config import get_current_market_session
                    require_diagnostic_session('live-volume', get_current_market_session())
                options = {"freeze_on_snapshot_end": True} if attempt else {}
                ticker = client.reqMktData(c, genericTickList='', snapshot=True, regulatorySnapshot=False, **options)
                req = ticker.reqId
                reason = 'interrupted'
                retry = False
                try:
                    signalled = wait_event(client._market_events[req], 12 if put_private is not None else 5)
                    with client._lock:
                        client._raise_if_request_id_conflicted(req)
                        t = copy.deepcopy(vars(ticker))
                        # Compare the retained observation with a clock sampled after
                        # its copy, never with a pre-lock clock from an older state.
                        now = datetime.now(timezone.utc)
                    from types import SimpleNamespace
                    t = SimpleNamespace(**t)
                    reason = 'snapshot_end' if t.snapshotEnd else 'broker_error' if t.brokerErrors else 'timeout'
                    fields = _quote_fields(t)
                    stamp = _resolve_snapshot_timestamp(t)
                    market_timestamp = stamp.isoformat() if stamp else None
                    age = (now - stamp).total_seconds() if stamp else None
                    max_age = int(get_config('IBKR_SNAPSHOT_MAX_AGE_SECONDS'))
                    returned = _returned_market_data_type(t)
                    completed = bool(signalled and t.snapshotEnd and not t.brokerErrors
                        and client.is_connected() and returned != 'UNKNOWN'
                        and all(v is not None for v in fields.values()))
                    available = completed and age is not None and 0 <= age <= max_age
                    if attempt and returned != 'LIVE':
                        available = False
                    quote = {'symbol': c.symbol, 'con_id': c.conId, 'request_id': req,
                        'requested_type': requested_type, 'returned_type': returned,
                        'snapshot_complete': t.snapshotEnd, 'market_timestamp_utc': market_timestamp,
                        'age_seconds': age, 'field_presence': {k: v is not None for k, v in fields.items()},
                        'diagnostic_fields_available': available, 'canonical_qualification': 'NOT_PERFORMED',
                        'completion_reason': reason, **broker_error_facts(t.brokerErrors)}
                    if put_private is not None:
                        from src.domain.volume_evidence import native_stock_volume_rejection
                        volume_sample = client.snapshot_volume_evidence(t)
                        rejection = native_stock_volume_rejection(
                            volume_sample, now=now if retry_stale_snapshot else None)
                        if rejection is None and snapshot_acquisition_rejection(
                                volume_sample.get("received_at_utc"),
                                volume_sample.get("market_timestamp_utc"), now=now):
                            rejection = "ROSS_VOLUME_STALE_OR_UNTIMED"
                        scope = None
                        if volume_sample and volume_sample.get("request_id") == req and (
                                volume_sample.get("con_id"), volume_sample.get("symbol"),
                                volume_sample.get("market_timestamp_utc")) == (c.conId, c.symbol, market_timestamp):
                            scope = tuple(volume_sample.get(key) for key in
                                          ("client_id", "connection_epoch", "server_version", "primary_exchange"))
                        if attempt and scope != retry_scope:
                            rejection = "ROSS_VOLUME_SCOPE_MISMATCH"
                        retry = bool(retry_stale_snapshot and not attempt and completed and returned == 'LIVE'
                            and age is not None and age > max_age and scope is not None
                            and rejection == "ROSS_VOLUME_STALE_OR_UNTIMED")
                        if retry:
                            retry_scope = scope
                            result['quote_retry'] = {'reason': 'STALE_LAST_TRADE', 'first_age_seconds': age,
                                'first_native_volume_status': rejection}
                        else:
                            put_private("native-volume.json", volume_sample)
                            result["native_volume_sample_status"] = (
                                rejection or ("LIVE_TICK8_CAPTURED_UNITS_UNVERIFIED" if available
                                    else "PAPER_RELEASE_VOLUME_NATIVE_PROBE_INCOMPLETE"))
                    if not retry:
                        result['quotes'].append(quote)
                finally:
                    try:
                        client.record_quote_completion(req, reason)
                    finally:
                        client.cancelMktData(req)
                    put('acquisition.json', result)
                if not retry:
                    break
            if put_private is not None:
                _finish_volume_probe(client, c, result, volume_sample, put, put_private)
    return result


def final_orders(put, observer_factory=None):
    """One actual audit; exports a whitelist, never its free-form error payloads."""
    from scripts.certification.pr1090_terminal_observation_supervisor import final_broker_audit
    from src.ibkr.transport_diagnostic import TransportDiagnostic
    holder = []
    def observe(client):
        diagnostic = (observer_factory or (lambda c: TransportDiagnostic(c, profile='final-orders')))(client)
        holder.append(diagnostic)
        return diagnostic
    result = None
    try:
        result = final_broker_audit(observer_factory=observe)
        allowed = ('query_completed', 'disconnected', 'query_type', 'timeout_seconds',
                   'end_received', 'elapsed_seconds', 'connected_before_query',
                   'connected_after_wait', 'network_thread_alive_before_query',
                   'network_thread_alive_after_wait', 'open_orders_count', 'mutation_attempts')
        proof = {k: v for k, v in result.items() if k in allowed}
        proof['error_present'] = 'error' in result
        proof['observer_cleanup_failed'] = 'observer_cleanup_error_type' in result
        put('final-order-audit.json', proof)
    finally:
        try:
            transport = holder[0].snapshot() if holder else {'coverage_verified': False, 'absence_claims_valid': False}
        except BaseException:
            transport = {'coverage_verified': False, 'absence_claims_valid': False, 'snapshot_failed': True}
        if result and 'observer_cleanup_error_type' in result:
            transport = dict(transport, coverage_verified=False, absence_claims_valid=False, cleanup_failed=True)
        put('transport-diagnostic.json', transport)
    return bool(result and result['query_completed'] and result['disconnected']), transport


def main():
    args = sys.argv[1:]
    if args and args[0] == "prepare-volume-batch":
        if not 4 <= len(args) <= 102 or len(args) % 2:
            print("Expected output directory and 1-50 probe/comparison pairs")
            return 2
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from src.ibkr.volume_calibration import prepare_volume_calibration_batch, batch_digest
        try:
            receipts = prepare_volume_calibration_batch(list(zip(args[2::2], args[3::2])), args[1])
        except RuntimeError as exc:
            print(str(exc))
            return 2
        except OSError:
            print("VOLUME_BATCH_OUTPUT_UNAVAILABLE")
            return 2
        print("READ_ONLY_VOLUME_BATCH_PREPARED", len(receipts), batch_digest(receipts))
        return 0
    if len(args) == 4 and args[0] == "prepare-volume":
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from src.ibkr.volume_calibration import prepare_paper_volume_calibration
        try:
            prepare_paper_volume_calibration(*map(Path, args[1:]))
        except RuntimeError as exc:
            print(str(exc))
            return 2
        except OSError:
            print("PAPER_RELEASE_VOLUME_CALIBRATION_OUTPUT_UNAVAILABLE")
            return 2
        print("PAPER_RELEASE_VOLUME_CALIBRATION_PREPARED")
        return 0
    if len(args) not in (3, 5, 6, 7):
        raise RuntimeError('Expected phase/root/commit and optional explicit profile/tree/volume symbol')
    phase, root_text, expected = args[:3]
    profile, expected_tree = args[3:5] if len(args) >= 5 else ('quotes', None)
    volume_symbol = args[5] if len(args) >= 6 else None
    live_volume_stream = len(args) == 7
    if live_volume_stream and (args[6] != 'live-stream' or phase != 'probe'
                               or profile != 'live-volume' or not volume_symbol):
        raise RuntimeError('Live volume stream requires one explicit calibration contract')
    if (volume_symbol is not None and not re.fullmatch(r"[A-Z][A-Z0-9. -]{0,14}", volume_symbol)) or (
            profile != "live-volume" and volume_symbol):
        raise RuntimeError("PAPER_RELEASE_VOLUME_CALIBRATION_CONTRACT_REQUIRED")
    if profile not in ('quotes', 'final-orders', 'live-volume'):
        raise RuntimeError('Unknown diagnostic profile')
    if profile != 'quotes' and (not expected_tree or len(expected_tree) != 40 or
                                     any(c not in '0123456789abcdef' for c in expected_tree)):
        raise RuntimeError('Diagnostic requires explicit reviewed tree')
    scope = {"quotes": "QUOTE_DIAGNOSTIC_ONLY", "final-orders": "FINAL_ORDERS_DIAGNOSTIC_ONLY",
             "live-volume": "LIVE_VOLUME_DIAGNOSTIC_ONLY"}[profile]
    root = Path(root_text); repo = root/'s'; evidence = root/'e'
    sys.path.insert(0, str(repo)); os.chdir(repo)
    from src.ibkr.evidence_safety import install_console_protection, scan_artifacts, write_json
    def put(name, value):
        write_json(evidence/name, value)
    if phase in ('package', 'seal'):
        if profile == "live-volume":
            raise RuntimeError("Live volume diagnostics are laptop-private")
        # Filesystem only. All quote writers must have exited before this phase.
        proof = json.loads((evidence/'privacy-probe.json').read_text(encoding='utf-8'))
        if not proof.get('passed'):
            raise RuntimeError('Probe privacy verification absent/failed; retain local evidence')
        if profile != 'quotes':
            result = json.loads((evidence/'result.json').read_text(encoding='utf-8'))
            if result.get('scope') != scope or result.get('accepted') != expected:
                raise RuntimeError('Package scope/pin differs')
        shutil.copy2(__file__, evidence/'operator.py')
        scan = scan_artifacts(evidence)
        put('privacy-'+phase+'.json', scan)
        if not scan['passed']:
            raise RuntimeError('Privacy scan failed; no shareable archive')
        if phase == 'package':
            return 0
        archive = root/{"final-orders": "final-orders-diagnostic-upload.zip",
                        "quotes": "quote-diagnostic-upload.zip"}[profile]
        with zipfile.ZipFile(archive, 'x', zipfile.ZIP_DEFLATED) as z:
            for path in sorted(evidence.rglob('*')):
                if (evidence/'PACKAGE_STOP_REQUESTED').exists():
                    raise RuntimeError('Package stop requested')
                if path.is_file():
                    z.write(path, path.relative_to(evidence))
        return 0
    if phase != 'probe':
        raise RuntimeError('Unknown phase')
    install_console_protection()
    started = time.monotonic(); timings = []
    def stage(name):
        timings.append({'stage': name, 'utc': datetime.now(timezone.utc).isoformat(),
                        'elapsed_seconds': time.monotonic()-started})
        put('startup-stages.json', timings)
    report = {'status': 'FAIL', 'PAPER_READY': False, 'PAPER_READINESS_GATE': 'FAIL', 'scope': scope,
              'accepted': expected, 'operator_sha256': digest(Path(__file__)), 'scanner_attempted': False, 'broker_audit_completed': False,
              'source_state': 'NOT_VERIFIED', 'operator_state': 'NOT_VERIFIED'}
    diagnostic = None
    client = None; before = None; original = None; original_hash = None; rc = 1
    class SilentConsole:
        def write(self, text):
            if diagnostic is not None:
                diagnostic.count('console_writes_suppressed')
            return len(text)
        def flush(self):
            pass
    if profile == 'final-orders':
        # This is a dedicated child. Even a failed/late reader must not write
        # private order details after cleanup or during the final privacy scan.
        # The nested context below restores to these silent process-lifetime sinks.
        sys.stdout = SilentConsole()
        sys.stderr = SilentConsole()
    # Native/SDK exception paths may print arbitrary payloads. The isolated
    # diagnostic retains structured evidence only, never those console strings.
    with contextlib.redirect_stdout(SilentConsole()), contextlib.redirect_stderr(SilentConsole()):
        try:
            stage('entry_imports')
            if os.name != 'nt' or sys.version_info[:3] != (3, 13, 3):
                raise RuntimeError('Requires Windows Python3.13.3')
            if hasattr(sys.modules.get('sitecustomize'), 'offline'):
                raise RuntimeError('Offline hook present; do not acquire')
            # Read literal environment declarations without importing config consumers.
            registry = ast.parse((repo/'src/config/config_registry.py').read_text(encoding='utf-8'))
            defaults = ast.parse((repo/'scripts/certification/pr1040_real_readonly_runtime_observation_adapter.py').read_text(encoding='utf-8'))
            safe = next(ast.literal_eval(n.value) for n in defaults.body if isinstance(n, ast.AnnAssign)
                        and isinstance(n.target, ast.Name) and n.target.id == 'READ_ONLY_ENV_DEFAULTS')
            original = Path(os.environ.get('IBKR_ORDER_ID_STATE_PATH') or Path.home()/'.ibkr_order_id_state.json')
            original_hash = digest(original)
            env = dict(os.environ)
            for node in ast.walk(registry):
                if isinstance(node, ast.Dict):
                    for key, value in zip(node.keys, node.values):
                        if isinstance(key, ast.Constant) and key.value == 'env':
                            for name in ast.literal_eval(value):
                                env.pop(name, None)
            for key in tuple(env):
                if key.startswith(('PR1090_', 'ROSS_')) or key in ('PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP'):
                    env.pop(key, None)
            env.update(safe)
            state = root/'state'; state.mkdir()
            if original.exists():
                shutil.copy2(original, state/'order-id.json')
            env.update(IBKR_HOST='127.0.0.1', IBKR_PORT='7497', IBKR_CLIENT_ID='71',
                IBKR_FALLBACK_ENABLED='false', NEWS_ENABLED='false', NEWS_MAINTENANCE_ENABLED='false',
                ROSS_ISSUER_QUERY_ENABLED='false', IBKR_ORDER_TRANSLATION_ENABLED='false', LIVE_EXECUTION_PROBE_MODE='false',
                IBKR_ORDER_ID_STATE_PATH=str(state/'order-id.json'), IBKR_GUARD_PERSIST_PATH=str(state/'guard.json'),
                PR1090_STOP_FILE=str(evidence/'STOP_REQUESTED'))
            os.environ.clear(); os.environ.update(env)
            from scripts.certification.pr1040_real_readonly_runtime_observation_adapter import assert_safe_runtime_env
            assert_safe_runtime_env(env)
            from scripts.certification import pr1090_terminal_observation_supervisor as safety
            from src.core.acquisition import acquisition_scope, wait_event
            from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
            from src.ibkr.mutation_audit import require_zero_attempts, snapshot
            from src.ibkr.read_only_guard import assert_read_only_allows
            from src.config.system_config import get_current_market_session
            from ibapi.client import EClient
            stage('imports_complete_source_begin')
            safety.require_clean_certification_worktree(expected)
            if profile != 'quotes':
                actual_tree = subprocess.check_output(['git', 'rev-parse', 'HEAD^{tree}'], cwd=repo, timeout=10).decode().strip()
                if actual_tree != expected_tree:
                    raise RuntimeError('Reviewed tree differs')
            before = manifest(repo); put('source-before.json', before)
            stage('source_hashed_inventory')
            inventory = safety.runtime_inventory(); put('initial-runtime-inventory.json', inventory)
            if not inventory['completed'] or inventory['runtimes']:
                raise RuntimeError('Initial runtime inventory unavailable/nonempty')
            require_diagnostic_session(profile, get_current_market_session())
            for action in ('PLACE_ORDER', 'MODIFY_ORDER', 'CANCEL_ORDER'):
                try:
                    assert_read_only_allows(action)
                except RuntimeError:
                    pass
                else:
                    raise RuntimeError('READ_ONLY guard absent')
            if not all(getattr(getattr(EClient, n), '_mutation_audited', False)
                       for n in ('placeOrder', 'cancelOrder', 'reqGlobalCancel')):
                raise RuntimeError('SDK audit instrumentation absent')
            if not getattr(IbkrClient.submit_order, '_mutation_audited', False):
                raise RuntimeError('Native submission audit instrumentation absent')
            require_zero_attempts(snapshot())
            stage('guards_complete_connect')
            if profile == 'final-orders':
                def order_observer(owned_client):
                    nonlocal diagnostic
                    from src.ibkr.transport_diagnostic import TransportDiagnostic
                    diagnostic = TransportDiagnostic(owned_client, profile='final-orders')
                    return diagnostic
                with acquisition_scope():
                    complete, transport = final_orders(put, observer_factory=order_observer)
                report['broker_audit_completed'] = complete
                report['transport_evidence_incomplete'] = not transport['coverage_verified']
                rc = 0 if complete and transport['coverage_verified'] else 2
                report['status'] = 'DIAGNOSTIC_COMPLETE' if rc == 0 else 'DIAGNOSTIC_ONLY'
            else:
                requested_type = "LIVE" if profile == "live-volume" else "DELAYED"
                client = IbkrClient('127.0.0.1', 7497, 71, 5, requested_type, True)
                from src.ibkr.transport_diagnostic import TransportDiagnostic
                diagnostic = TransportDiagnostic(client,
                    quote_request_limit=2 if profile == 'live-volume' and volume_symbol else 1)
                diagnostic.__enter__()
                with acquisition_scope():
                    client.connect()  # One connection, no manager/reconnect wrapper.
                    diagnostic.record('negotiated', server_version=client.serverVersion())
                    stage('connected_acquisition_begin')
                    report['scanner_attempted'] = not volume_symbol
                    if profile == "live-volume":
                        result = acquire(client, put, requested_type=requested_type, volume_symbol=volume_symbol,
                                         live_volume_stream=live_volume_stream,
                                         put_private=lambda name, value: write_json(root/name, value))
                    else:
                        result = acquire(client, put)
                    if profile == "live-volume":
                        report["native_volume_sample_status"] = result.get(
                            "native_volume_sample_status", "ROSS_VOLUME_EVIDENCE_MISSING",
                        )
                stage('acquisition_finished')
                complete = bool(result['selected'] and len(result['quotes']) == len(result['selected'])
                                and all(q['diagnostic_fields_available']
                                    for q in result['quotes'])
                                and (profile != "live-volume" or report["native_volume_sample_status"] ==
                                     "LIVE_TICK8_CAPTURED_UNITS_UNVERIFIED"))
                report['status'] = 'DIAGNOSTIC_COMPLETE' if complete else 'DIAGNOSTIC_ONLY'
                rc = 0 if complete else 2
        except BaseException as exc:
            report.update(status='FAIL', error_type=type(exc).__name__)
            rc = 1
        finally:
            # Finalizers are outside the acquisition deadline/stop scope.
            stage('cleanup_begin')
            if client is not None:
                try:
                    for req in tuple(client._active_market_req_ids):
                        client.cancelMktData(req)
                    if not client.is_connected():
                        raise RuntimeError('Final audit requires existing connection; no reconnect')
                    client._open_orders_event.clear(); client._open_orders_snapshot = {}
                    client.reqAllOpenOrders()
                    if not wait_event(client._open_orders_event, 5) or not client.is_connected():
                        raise RuntimeError('Final audit openOrderEnd missing/connection lost')
                    report['broker_audit_completed'] = True
                    report['open_orders_count'] = len(client._open_orders_snapshot)
                except BaseException as exc:
                    report['cleanup_error_type'] = type(exc).__name__; rc = 1
                finally:
                    try:
                        client.disconnect()
                        thread = client._thread
                        report['disconnected'] = not client.is_connected() and not (thread and thread.is_alive())
                        with client._quote_trace._lock:
                            put('quote-trace.json', {'requests': dict(client._quote_trace.requests),
                                'suppressed_logs': client._quote_trace.suppressed_logs,
                                'evicted_requests': client._quote_trace.evicted_requests,
                                'unknown_callbacks': dict(client._quote_trace.unknown_callbacks)})
                        maps = {name: len(getattr(client, name)) for name in
                            ('_active_market_req_ids', '_market_events', '_market_data', '_ticker_by_req_id', '_req_id_by_contract_key')}
                        put('quote-cleanup.json', maps)
                        if not report['disconnected'] or any(maps.values()):
                            rc = 1
                    except BaseException as exc:
                        report['disconnect_error_type'] = type(exc).__name__; rc = 1
            if diagnostic is not None:
                if profile == 'final-orders':
                    try:
                        diagnostic.close()
                        transport = diagnostic.snapshot()
                        if report.get('transport_evidence_incomplete'):
                            transport = dict(transport, coverage_verified=False, absence_claims_valid=False)
                    except BaseException:
                        transport = {'coverage_verified': False, 'absence_claims_valid': False, 'cleanup_failed': True}
                    if transport.get('cleanup_failed') or transport.get('snapshot_failed'):
                        rc = 1
                else:
                    diagnostic.close()
                    transport = diagnostic.snapshot()
                    if live_volume_stream:
                        transport['coverage_verified'] = (transport['coverage_verified']
                            and len(transport['target_request_ids']) == transport['counters']['quote_socket_calls'] == 1)
                        transport['absence_claims_valid'] = False
                put('transport-diagnostic.json', transport)
                if not transport['coverage_verified']:
                    report['transport_evidence_incomplete'] = True
                    rc = 1
            try:
                stage('final_source_inventory')
                after = manifest(repo); put('source-after.json', after)
                if before is None or before != after:
                    raise RuntimeError('Source comparison incomplete/changed')
                safety.require_clean_certification_worktree(expected)
                report['source_state'] = 'PASS'
                if original is None or digest(original) != original_hash:
                    raise RuntimeError('Operator state comparison incomplete/changed')
                report['operator_state'] = 'PASS'
                counts = snapshot(); put('mutation-attempts.json', counts); require_zero_attempts(counts)
                final = safety.runtime_inventory(); put('final-runtime-inventory.json', final)
                if not final['completed'] or final['runtimes']:
                    raise RuntimeError('Final runtime inventory incomplete/nonempty')
                report['final_inventory_complete_empty'] = True
            except BaseException as exc:
                report['validation_error_type'] = type(exc).__name__; rc = 1
            report['exit_code'] = rc
            if rc == 1:
                report['status'] = 'FAIL'
            put('result.json', report)
            stage('probe_finished')
    privacy = scan_artifacts(evidence); put('privacy-probe.json', privacy)
    return rc if privacy['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())

