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


def live_stream_paper_scope(client):
    with client._lock:
        accounts = tuple(client._managed_accounts)
        epoch = client._position_connection_epoch
        if (client.readonly_enabled is not True or not client.is_connected()
                or client._stop_event.is_set() or not client._managed_accounts_event.is_set()
                or any(type(value) is not int or value != 71 for value in (client.clientId, client.client_id))
                or type(epoch) is not int or epoch < 0 or len(accounts) != 1
                or not isinstance(accounts[0], str) or re.fullmatch(r"DUK?[0-9]+", accounts[0]) is None):
            raise RuntimeError("LIVE_STREAM_PAPER_SCOPE_UNVERIFIED")
        return accounts[0], epoch, getattr(client, "_managed_accounts_generation", 0)


def _usable_stream_volume(raw):
    from decimal import Decimal, InvalidOperation

    if type(raw) not in (int, float, str):
        return False
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        return False
    # Official SDK UNSET_DECIMAL is finite and survives conversion to an int.
    return value.is_finite() and value >= 0 and value != 2**127 - 1


def acquire_live_volume_stream(client, put):
    """Observe one fixed SPY subscription without minting snapshot or volume authority."""
    from src.core.acquisition import acquisition_deadline, bounded_timeout, checkpoint
    from src.ibkr.market_data_client import _returned_market_data_type

    result = {"request_mode": "STREAMING", "selected": [], "quotes": [],
              "stream_volume_status": "STREAM_INTERRUPTED", "PAPER_READY": False}
    with acquisition_deadline(time.monotonic() + 25):
        scope = live_stream_paper_scope(client)
        contract = client.resolve_contract("SPY").contract
        if (contract.symbol != "SPY" or contract.secType != "STK" or contract.currency != "USD"
                or contract.exchange != "SMART" or type(contract.conId) is not int or contract.conId <= 0):
            raise RuntimeError("LIVE_STREAM_CONTRACT_UNSUPPORTED")
        result["selected"].append({"symbol": "SPY", "con_id": contract.conId})
        checkpoint()
        if live_stream_paper_scope(client) != scope:
            raise RuntimeError("LIVE_STREAM_PAPER_SCOPE_UNVERIFIED")
        if client.market_data_type != "LIVE" or getattr(client, "_requested_market_data_type_code", 1) != 1:
            raise RuntimeError("LIVE_STREAM_MARKET_DATA_TYPE_UNVERIFIED")
        limit = time.monotonic() + 12
        ticker = client.reqMktData(contract, genericTickList="", snapshot=False, regulatorySnapshot=False)
        req = ticker.reqId
        try:
            while True:
                checkpoint()
                with client._lock:
                    if live_stream_paper_scope(client) != scope:
                        raise RuntimeError("LIVE_STREAM_PAPER_SCOPE_UNVERIFIED")
                    client._raise_if_request_id_conflicted(req)
                    if req not in client._active_market_req_ids or client._ticker_by_req_id.get(req) is not ticker:
                        raise RuntimeError("LIVE_STREAM_REQUEST_SCOPE_UNVERIFIED")
                    remaining = limit - time.monotonic()
                    returned = _returned_market_data_type(ticker)
                    tick_type = ticker.volumeTickType
                    usable = tick_type == 8 and _usable_stream_volume(ticker.volumeRawValue)
                    live = (returned == "LIVE" and not getattr(ticker, "volumeNonLiveTypeObserved", False)
                            and not getattr(ticker, "mixedVolumeTickTypes", False))
                    if ticker.snapshotEnd:
                        status = "UNEXPECTED_SNAPSHOT_END"
                    elif ticker.brokerErrors:
                        status = "LIVE_STREAM_BROKER_ERROR"
                    elif remaining <= 0:
                        status = ("LIVE_STREAM_TYPE_UNCONFIRMED" if not live else
                                  "LIVE_TICK8_TIMING_UNVERIFIED" if usable else
                                  "LIVE_TICK8_VALUE_UNUSABLE" if tick_type == 8 and not usable else
                                  "LIVE_TICK8_NOT_OBSERVED")
                    elif live and usable:
                        status = "LIVE_TICK8_OBSERVED"
                    else:
                        status = None
                    if status:
                        result["stream_volume_status"] = status
                        result["quotes"].append({
                            "symbol": "SPY", "request_id": req, "requested_type": "LIVE",
                            "returned_type": returned, "snapshot_complete": ticker.snapshotEnd,
                            "volume_tick_type": tick_type, "volume_value_usable": usable,
                            **broker_error_facts(ticker.brokerErrors),
                        })
                        client.record_quote_completion(req, status.lower())
                        break
                client.waitOnUpdate(timeout=bounded_timeout(min(0.2, remaining)))
        finally:
            try:
                if result["stream_volume_status"] == "STREAM_INTERRUPTED":
                    client.record_quote_completion(req, "stream_interrupted")
            finally:
                client.cancelMktData(req)
                put("acquisition.json", result)
    return result


