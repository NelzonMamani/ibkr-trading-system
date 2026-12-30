"""One isolated process for a local check or a bounded Core READ_ONLY observation."""
from decimal import Decimal
import os
import re
import sys
import time
import threading
from contextlib import closing, nullcontext
import json
from pathlib import Path
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from functools import wraps
import socket
import math
sys.path.insert(0,str(Path(__file__).resolve().parent))
from ross73 import ENDPOINT, REV, Blocked, calendar, require, profile

MUTATIONS=('placeOrder','cancelOrder','reqGlobalCancel','exerciseOptions','reqAutoOpenOrders',
           'replaceFA','updateDisplayGroup','updateConfig','cancelOrderWithManualTime')
BAD_CODES={100,101,102,162,2001,326,354,420,502,504,1100,1101,1300,10089,10167,10197}
TRANSPORT_CODES={502,504,1100,1101,1300}
TRANSPORT_REASONS = {'IBKR_'+str(c) for c in TRANSPORT_CODES} | {'TRANSPORT_LOST','TRANSPORT_UNAVAILABLE'}
WINDOW_SECONDS = 4*60*60 - 60
PIPELINE = ('cycles_run', 'watchlist_count', 'setups_detected', 'triggers_fired', 'trade_intents')
MEASUREMENTS = ('last_price','pct_change_resolved','volume','premarket_volume','rvol',
                'avg_volume_20d','float_shares','float_millions','fresh_news_count')
QUALIFIERS = ('pct_change_qualification_usable','rvol_qualification_usable','catalyst_present','halted')


def observation_phase(utc, days):
    """Calendar labels for telemetry only. No override of Core market permissions."""
    local = utc.astimezone(ZoneInfo("America/New_York"))
    today = local.date()
    day = days.get(today.isoformat())
    if not day:
        return "UNCOVERED"
    hhmm = local.strftime("%H:%M")
    if hhmm >= "20:00" or hhmm < "03:50":
        target = today + timedelta(days=1) if hhmm >= "20:00" else today
        following = days.get(target.isoformat())
        if not following:
            return "UNCOVERED"
        return "OVERNIGHT_PROBE" if following["status"] == "OPEN" else "CLOSED"
    if day["status"] != "OPEN" or hhmm < day["pre_start"]:
        return "CLOSED"
    if hhmm < day["rth_open"]:
        return "PRE"
    if hhmm < day["rth_close"]:
        return "RTH"
    close = datetime.fromisoformat(today.isoformat() + "T" + day["rth_close"])
    return "AH" if hhmm < (close + timedelta(hours=4)).strftime("%H:%M") else "CLOSED"


def symbol_of(value):
    if (type(value) is str and re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", value)
            and not re.search(r"(?:DUK?|U|F|I)\d", value)):
        return value


def numeric(value):
    if type(value) is Decimal and not value.is_finite():
        return None
    if type(value) in (float, int, Decimal) and abs(value)<1e16 and math.isfinite(value):
        return value if type(value) is int else float(value)


def selection_facts(row, *, daily=False):
    """Raw scalar measurements only. No fill-in or attribution by symbol alone."""
    get = row.get if isinstance(row, dict) else lambda key: getattr(row, key, None)
    symbol = symbol_of(get('symbol'))
    if symbol is None:
        return None
    cid = get('con_id')
    facts = dict(symbol=symbol, con_id=cid if type(cid) is int and 0<cid<2**31-1 else None)
    for key in MEASUREMENTS:
        facts[key] = numeric(get(key))
    for key in QUALIFIERS:
        value = get(key)
        facts[key] = value if type(value) is bool else None
    if daily:
        # Prep-only or quarantined candidates cannot fall back to legacy phase RVOL.
        metric = get('readonly_rvol') or {}
        facts.update(rvol=numeric(metric.get('rvol')), avg_volume_20d=numeric(metric.get('adv')),
                     rvol_upper=numeric(metric.get('rvol_upper')), adv20_lower=numeric(metric.get('adv_lower')),
                     rvol_cumulative=numeric(metric.get('volume')), rvol_age_s=numeric(metric.get('age_s')),
                     rvol_execution_usable=False)
        if metric.get('phase') != 'PRE':
            facts['premarket_volume'] = None
        for key, target in [('source','rvol_source'), ('rvol_band','rvol_band')]:
            value = metric.get(key)
            if type(value) is str and value in (
                    'ROSS73_LOT_BOUND','MDC_SHARES','IDENTITY','NO_CUMULATIVE','INVALID_ADV',
                    'UNIT_CONFLICT','NO_ADV','THRESHOLD_UNCERTAIN','UNMEASURED_SDK',
                    'OUTSIDE_SESSION','UNKNOWN','STANDARD','FLEXIBLE','BELOW'):
                facts[target] = value
        calculated = metric.get('calculated')
        if type(calculated) is str and re.fullmatch(r'[0-9T:.+\-]{19,40}',calculated):
            facts['rvol_calculated_utc'] = calculated
        if facts['rvol'] is None:
            facts['rvol_qualification_usable'] = False
    return facts


def volume_book(folder):
    # Only the launcher's private review cache can supply an exact ADV.
    # Never create a database or wait for the background reviewer here.
    import sqlite3
    from src.scanner.ross_readonly_rvol import VolumeBook
    sys.path.append(str(Path(__file__).resolve().parents[2]))
    try:
        from research.ross_selection.sessions import prior_sessions
        from research.ross_selection.adv_cache import AdvCache
    finally:
        sys.path.pop()
    path = folder.parent / 'review' / 'supplements.sqlite'

    def lookup(symbol, contract, dates, at):
        try:
            if (not path.is_file() or path.is_symlink() or path.parent.is_symlink()
                    or getattr(path.parent, 'is_junction', lambda:False)()):
                return None
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=0)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                hit = AdvCache.lookup_connection(db, symbol, contract, dates,
                                                 round(at.timestamp()*1_000_000))
                return hit[1] if hit else None
        except (OSError, sqlite3.Error, ArithmeticError, ValueError):
            return None
    return VolumeBook(prior_sessions, lookup)


def pipeline(core):
    raw = getattr(core, "_pipeline_runtime_counts", {})
    return {name: raw[name] for name in PIPELINE if type(raw.get(name)) is int}


class Observation:
    """Store only typed fields, never SDK objects, account data, URLs or console output."""
    def __init__(self, guard, days):
        self.guard = guard
        self.days = days
        self.sequence = 0
        self.lock = threading.Lock()
        self.core = None
        self.dispatch = {}
        self.previous = {}
        self.rvol_book = None
        self.stream = (guard.run / 'events.jsonl').open('x', encoding='utf-8', buffering=1)

    def emit(self, kind, **fields):
        with self.lock:
            now = datetime.now(timezone.utc)
            label = observation_phase(now, self.days)
            if label == "UNCOVERED":
                self.guard.fail('CALENDAR_EXPIRED')
            self.sequence += 1
            data = dict(kind=kind, utc=now.isoformat(), phase=label, seq=self.sequence, **fields)
            try:
                self.stream.write(json.dumps(data, allow_nan=False, separators=(',', ':')) + '\n')
            except (OSError, ValueError, TypeError):
                self.guard.fail('EVENT_WRITE_FAILED')
        if self.rvol_book is not None:
            self.rvol_book.record(data)

    def attach_requests(self, sdk):
        # Observe the final IB API request after native compatibility conversion.
        # Do not subscribe to any additional symbols or market data.
        def tap(method, original):
            @wraps(original)
            def observed(owner, *args, **kwargs):
                if owner is self.guard.client and self.guard.authorized:
                    rid = args[0] if args else kwargs.get('reqId')
                    asset = args[1] if len(args)>1 else kwargs.get('contract')
                    if type(rid) is int:
                        key = (method, rid)
                        con_id = numeric(getattr(asset, 'conId', None))
                        name = symbol_of(getattr(asset, 'symbol', None))
                        if key in self.dispatch:
                            # Ambiguous request identities must not inherit another symbol.
                            name = con_id = None
                        self.dispatch[key] = (name, con_id)
                        extra = {}
                        if method == 'reqHistoricalData':
                            rth = args[6] if len(args)>6 else kwargs.get('useRTH')
                            extra['use_rth'] = int(rth) if type(rth) in (bool,int) and rth in (0,1) else None
                            width = args[4] if len(args)>4 else kwargs.get('barSizeSetting')
                            if isinstance(width, str) and re.fullmatch(r'\d{1,3} (?:secs?|mins?|hours?|days?)', width):
                                extra['bar_size'] = width
                            source = args[5] if len(args)>5 else kwargs.get('whatToShow')
                            if source in ('TRADES', 'MIDPOINT', 'BID', 'ASK', 'BID_ASK'):
                                extra['what'] = source
                        self.emit('request', method=method, request_id=rid, symbol=name, con_id=con_id, **extra)
                return original(owner, *args, **kwargs)
            return observed
        for method in ('reqMktData', 'reqHistoricalData'):
            if hasattr(sdk, method):
                setattr(sdk, method, tap(method, getattr(sdk, method)))

    def callback(self, name, args):
        rid = args[0]
        if type(rid) is not int:
            return
        if name == 'scannerData' and len(args)>=3:
            contract = getattr(args[2], 'contract', None)
            self.emit('scanner', request_id=rid, rank=numeric(args[1]),
                      symbol=symbol_of(getattr(contract, 'symbol', None)),
                      con_id=numeric(getattr(contract, 'conId', None)))
        elif name == 'historicalData' and len(args)>=2:
            sym, cid = self.dispatch.get(('reqHistoricalData', rid), (None, None))
            bar = args[1]
            stamp = getattr(bar, 'date', None)
            if type(stamp) not in (str, int) or not re.fullmatch(
                    r'\d{8,10}(?:\s{1,2}\d{2}:\d{2}:\d{2}(?: (?:US/Eastern|America/New_York|Europe/London|UTC|GMT|EST|EDT))?)?',
                    str(stamp)):
                stamp = None
            self.emit('history', request_id=rid, symbol=sym, con_id=cid, bar_time=stamp,
                      **{k:numeric(getattr(bar, k, None)) for k in ('open','high','low','close','volume')})
        elif name == 'historicalDataEnd':
            sym, cid = self.dispatch.get(('reqHistoricalData', rid), (None, None))
            states = getattr(self.guard.client, '_historical_states', None)
            if isinstance(states,dict):
                state = states.get(rid) or {}
                if state.get('status') != 'COMPLETE_BARS' or not state.get('end_received'):
                    self.emit('history_end', request_id=rid, symbol=sym, con_id=cid, accepted=False)
                    return
            self.emit('history_end', request_id=rid, symbol=sym, con_id=cid)
        elif name in ('tickPrice','tickSize','marketDataType','tickString') and len(args)>=2:
            sym, cid = self.dispatch.get(('reqMktData', rid), (None, None))
            fields = dict(request_id=rid, symbol=sym, con_id=cid,
                          market_data_type=numeric(self.guard.types.get(rid)))
            if name == 'marketDataType':
                self.emit('data_type', **fields)
            elif name == 'tickString':
                if (len(args)>=3 and type(args[1]) is int and args[1] in (45,88)
                        and type(args[2]) is str and re.fullmatch(r'[0-9]{10}(?:\.[0-9]{1,6})?',args[2])):
                    epoch = float(args[2])
                    if 1_000_000_000 <= epoch < 4_102_444_800:
                        self.emit('quote', **fields, callback=name, tick=args[1], value=epoch)
            elif len(args)>=3:
                self.emit('quote', **fields, callback=name, tick=numeric(args[1]), value=numeric(args[2]))

    def attach_core(self, core):
        self.core = core
        original_cycle, original_trace = core.run_once, core._trace_event

        @wraps(original_trace)
        def trace(stage, payload, *args, **kwargs):
            result = original_trace(stage, payload, *args, **kwargs)
            if stage in ('PATTERN_EVAL', 'SETUP_DETECTED', 'CONFIRMATION_PASS', 'TRIGGER_READY',
                         'INTENT_EMITTED', 'NO_SETUP', 'QUOTE_REJECTED', 'SESSION_BLOCK',
                         'CONNECTIVITY_RETRY') and isinstance(payload, dict):
                self.emit('decision', stage=stage, symbol=symbol_of(payload.get('symbol')))
            return result

        @wraps(original_cycle)
        def cycle(*args, **kwargs):
            result = original_cycle(*args, **kwargs)
            cadence = getattr(core, '_strategy_cadence_state', {}).get('ross_momentum')
            lists = {}
            for name in ('top_n', 'watchlist', 'focus'):
                batch = getattr(cadence, name, None)
                stamp = getattr(batch, 'timestamp_utc', None)
                asof = stamp.isoformat() if isinstance(stamp, datetime) else None
                lists[name] = dict(asof=asof,
                    symbols=[s for s in (getattr(batch, 'symbols', None) or []) if symbol_of(s)][:50])
                rows = (getattr(batch, 'rows', None) or [])[:50]
                points = [point for row in rows if (point:=selection_facts(row, daily=self.rvol_book is not None)) is not None]
                if self.previous.get(name) != (asof, points):
                    self.previous[name] = (asof, points)
                    for point in points:
                        self.emit('selection', bucket=name, asof=asof, **point)
            self.emit('cycle', pipeline=pipeline(core), **lists)
            return result

        core._trace_event, core.run_once = trace, cycle