def summarize_live_volume_stream(acquisition, transport, quote_trace, report):
    """Project only fixed diagnostic facts from the one attributed request."""
    acquisition, transport, quote_trace = acquisition or {}, transport or {}, quote_trace or {}
    quotes, selected = acquisition.get("quotes", []), acquisition.get("selected", [])
    quote = quotes[0] if len(quotes) == 1 else {}
    identity = selected[0] if len(selected) == 1 else {}
    req = quote.get("request_id")
    target = transport.get("target_request_id")
    req_valid = type(req) is int and req > 0 and type(target) is int and req == target
    wire = [row for row in transport.get("records", []) if row.get("event") == "serialized_quote"]
    counts = transport.get("counters", {})
    fields = wire[0].get("fields", {}) if len(wire) == 1 else {}
    request_verified = bool(req_valid and len(wire) == 1 and wire[0].get("schema_verified") is True
        and all(fields.get(key) == value for key, value in {
            "request_id": str(req), "con_id": str(identity.get("con_id")), "symbol": "SPY",
            "sec_type": "STK", "exchange": "SMART", "currency": "USD",
            "snapshot": "0", "regulatory_snapshot": "0", "generic_ticks": "",
        }.items())
        and counts.get("serialized_quotes_verified") == counts.get("quote_socket_calls") == 1
        and (counts.get("quote_send_requested") or 0) > 0
        and counts.get("quote_send_requested") == counts.get("quote_send_returned")
        and counts.get("short_sends") == counts.get("quote_send_exceptions") == 0)
    trace = quote_trace.get("requests", {}).get(req, {}) if req_valid else {}
    cleanup = trace.get("cleanup") or {}
    def safe_count(mapping, key):
        value = mapping.get(key)
        return value if type(value) is int and value >= 0 else None
    transport_ticks = transport.get("volume_tick_counts", {})
    tick_counts = trace.get("tick_counts", {})
    volume_counts = {
        tick: {stage: safe_count(transport_ticks.get(tick, {}), stage) for stage in (
            "frame_progress", "queue_put", "queue_get", "decoder_entry", "decoder_return", "decoder_exception",
        )}
        for tick in ("8", "74")
    }
    callback_counts = {
        tick: {outcome: (safe_count(tick_counts, f"{tick}:{outcome}") or 0) if trace else None
               for outcome in ("accepted", "rejected")}
        for tick in ("8", "74")
    }
    coverage = transport.get("coverage_verified") is True
    # These three stage hooks precede callback delivery. Later queue-put and
    # decoder-return hooks can legitimately race with the closed observation.
    tick8_path_verified = (
        request_verified and coverage
        and all((volume_counts["8"][stage] or 0) > 0
                for stage in ("frame_progress", "queue_get", "decoder_entry"))
        and volume_counts["8"]["decoder_exception"] == 0
        and (callback_counts["8"]["accepted"] or 0) > 0
    )
    status = report.get("status", "FAIL")
    stream_status = acquisition.get("stream_volume_status", "STREAM_INTERRUPTED")
    if stream_status == "LIVE_TICK8_OBSERVED" and not tick8_path_verified:
        stream_status = "LIVE_TICK8_JOINED_EVIDENCE_INCOMPLETE"
        if status == "DIAGNOSTIC_COMPLETE":
            status = "DIAGNOSTIC_ONLY"
    return {
        "probe": "SPY_LIVE_READ_ONLY_STREAM", "symbol": "SPY",
        "status": status, "sdk": report.get("sdk"), "stream_volume_status": stream_status,
        "requested_type": quote.get("requested_type"), "returned_type": quote.get("returned_type"),
        "request_verified": request_verified,
        "coverage_verified": coverage, "tick8_path_verified": tick8_path_verified,
        "volume_counts": volume_counts, "callback_counts": callback_counts,
        "volume_value_usable": quote.get("volume_value_usable") is True,
        "broker_error_codes": quote.get("broker_error_codes", []),
        "local_cancel_and_retirement_verified": (
            cleanup.get("cancel_outcome") == "SDK_CANCEL_RETURNED_NOT_BROKER_ACK"
            and all(cleanup.get(key) is False for key in ("active_after", "ticker_present_after", "event_present_after"))
        ),
        "broker_audit_completed": report.get("broker_audit_completed") is True,
        "disconnected": report.get("disconnected") is True,
        "zero_order_mutations": report.get("zero_order_mutations") is True,
        "PAPER_READY": False,
    }