def fatal_code(e):
    code=e.get('code')
    if code==162 and 'scanner subscription cancelled' in str(e.get('message','')).lower():
        return None
    return code if code in BAD_CODES else None
FLAGS={'IBKR_KILL_SWITCH':True,'IBKR_READONLY_ENABLED':True,'IBKR_API_WRITE_ALLOWED':False,
       'EXECUTION_ENABLED':False,'EXECUTION_ENABLED_EFFECTIVE':False,'IBKR_ORDER_TRANSLATION_ENABLED':False,
       'IBKR_ORDER_SUBMISSION_ENABLED':False,'IBKR_FALLBACK_ENABLED':False,'FORCE_CLEAN_START':False,
       'MANUAL_FOCUS_ENABLED':False,'ROSS_MOMENTUM_STRATEGY_ENABLED':True,'MEAN_REVERSION_STRATEGY_ENABLED':False,
       'STATISTICAL_INTRADAY_MOMENTUM_STRATEGY_ENABLED':False,'NEWS_ENABLED':True,'ROSS_REQUIRE_NEWS':True,
       'ROSS_ISSUER_QUERY_ENABLED':True,'NEWS_MAINTENANCE_ENABLED':True}

def check_policy():
    from src.config import runtime_config as rc
    from src.config.config_resolver import get_config
    from src.ibkr.read_only_guard import assert_read_only_allows,validate_read_only_guard
    require(rc.resolve_ibkr_connection()==ENDPOINT and rc.get_run_mode().value=='READ_ONLY','ENDPOINT_OR_MODE')
    require(rc.get_ibkr_readonly_enabled() and not any((rc.get_execution_enabled(),
            rc.get_ibkr_api_write_allowed(),rc.get_ibkr_order_submission_enabled(),
            rc.get_ibkr_order_translation_enabled(),rc.get_ibkr_fallback_enabled())),'BROKER_WRITE_OR_FALLBACK')
    for k,v in FLAGS.items():require(get_config(k) is v,'CONFIG_'+k)
    for k,v in dict(RISK_PROFILE='MICRO',SELECTED_STRATEGY='ross_momentum',SCANNER_MODE_EFFECTIVE='LIVE_READONLY',
                    SCANNER_DATA_SOURCE='IBKR',IBKR_MARKET_DATA_TYPE='LIVE',IBKR_MAX_SYMBOLS_PER_CYCLE=15,
                    SCANNER_TOP_GAINERS_COUNT=15,FOCUS_MAX_SYMBOLS_PER_STRATEGY=5).items():
        require(get_config(k)==v,'CONFIG_'+k)
    require(not get_config('SESSION_PHASE_OVERRIDE') and os.environ.get('ROSS_PAPER_RELEASE_ENABLED')=='0'
            and os.environ.get('FLATTEN_ON_STARTUP')=='false','UNSAFE_OVERRIDE')
    validate_read_only_guard()
    for action in ('PLACE_ORDER','MODIFY_ORDER','CANCEL_ORDER'):
        try:assert_read_only_allows(action)
        except RuntimeError:continue
        raise Blocked('GUARD_NOT_ENFORCED')

def pin(manager):
    require(not manager.is_connected() and manager.existing_client is None,'MANAGER_ALREADY_USED')
    manager.pin_readonly_client_id(73,preserve_completed_accounts=True)
    cfg=manager.config
    require((cfg.host,cfg.port,cfg.base_client_id,cfg.run_mode)==ENDPOINT and
            cfg.readonly_enabled is True and cfg.market_data_type=='LIVE' and
            cfg.max_client_id_retries==1,'UNPINNED_MANAGER')

def validate_account(client,expected):
    require(re.fullmatch('DUK?[0-9]+',expected) is not None,'NOT_PAPER')
    require((client.host,client.port,client.client_id)==ENDPOINT[:3] and
            client.readonly_enabled is True and client.clientId==73,'SESSION_MISMATCH')
    require(client._managed_accounts_event.is_set() and
            tuple(client._managed_accounts)==(expected,),'ACCOUNT_MISSING_AMBIGUOUS_OR_WRONG')

class Guard:
    def __init__(self,run):
        self.run=run
        self.stop=run/'STOP'
        self.attempts=0
        self.failed=''
        self.expected=''
        self.lock=threading.Lock()
        self.open=False
        self.client=None
        self.authorized=False
        self.native_count=0
        self.observation=None
        self.bids={}
        self.asks={}
        self.types={}
        self.quotes=set()
        self.counts=dict(scanner_rows=0,historical_bars=0,volume_ticks=0,live_quote_requests=0)
    def fail(self,reason):
        if not self.failed or (self.failed in TRANSPORT_REASONS and reason not in TRANSPORT_REASONS):
            self.failed=reason
        self.stop.touch(exist_ok=True)
        raise Blocked(reason)
    def audit(self,event,args):
        if event!='socket.connect':return
        address=args[1]
        # Windows asyncio creates its wakeup socketpair with a temporary local listener.
        caller=sys._getframe(1)
        if (caller.f_code is getattr(getattr(socket,'_fallback_socketpair',None),'__code__',None)
                and caller.f_locals.get('csock') is args[0]
                and address==caller.f_locals['lsock'].getsockname()[:2]
                and address[0] in ('127.0.0.1','::1') and address[1]>1024
                and address[1] not in (7496,7497,4001,4002)):
            return
        if self.failed or self.stop.exists():
            # A request already in flight may try a further HTTP connection while
            # the Core cancels acquisition. Refuse the connection before dispatch.
            if self.observation and isinstance(address,tuple) and len(address)>=2 and address[1] in (80,443):
                raise ConnectionAbortedError("Research acquisition stopped")
            self.fail('NETWORK_AFTER_STOP')
        if not self.open:self.fail('NETWORK_OUTSIDE_OBSERVATION')
        if not isinstance(address,tuple) or len(address)<2:self.fail('UNEXPECTED_SOCKET')
        host,port=address[:2]
        if (host,port)==ENDPOINT[:2]:
            with self.lock:
                if self.client is None or self.native_count:self.fail('EXTRA_IBKR_CONNECTION')
                self.native_count+=1
        elif host.startswith(('127.','::1','::ffff:127.')) or port in (7496,7497,4001,4002):
            self.fail('UNEXPECTED_BROKER_ENDPOINT')
        elif not self.authorized or port not in (80,443):
            self.fail('UNEXPECTED_DATA_ENDPOINT')
    def deny(self,*args,**kwargs):
        self.attempts+=1
        self.fail('ORDER_OR_MUTATION_ATTEMPT')
    def install(self,sdk,native):
        # Additional process-local restrictions, never installed in MDC or the PAPER operator.
        connect=sdk.connect
        @wraps(connect)
        def guarded(owner,host,port,clientId,*a,**kw):
            with self.lock:
                if (not self.open or type(owner) is not native
                    or (host,port,clientId)!=ENDPOINT[:3] or owner.readonly_enabled is not True):
                    self.fail('UNEXPECTED_SDK_CONNECTION')
                if self.client is not None:
                    # The manager may notice a broken connection before the monitor.
                    # Refuse the reconnect and require a fresh, isolated worker.
                    if (self.observation and self.authorized and owner is not self.client
                            and not self.client.is_connected()):
                        self.check_errors(self.client)
                        self.fail('TRANSPORT_LOST')
                    self.fail('UNEXPECTED_SDK_CONNECTION')
                self.client=owner
            return connect(owner,host,port,clientId,*a,**kw)
        sdk.connect=guarded
        for cls in (sdk,native):
            for name in MUTATIONS+('submit_order','modify_order','cancel_order'):
                for suffix in ('','ProtoBuf'):
                    if hasattr(cls,name+suffix):setattr(cls,name+suffix,self.deny)
        managed=native.managedAccounts
        @wraps(managed)
        def accounts(client,accountsList):
            managed(client,accountsList)
            if tuple(client._managed_accounts)!=(self.expected,):
                self.fail('ACCOUNT_MISSING_AMBIGUOUS_OR_WRONG')
        native.managedAccounts=accounts
        if self.observation:
            self.observation.attach_requests(sdk)
        # Keep aggregate callback evidence in the report.
        def count_after(name,original):
            @wraps(original)
            def observed(client,*a,**kw):
                book = getattr(self.observation, 'rvol_book', None)
                # Serialize publication with the native wake-up. Dispatch holds
                # the same RLock. Never hold the volume lock across an SDK call.
                native_lock = getattr(client, '_lock', None)
                synchronize = book is not None and native_lock is not None and name in ('historicalDataEnd','tickSize')
                with (native_lock if synchronize else nullcontext()):
                    result=original(client,*a,**kw)
                    if client is self.client and self.authorized:
                        self.record(name,a)
                    return result
            return observed
        for name in ('scannerData','historicalData','historicalDataEnd','tickSize','tickPrice','tickString','marketDataType'):
            if hasattr(native,name):setattr(native,name,count_after(name,getattr(native,name)))
    def record(self,name,args):
        if not args:return
        rid=args[0]
        if name=='scannerData':self.counts['scanner_rows']+=1
        if name=='historicalData':self.counts['historical_bars']+=1
        if name=='tickSize' and len(args)>2 and args[1]==8:self.counts['volume_ticks']+=1
        if name=='marketDataType' and len(args)>1:
            self.types[rid]=args[1]
            if args[1]!=1:self.fail('NONLIVE_DATA_TYPE')
        if name=='tickPrice' and len(args)>2:
            if args[1] in (66,67,68):self.fail('DELAYED_PRICE')
            if args[1] in (1,2):
                (self.bids if args[1]==1 else self.asks)[rid]=float(args[2])
        if (self.types.get(rid)==1 and 0<self.bids.get(rid,0)<=self.asks.get(rid,0)
                and math.isfinite(self.asks[rid])):
            self.quotes.add(rid)
            self.counts['live_quote_requests']=len(self.quotes)
        if self.observation:
            self.observation.callback(name,args)
    def check_errors(self,c):
        transport=None
        for e in list(getattr(c,'_broker_error_events',())):
            code=fatal_code(e)
            if (self.observation and code == 162 and
                    'hmds query returned no data' in str(e.get('message','')).lower() and
                    'pacing' not in str(e.get('message','')).lower()):
                continue
            if code in TRANSPORT_CODES:
                transport=code
            elif code:
                self.fail('IBKR_'+str(code))
        if transport:self.fail('IBKR_'+str(transport))
    def monitor(self,done):
        next_report=0
        while not done.wait(.25):
            try:
                c=self.client
                if c is None:continue
                self.check_errors(c)
                if self.authorized:
                    if c.is_connected():
                        validate_account(c,self.expected)
                        if self.observation and time.monotonic()>=next_report:
                            self.observation.emit("heartbeat",callbacks=dict(self.counts),
                                                  pipeline=pipeline(self.observation.core))
                            next_report=time.monotonic()+15
                    elif self.observation and not self.stop.exists():
                        controller=getattr(self.observation.core, 'stop_controller', None)
                        if controller is None or not controller.is_stop_requested():
                            self.fail('TRANSPORT_LOST')
            except Blocked as exc:
                self.failed=self.failed or str(exc)
                self.stop.touch(exist_ok=True)
                return
            except Exception:
                self.failed='MONITOR_ERROR';self.stop.touch();return