def acquire(client, put, *, put_private=None, requested_type="DELAYED", volume_symbol=None):
    from ibapi.scanner import ScannerSubscription
    from src.core.acquisition import acquisition_deadline, checkpoint, wait_event
    from src.ibkr.market_data_client import _clean, _returned_market_data_type, _resolve_snapshot_timestamp
    from src.config.config_resolver import get_config
    subscription = ScannerSubscription()
    subscription.instrument, subscription.locationCode, subscription.scanCode = 'STK', 'STK.US.MAJOR', 'TOP_PERC_GAIN'
    subscription.numberOfRows, subscription.abovePrice, subscription.belowPrice = 50, 1, 20
    result = {'scan_outcome': 'UNAVAILABLE', 'selected': [], 'quotes': [], 'PAPER_READY': False}
    with acquisition_deadline(time.monotonic() + 25):
        if volume_symbol:
            contract = client.resolve_contract(volume_symbol).contract
            if (contract.symbol != volume_symbol or contract.secType != "STK"
                    or contract.currency != "USD" or type(contract.conId) is not int or contract.conId <= 0):
                raise RuntimeError("PAPER_RELEASE_VOLUME_CALIBRATION_CONTRACT_UNSUPPORTED")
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
            checkpoint()
            ticker = client.reqMktData(c, genericTickList='', snapshot=True, regulatorySnapshot=False)
            req = ticker.reqId
            reason = 'interrupted'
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
                fields = {k: _clean(getattr(t, k, None)) for k in ('bid', 'ask', 'last', 'close', 'volume')}
                for k, value in fields.items():
                    if value is not None and (value < 0 if k == 'volume' else value <= 0):
                        fields[k] = None
                stamp = _resolve_snapshot_timestamp(t)
                age = (now-stamp).total_seconds() if stamp else None
                returned = _returned_market_data_type(t)
                available = bool(signalled and t.snapshotEnd and not t.brokerErrors
                    and client.is_connected() and returned != 'UNKNOWN'
                    and age is not None and 0 <= age <= int(get_config('IBKR_SNAPSHOT_MAX_AGE_SECONDS'))
                    and all(v is not None for v in fields.values()))
                result['quotes'].append({'symbol': c.symbol, 'con_id': c.conId, 'request_id': req,
                    'requested_type': requested_type, 'returned_type': returned, 'snapshot_complete': t.snapshotEnd,
                    'market_timestamp_utc': stamp.isoformat() if stamp else None, 'age_seconds': age,
                    'field_presence': {k: v is not None for k, v in fields.items()}, 'diagnostic_fields_available': available,
                    'canonical_qualification': 'NOT_PERFORMED',
                    'completion_reason': reason, **broker_error_facts(t.brokerErrors)})
                if put_private is not None:
                    from src.domain.volume_evidence import native_stock_volume_rejection
                    volume_sample = client.snapshot_volume_evidence(t)
                    put_private("native-volume.json", volume_sample)
                    result["native_volume_sample_status"] = (
                        native_stock_volume_rejection(volume_sample)
                        or ("LIVE_TICK8_CAPTURED_UNITS_UNVERIFIED" if available
                            else "PAPER_RELEASE_VOLUME_NATIVE_PROBE_INCOMPLETE")
                    )
            finally:
                client.record_quote_completion(req, reason)
                client.cancelMktData(req)
                put('acquisition.json', result)
            if put_private is not None and result.get("native_volume_sample_status") == "LIVE_TICK8_CAPTURED_UNITS_UNVERIFIED":
                history = client.reqHistoricalData(c, durationStr="20 D", barSizeSetting="1 day",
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
    if len(args) not in (3, 5, 6):
        raise RuntimeError('Expected phase/root/commit and optional explicit profile/tree/volume symbol')
    phase, root_text, expected = args[:3]
    profile, expected_tree = args[3:5] if len(args) >= 5 else ('quotes', None)
    volume_symbol = args[5] if len(args) == 6 else None
    if (volume_symbol is not None and not re.fullmatch(r"[A-Z][A-Z0-9. -]{0,14}", volume_symbol)) or (
            profile != "live-volume" and volume_symbol):
        raise RuntimeError("PAPER_RELEASE_VOLUME_CALIBRATION_CONTRACT_REQUIRED")
    stream = profile == 'live-volume-stream'
    if profile not in ('quotes', 'final-orders', 'live-volume', 'live-volume-stream'):
        raise RuntimeError('Unknown diagnostic profile')
    if profile != 'quotes' and (not expected_tree or len(expected_tree) != 40 or
                                     any(c not in '0123456789abcdef' for c in expected_tree)):
        raise RuntimeError('Diagnostic requires explicit reviewed tree')
    scope = {"quotes": "QUOTE_DIAGNOSTIC_ONLY", "final-orders": "FINAL_ORDERS_DIAGNOSTIC_ONLY",
             "live-volume": "LIVE_VOLUME_DIAGNOSTIC_ONLY",
             "live-volume-stream": "LIVE_VOLUME_STREAM_DIAGNOSTIC_ONLY"}[profile]
    root = Path(root_text); repo = root/'s'; evidence = root/'e'
    sys.path.insert(0, str(repo)); os.chdir(repo)
    from src.ibkr.evidence_safety import install_console_protection, scan_artifacts, write_json
    def put(name, value):
        write_json(evidence/name, value)
    if phase in ('package', 'seal'):
        if profile == "live-volume" or stream:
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
    diagnostic = result = transport = quote_trace = stream_scope = None
    client = None; before = None; original = None; original_hash = None; rc = 1
    class SilentConsole:
        def write(self, text):
            if diagnostic is not None:
                diagnostic.count('console_writes_suppressed')
            return len(text)
        def flush(self):
            pass
    if profile == 'final-orders' or stream:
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
                if stream:
                    from src.ibkr.sdk_profile import require_supported_sdk
                    if require_supported_sdk() != "10.50.2":
                        raise RuntimeError("LIVE_STREAM_OFFICIAL_SDK_REQUIRED")
                    report["sdk"] = "10.50.2"
                requested_type = "LIVE" if profile == "live-volume" or stream else "DELAYED"
                client = IbkrClient('127.0.0.1', 7497, 71, 5, requested_type, True)
                from src.ibkr.transport_diagnostic import TransportDiagnostic
                diagnostic = (TransportDiagnostic(client, volume_tick_strata=True)
                              if stream else TransportDiagnostic(client))
                diagnostic.__enter__()
                with acquisition_scope():
                    client.connect()  # One connection, no manager/reconnect wrapper.
                    diagnostic.record('negotiated', server_version=client.serverVersion())
                    stage('connected_acquisition_begin')
                    report['scanner_attempted'] = not stream and not volume_symbol
                    if stream:
                        if not wait_event(client._managed_accounts_event, 3):
                            raise RuntimeError("LIVE_STREAM_PAPER_SCOPE_UNVERIFIED")
                        stream_scope = live_stream_paper_scope(client)
                        require_diagnostic_session(profile, get_current_market_session())
                        result = acquire_live_volume_stream(client, put)
                    elif profile == "live-volume":
                        result = acquire(client, put, requested_type=requested_type, volume_symbol=volume_symbol,
                                         put_private=lambda name, value: write_json(root/name, value))
                    else:
                        result = acquire(client, put)
                    if profile == "live-volume":
                        report["native_volume_sample_status"] = result.get(
                            "native_volume_sample_status", "ROSS_VOLUME_EVIDENCE_MISSING",
                        )
                stage('acquisition_finished')
                complete = result["stream_volume_status"] == "LIVE_TICK8_OBSERVED" if stream else bool(
                                    result['selected'] and len(result['quotes']) == len(result['selected'])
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
                    if stream and live_stream_paper_scope(client) != stream_scope:
                        raise RuntimeError("LIVE_STREAM_PAPER_SCOPE_UNVERIFIED")
                    client._open_orders_event.clear(); client._open_orders_snapshot = {}
                    client.reqAllOpenOrders()
                    if not wait_event(client._open_orders_event, 5) or not client.is_connected():
                        raise RuntimeError('Final audit openOrderEnd missing/connection lost')
                    if stream and live_stream_paper_scope(client) != stream_scope:
                        raise RuntimeError("LIVE_STREAM_PAPER_SCOPE_UNVERIFIED")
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
                            quote_trace = {'requests': dict(client._quote_trace.requests),
                                'suppressed_logs': client._quote_trace.suppressed_logs,
                                'evicted_requests': client._quote_trace.evicted_requests,
                                'unknown_callbacks': dict(client._quote_trace.unknown_callbacks)}
                            put('quote-trace.json', quote_trace)
                        maps = {name: len(getattr(client, name)) for name in
                            ('_active_market_req_ids', '_market_events', '_market_data', '_ticker_by_req_id', '_req_id_by_contract_key')}
                        put('quote-cleanup.json', maps)
                        if not report['disconnected'] or any(maps.values()):
                            rc = 1
                    except BaseException as exc:
                        report['disconnect_error_type'] = type(exc).__name__; rc = 1
            if diagnostic is not None:
                if profile == 'final-orders' or stream:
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
                if stream:
                    report['zero_order_mutations'] = True
                final = safety.runtime_inventory(); put('final-runtime-inventory.json', final)
                if not final['completed'] or final['runtimes']:
                    raise RuntimeError('Final runtime inventory incomplete/nonempty')
                report['final_inventory_complete_empty'] = True
            except BaseException as exc:
                report['validation_error_type'] = type(exc).__name__; rc = 1
            if stream:
                summary = summarize_live_volume_stream(result, transport, quote_trace, report)
                if not (summary["request_verified"] and summary["local_cancel_and_retirement_verified"]):
                    rc = 1
                elif rc == 0 and summary["status"] == "DIAGNOSTIC_ONLY":
                    rc = 2
                if rc == 1:
                    summary["status"] = "FAIL"
                report["status"] = summary["status"]
                put("stream-volume-summary.json", summary)
            report['exit_code'] = rc
            if rc == 1:
                report['status'] = 'FAIL'
            put('result.json', report)
            stage('probe_finished')
    privacy = scan_artifacts(evidence); put('privacy-probe.json', privacy)
    return rc if privacy['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())