def active_window(now):
    current=now.astimezone(ZoneInfo('America/New_York'))
    d=calendar()['coverage']['days'].get(current.date().isoformat(),{})
    require(d.get('status')=='OPEN','OUTSIDE_COVERED_TRADING_DAY')
    # A short diagnostic attempt, only during covered PRE or regular hours.
    require(current.strftime('%H:%M')>=d['pre_start'] and
            (current+timedelta(minutes=6)).strftime('%H:%M')<d['rth_close']
            and current.hour<16,'OUTSIDE_OBSERVATION_WINDOW')

def cash_label(issue,values):
    if issue:
        return issue if re.fullmatch(r'PAPER_CAPITAL_[A-Z_]+',str(issue)) else 'UNKNOWN'
    cash=values.get('settled_cash')
    if type(cash) not in (int,float) or not math.isfinite(cash):return 'UNKNOWN'
    return 'POSITIVE' if cash>0 else 'NONPOSITIVE'

def account_diagnostics(client,guard,report):
    # Read-only diagnostics use this client's request IDs. Never touch the operator's audit client.
    from src.core.capital_management_authority import PaperEntryCapital
    expected=guard.expected
    validate_account(client,expected)
    report.update(settled_usd='UNKNOWN',position_snapshot='UNKNOWN',account_wide_orders='PENDING_EXCLUSIVE_CHECK')
    positions=client.position_snapshot(timeout_seconds=6)
    validate_account(client,expected)
    if (positions.status=='COMPLETE' and positions.account==expected and positions.scope_identity is not None
            and positions.scope_identity==client.account_capital_scope(expected)):
        report['position_snapshot']='ROWS_PRESENT' if positions.rows else 'NO_ROWS'
    guard.check_errors(client)
    require(not guard.stop.exists(),'OBSERVATION_STOPPED')
    result=client.account_capital_snapshot(expected_account=expected,timeout_seconds=10,require_settled_usd=True)
    validate_account(client,expected)
    terms=PaperEntryCapital(client,expected,result,require_settled_usd=True)
    issue,values=terms.inspect(datetime.now(timezone.utc))
    report['settled_usd']=cash_label(issue,values)
    guard.check_errors(client)
    require(not guard.stop.exists(),'OBSERVATION_STOPPED')

def launch_core(manager,guard,core_type,report):
    from src.ibkr.mutation_audit import snapshot,require_zero_attempts
    from src.ibkr.shutdown_evidence import REQUIRED_HOOKS
    from scripts.certification.pr1090_terminal_observation_supervisor import runtime_inventory
    report['stage']='runtime_inventory'
    census=runtime_inventory(include_controllers=True,owned_pids=(os.getpid(),))
    require(census.get('completed') and not census['runtimes'],'OTHER_ROSS_RUNTIME_OR_INCOMPLETE_INVENTORY')
    stream=guard.observation
    if stream:
        stream.emit('starting',overnight_venue_verified=False,execution_allowed=False)
    else:
        active_window(datetime.now(timezone.utc))
    require_zero_attempts(snapshot())
    check_policy()
    require(not guard.failed and not guard.stop.exists(),'OBSERVATION_STOPPED')
    report['stage']='paper_tws_handshake'
    done=threading.Event()
    monitor=threading.Thread(target=guard.monitor,args=(done,),daemon=True)
    guard.open=True
    monitor.start()
    try:
        try:
            client=manager.connect()
        except Exception as exc:
            if stream and guard.client is not None:
                guard.check_errors(guard.client)
                if (not guard.failed and 'CLEANUP FAILED' not in str(exc)
                        and '326' not in str(exc)
                        and (isinstance(exc.__cause__,(ConnectionRefusedError,ConnectionResetError,TimeoutError))
                             or str(exc.__cause__)=='IBKR connection timeout waiting for handshake')):
                    guard.fail('TRANSPORT_UNAVAILABLE')
            raise
        require(client is guard.client and guard.native_count==1 and manager.is_connected(),'WRONG_CONNECTION')
        validate_account(client,guard.expected)
        require(not guard.failed and not guard.stop.exists(),'ADMISSION_REFUSED')
        guard.authorized=True
        report['paper_account_matched']=True
        report['stage']='paper_account_read_only'
        if stream:
            # No additional balance or position requests for the continuous observer.
            stream.emit('connected',client=73,execution_allowed=False)
        else:
            account_diagnostics(client,guard,report)
        report['stage']='core_startup'
        core=core_type()
        check_policy()
        require(core.run_mode.value=='READ_ONLY' and core.execution_enabled is False and
                core.ibkr_api_write_allowed is False and core._paper_release is None and
                core.market_data_hub is not None and core._enabled_strategy_keys()==['ross_momentum'],
                'CORE_MODE_OR_DATA_MISMATCH')
        validate_account(client,guard.expected)
        report['stage']='core_cycles'
        if stream:
            stream.attach_core(core)
            core.run_forever()
        else:
            core.run_forever(max_cycles=3)
        report['stage']='shutdown'
        report['pipeline']=pipeline(core)
        proof=core.shutdown_evidence
        hooks={r['hook'] for r in proof.hooks if r.get('completed') is True}
        if not (core._shutdown_finished and set(REQUIRED_HOOKS)<=hooks and
                all(x.get('completed') is True for x in proof.hooks) and
                not any(x.get('mode')=='PANIC' for x in proof.events)):
            guard.fail('INCOMPLETE_SHUTDOWN')
        if manager.is_connected() or manager.connection_metadata()['connection_generation']!=1:
            guard.fail('SESSION_CONTINUITY_FAILED')
        report['shutdown']='HOOKS_COMPLETE_AND_DISCONNECTED'
        guard.check_errors(client)
        require(not guard.failed,guard.failed or 'MONITOR_FAILURE')
        if stream:
            require(guard.stop.is_file(),'CORE_HALTED_EARLY')
            report['data_coverage'] = (
                'NO_COMPLETED_CORE_CYCLE' if not report['pipeline'].get('cycles_run') else
                'NO_SCANNER_ROWS' if not guard.counts['scanner_rows'] else
                'NO_LIVE_BID_ASK' if not guard.quotes else 'SCAN_AND_QUOTES_SEEN')
            stream.emit('stopped',data_coverage=report['data_coverage'],pipeline=report['pipeline'])
        else:
            require(report['pipeline'].get('cycles_run',0)>0,'NO_COMPLETED_CORE_CYCLE')
            require(not guard.stop.exists(),'OBSERVATION_STOPPED_OR_TIMED_OUT')
            require(guard.counts['scanner_rows'] and guard.quotes,'NO_SCANNER_OR_LIVE_BID_ASK_EVIDENCE')
    finally:
        guard.open=False
        done.set();monitor.join(2)
        report['cleanup_verified']=False
        try:
            if manager.existing_client is not None:manager.disconnect(reason='isolated_readonly_exit')
            report['mutations']=snapshot()
            require_zero_attempts(report['mutations'])
            if (monitor.is_alive() or manager.is_connected() or guard.attempts
                    or (stream and guard.client is not None and guard.client.is_connected())):
                guard.fail('UNSAFE_OR_INCOMPLETE')
        except BaseException:
            guard.fail('CLEANUP_OR_MUTATION_FAILURE')
        report['cleanup_verified']=True
        require(not guard.failed,guard.failed or 'UNSAFE_OR_INCOMPLETE')
    report['status']='READ_ONLY_COMPLETED'

def check_storage(run):
    """Exercise the same storage constructor and metadata insert in a separate check directory."""
    import getpass
    from src.storage.storage_engine import StorageEngine
    from src.config.runtime_config import get_persistence_sqlite_path
    require(getpass.getuser() == 'RossReadOnly73', 'WORKER_IDENTITY')
    expected = (run / 'runtime.sqlite3').resolve()
    require(not expected.exists() and
            Path(get_persistence_sqlite_path()).resolve() == expected, 'UNSAFE_STORAGE_PATH')
    store = StorageEngine()
    try:
        require(store.enabled and store.backend == 'sqlite' and expected.is_file(),
                'PRIVATE_STORAGE_UNAVAILABLE')
    finally:
        store.shutdown()


def error_site(error):
    # Use code object locations only. Never persist messages, locals or full paths.
    tb = error.__traceback__
    fields = {}
    if tb is not None:
        while tb.tb_next is not None:
            tb = tb.tb_next
        name = Path(tb.tb_frame.f_code.co_filename).name
        if re.fullmatch(r'[A-Za-z0-9_]{1,60}[.]py', name):
            fields['error_site'] = name + '.L' + str(tb.tb_lineno)
    for attr in ('errno','winerror'):
        value = getattr(error, attr, None)
        if type(value) is int:
            fields[attr] = value
    return fields


def run_worker(mode,run,expected):
    report=dict(status='BLOCKED',stage='startup',source=REV,mode='READ_ONLY',client=73,mdc_client=71,
                paper_ready=False,native_acceptance='PENDING',paper_account_matched=False)
    guard=Guard(run)
    guard.expected=expected
    sys.addaudithook(guard.audit)
    result=2
    try:
        require(sys.flags.isolated and sys.flags.dont_write_bytecode,'ISOLATED_PYTHON_REQUIRED')
        require(mode in ('check','observe','continuous'),'MODE')
        for k,v in profile(run,calendar()).items():
            if k not in ('PATH','LANG','LC_ALL'):require(os.environ.get(k)==v,'PROFILE_'+k)
        sys.path.insert(0,str(Path.cwd()))
        sys.path.insert(1,str(Path.cwd()/'src'))
        from src.ibkr.evidence_safety import capture_console,register_account,install_console_protection
        if expected:register_account(expected)
        with capture_console(run/'private'):
            install_console_protection()
            from scripts.certification import pr1040_real_readonly_runtime_observation_adapter as adapter
            safe=adapter.build_safe_readonly_env()
            adapter.apply_readonly_runtime_overrides(safe)
            report['stage']='authority'
            check_policy()
            report['read_only_guards']='PASS'
            report['stage']='SDK'
            from src.ibkr.sdk_profile import require_supported_sdk
            report['sdk']=require_supported_sdk()
            report['stage']='runtime_import'
            from src.main import CoreOrchestrator
            from src.adapters.brokers.ibkr.ibkr_connection_manager import get_shared_ibkr_connection_manager
            from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
            from ibapi.client import EClient
            for name in ('src.main','src.core.orchestrator','src.adapters.brokers.ibkr.ibkr_client',
                         'src.adapters.brokers.ibkr.ibkr_connection_manager',
                         'scripts.certification.pr1040_real_readonly_runtime_observation_adapter'):
                actual=Path(sys.modules[name].__file__).resolve()
                require(actual==Path.cwd().joinpath(*name.split('.')).with_suffix('.py').resolve(),
                        'SOURCE_OUTSIDE_PRIVATE_COPY')
            report['stage']='exact_client_pin'
            manager=get_shared_ibkr_connection_manager(readonly_enabled=True)
            pin(manager)
            if mode=='continuous':
                require(os.name=='nt' and re.fullmatch('DUK?[0-9]+',expected),'LOCAL_PAPER_ONLY')
                guard.observation=Observation(guard,calendar()['coverage']['days'])
                from src.scanner import ross_readonly_rvol
                guard.observation.rvol_book = volume_book(run)
                ross_readonly_rvol.install(guard.observation.rvol_book,
                    lambda now: observation_phase(now,guard.observation.days),
                    sdk=report['sdk'], endpoint=ENDPOINT)
            guard.install(EClient,IbkrClient)
            require(CoreOrchestrator._enabled_strategy_keys()==['ross_momentum'],'EXTRA_STRATEGY')
            check_policy()
            require(not guard.failed and guard.client is None,'PREMATURE_CONNECTION')
            if mode in ('observe','continuous'):
                require(os.name=='nt' and re.fullmatch('DUK?[0-9]+',expected),'LOCAL_PAPER_ONLY')
                launch_core(manager,guard,CoreOrchestrator,report)
            else:
                report['stage']='storage_preflight'
                check_storage(run)
                require(not guard.failed and guard.client is None, 'PREMATURE_CONNECTION')
                report.update(status='LOCAL_CHECK_OK',storage='LOCAL_DATABASE_OK')
            result=0
    except BaseException as e:
        report.update(error_site(e))
        report['reason']=guard.failed or (str(e) if isinstance(e,Blocked) else type(e).__name__)
        if not guard.failed and '326' in str(e) and report['stage']=='paper_tws_handshake':
            report['reason']='IBKR_326_CLIENT_ID_BUSY'
        if isinstance(e,ModuleNotFoundError):report['missing_module']=e.name
        if report['stage']=='SDK':report['reason']='SDK_UNVERIFIED_USE_THE_PROJECT_APPROVED_INTERPRETER'
    finally:
        if guard.observation:
            guard.observation.stream.close()
        report['blocked_writes']=guard.attempts
        report['callbacks']=guard.counts
        report['broker_connections_attempted']=guard.native_count
        if guard.failed or guard.attempts:
            report.update(status='BLOCKED',reason=guard.failed or 'WRITE_ATTEMPT')
            result=2
        (run/'report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    return result

if __name__=='__main__':
    mode,=sys.argv[1:]
    run=Path(os.environ['PR1090_EVIDENCE_DIR']).resolve()
    # A timeout affects only this disposable worker. Allow one minute for Core shutdown.
    def deadline():
        time.sleep(WINDOW_SECONDS if mode=='continuous' else 180)
        (run/'STOP').touch()
        time.sleep(90)
        os._exit(3)
    threading.Thread(target=deadline,daemon=True).start()
    raise SystemExit(run_worker(mode,run,sys.stdin.readline().strip()))
