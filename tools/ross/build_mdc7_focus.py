"""Upgrade an immutable MDC V7 release into a separate read-only research directory."""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import sys
from zipfile import ZipFile, ZIP_DEFLATED

BASE = "4d94f8d575a36f1ecd6a9e75109e59b44c8330e18a20d342fb21fb1efffad1e8"
ROOT = Path(__file__).resolve().parents[2]
PREFIX = "src/strategies/ross_momentum/"


SPACE_CHECK = """def check_space(free, previous):
    # Warn at 4 and 2 GiB. The original 1536 MiB reserve remains mandatory.
    mib = free // (1024 ** 2)
    level = next((limit for limit in (1536, 2048, 4096) if mib < limit), None)
    if level is not None and level != previous:
        print('MDC disk warning', mib, 'MiB free at', ROOT,
              '- capture stops below 1536 MiB. Preserve existing recordings.', flush=True)
    return level, mib >= 1536
"""


DAILY_OUTPUT = r"""def capture_folder(parent, name):
    path = parent / name
    path.mkdir(exist_ok=True)
    if path.is_symlink() or getattr(path, 'is_junction', lambda: False)():
        raise ValueError('unsafe capture directory')
    return path


def daily_event(day, run, event, **fields):
    '''Append small operator receipts. Sampling and archive integrity take priority.'''
    try:
        health = capture_folder(day, 'SystemHealth')
        log = health / (run + '_events.jsonl')
        if log.is_symlink():
            raise ValueError('unsafe health path')
        with log.open('a', encoding='utf-8') as output:
            output.write(json.dumps(dict(utc=stamp(),event=event,**fields),allow_nan=False)+'\n')
    except Exception as exc:
        print('Health log unavailable', type(exc).__name__, flush=True)


def daily_reports(target, meta):
    '''Export research views only after the source archive passed CRC and was renamed.'''
    day = target.parent
    run = meta['run']
    daily_event(day,run,'SEALED',archive=target.name,**{key:meta.get(key) for key in (
        'window_start','capture_start_utc','capture_end_utc','end_reason','recorded_seconds',
        'missed_between_samples','quote_events','quote_events_dropped','focus_clock_counts',
        'ib_error_codes','feed_notices','research_imports','analysis','phase')})
    try:
        with zipfile.ZipFile(target) as archive:
            for member in ('engine3_management.csv','independent_focus_sim.csv'):
                if member not in archive.namelist():
                    continue
                with archive.open(member) as src:
                    header = src.readline()
                    first = src.readline()
                    if not first.strip():
                        continue
                    dest = capture_folder(day,'Engine3_SIM')
                    prefix = target.stem.rsplit('_',1)[-1]
                    start = datetime.fromisoformat(meta['capture_start_utc']).astimezone(UK)
                    end = datetime.fromisoformat(meta['capture_end_utc']).astimezone(UK)
                    name = start.strftime('%Y%m%d_%H-%M-%S') + '_to_' + end.strftime(
                        '%H-%M-%S' if start.date() == end.date() else '%Y%m%d_%H-%M-%S')
                    if meta.get('end_reason') == 'LOW_SPACE':
                        name += '_LOW_SPACE'
                    path = dest / (name+'_UK_'+run+'_'+prefix+'_'+member)
                    with path.open('xb') as out:
                        out.write(header)
                        out.write(first)
                        shutil.copyfileobj(src,out)
    except Exception as exc:
        daily_event(day,run,'SIM_EXPORT_FAILED',archive=target.name,error=type(exc).__name__)
        print('SIM view unavailable. Original ZIP retained.',type(exc).__name__,flush=True)


"""

HEALTH = r"""def record_feed_notice(api,req,code,args,kw):
    if code not in (2103,2104,1100,1101,1102,354,10167,10168,10089,10186):
        return
    import re
    # Never store the broker message, account or arbitrary text.
    label=None
    if code in (2103,2104):
        message=kw.get('errorString',next((v for v in args if isinstance(v,str)),''))
        match=re.search(r':\s*([a-zA-Z][a-zA-Z0-9_.-]{0,30})\s*$',message) if isinstance(message,str) else None
        if match and not re.fullmatch(r'(?:DUK?|U)\d+',match[1],re.I):
            label=match[1].lower()
    with api.lock:
        row=api.active.get(req,{})
        if len(api.feed_notices)==api.feed_notices.maxlen:
            api.notice_overflow+=1
        api.feed_notices.append(dict(utc=stamp(),code=code,farm=label,
            epoch=getattr(api,'epoch',None),stream=row.get('stream_id'),con_id=row.get('con_id'),
            symbol=row.get('symbol'),active_count=len(api.active)))

def drain_feed_notices(api):
    with api.lock:
        rows=list(api.feed_notices)
        lost=api.notice_overflow
        api.feed_notices.clear()
        api.notice_overflow=0
    return dict(events=rows,dropped=lost)

"""


PROMOTION = """
def stream_event(api, row, reason, rank=None):
    # Called under api.lock. Records intent, never a broker acknowledgement.
    audit = getattr(api, 'stream_audit', None)
    if audit is None:
        return
    if len(audit['events']) >= 1024:
        audit['dropped'] += 1
        return
    audit['events'].append(dict(utc=now().isoformat(), action=reason, rank=rank,
        **{k: row.get(k) for k in ('stream_id','con_id','symbol','requested_utc',
           'rt_requested','broker_error','bid_received_utc','ask_received_utc')}))


def refresh_focus(streams, group, t):
    # Replace one plain subscription at a time. Never reuse its quote clocks.
    api = streams.api
    for cid, (rank, _) in group.items():
        if rank not in (1, 2, 3, 4, 5) or cid in streams.rt_disabled:
            continue
        stream = streams.ids.get(cid)
        if stream is None:
            if streams.cool.get(cid, (0,))[0] <= t:
                return False  # Service missing focus first.
            continue
        with api.lock:
            row = api.active.get(stream)
            if not row or row.get('broker_error') or row.get('rt_requested'):
                continue
            stream_event(api, row, 'PROMOTE_RT', rank)
            api.active.pop(stream)
            del streams.ids[cid]
        api.cancelMktData(stream)
        streams.next_send = t + .06
        return True
    return False
"""


FOCUS_CONTEXT = """
def standby_minute(api, leaders, elapsed, scan_at):
    # Called under the dispatch lock, only after scheduled and display work.
    if api.pending or not 30 <= elapsed < 720 or api.round not in (1, 2, 3):
        return
    if (295, 590, 770)[api.round - 1] - elapsed <= 30:
        return
    if any(r.get('state') == 'PENDING' for r in api.context.values()):
        return
    seen = {r.get('con_id') for r in api.context.values() if r.get('kind') == 'minute'}
    for rank, contract in sorted(leaders, key=lambda p: p[0] or 999):
        cid = contract.conId
        # A mid-round promotion can miss the scheduled history batch.
        # Use only an idle dispatch slot, without creating another request loop.
        if (type(rank) is int and (1 <= rank <= 5 or (rank in (6, 7) and cid in api.prepared_ids))
                and cid not in seen and api.targets.get(cid) == contract.symbol):
            api.pending.append(('minute', contract, rank, scan_at))
            return


def queue_focus_context(api, rank, contract, scan_at, *, standby=False):
    # Share the same per-segment budget and paced dispatcher with scheduled rounds.
    cid = contract.conId
    if (type(rank) is not int or rank not in ((6, 7) if standby else (1, 2, 3, 4, 5)) or type(cid) is not int
            or cid <= 0 or cid in api.targets or len(api.targets) >= 12):
        return False
    if standby and (api.pending or len(api.targets) >= 9 or len(api.prepared_ids) >= 2):
        return False
    if standby:
        api.prepared_ids.add(cid)
    api.targets[cid] = contract.symbol
    start_float(api, contract)
    for kind in ('issuer', 'news', 'daily'):
        if kind != 'daily' or cid not in api.display_symbols:
            api.pending.append((kind, contract, rank, scan_at))
    return True
"""


PROJECT_CHECK = r"""
def project_issue(folder, profile, lanes=("news", "float")):
    if not folder:
        return "PROJECT_NOT_SUPPLIED"
    root = Path(folder)
    if not root.is_absolute():
        return "PROJECT_NOT_ABSOLUTE"
    try:
        if not (root / ".venv" / "Scripts" / "python.exe").is_file():
            return "PROJECT_PYTHON_MISSING"
        for lane in lanes:
            path = root / "src" / "strategies" / "ross_momentum" / ("observer_" + lane + "_bridge.py")
            if not path.is_file():
                return lane.upper() + "_BRIDGE_MISSING"
            if hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest() != profile[lane]:
                return lane.upper() + "_BRIDGE_MISMATCH"
    except OSError:
        return "PROJECT_UNREADABLE"
    return None


def worker_status(folder, profile):
    return {lane: project_issue(folder, profile, (lane,)) or "VERIFIED" for lane in ("float", "news")}


def connect_research():
    folder = os.getenv("MDC7_PROJECT")
    status = worker_status(folder, RESEARCH_PROFILE)
    enabled = [lane for lane, state in status.items() if state == "VERIFIED"]
    RESEARCH_PROFILE["enabled"] = enabled
    for lane in status:
        RESEARCH_IMPORTS[lane + "_bridge"] = status[lane]
        print("Ross project", lane, status[lane], flush=True)
    if not enabled:
        RESEARCH_IMPORTS["project_issue"] = status["float"]
        print("Standalone capture. Use -ProjectRoot with the trusted checkout.", flush=True)
        return False
    root = Path(folder)
    RESEARCH_PROFILE.update(root=str(root), python=str(root/".venv"/"Scripts"/"python.exe"))
    return True
"""


def scope_evidence(source):
    """Scope evidence to the collector connection and freeze worker module hashes."""
    def replace(old, new):
        nonlocal source
        if source.count(old) != 1:
            raise ValueError("unexpected evidence source " + old)
        source = source.replace(old, new)

    for lane in ("float", "news"):
        bridge = ROOT / (PREFIX + "observer_" + lane + "_bridge.py")
        digest = sha256(bridge.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        source, n = re.subn(r"(?m)^(RESEARCH_PROFILE=dict\(.*?\b" + lane + r"=')[a-f0-9]{64}'",
                            lambda m: m[1] + digest + "'", source)
        if n != 1:
            raise ValueError("unrecognized bridge pin")
    # An old cached provider clock cannot prove when a lookup entered this window.
    replace("                    bucket.extend(items)", """                    available=stamp()
                    bucket.extend(dict(x,available_utc=available) for x in items)""")
    replace("if same(x) and x.get('shares') and _aware_timestamp(x['received_utc'])<=at]",
            "if same(x) and x.get('shares') and _aware_timestamp(x['received_utc'])"
            "<=_aware_timestamp(x.get('available_utc',x['received_utc']))<=at]")
    # Bind generated snapshots and this connection's context before replay.
    replace("            q=snapshot(r,None,i)\n            if q: quotes.append(q)", """            q=snapshot(r,None,i)
            if q:
                epoch=meta['connection_epoch']
                connected=datetime.fromtimestamp(epoch//10**9,UTC).replace(microsecond=epoch%10**9//10**6*1000)
                for tag in ('first_complete','direct_quote'):
                    if tag in q:
                        q[tag].update(connection_epoch=epoch,connection_start_utc=connected.isoformat(),
                                      feed_conflict=r.get('feed_conflict'),broker_error=r.get('broker_error'))
                quotes.append(q)""")
    replace("results=replay(dict(quotes=quotes,context=context,", """scoped=[dict(x,connection_epoch=x.get('connection_epoch',meta['connection_epoch']))
                        if x.get('kind')!='previous_close' else x for x in context]
                results=replay(dict(quotes=quotes,context=scoped,""")
    return source


def patch(source):
    def replace(old, new):
        nonlocal source
        if source.count(old) != 1:
            raise ValueError("unexpected collector source " + old)
        source = source.replace(old, new)

    replace("def space(): return shutil.disk_usage(ROOT).free>=1536*1024**2",
            SPACE_CHECK + "\ndef space(): return check_space(shutil.disk_usage(ROOT).free,None)[1]")
    replace("        last_tick=None;last_check=0", "        last_tick=None;last_check=0;disk_level=None")
    replace("                if not space(): raise RuntimeError('LOW_SPACE')",
            """                disk_level, enough = check_space(shutil.disk_usage(ROOT).free,disk_level)
                if not enough: raise RuntimeError('LOW_SPACE')""")
    replace("                segment.tick(at,rows,api)", """                if segment.meta['phase'] in ('PRE','RTH','AH'):
                    api.focus.step(group,t,observed_utc=at.isoformat())
                segment.tick(at,rows,api)""")
    replace("                    api.focus.step(group,t)\n                    api.advance_context", "                    api.advance_context")
    source = scope_evidence(source)
    replace("def start_float(api,c):", FOCUS_CONTEXT + "def start_float(api,c):")
    replace("""                if c.conId not in self.targets and len(self.targets)<12:
                    first_minutes.append((c.symbol,c.conId))
                    self.targets[c.conId]=c.symbol
                    start_float(self,c)
                    self.pending.extend((k,c,rank,scan_at) for k in ('issuer','news','daily')
                                        if k!='daily' or c.conId not in self.display_symbols)""",
            """                if queue_focus_context(self,rank,c,scan_at):
                    first_minutes.append((c.symbol,c.conId))""")
    replace("        # A visible leader can fall", """        if not preparing and elapsed <= 805:
            for rank,c in leaders:
                if queue_focus_context(self,rank,c,scan_at):
                    break
            if not self.pending and elapsed < 720:
                for rank,c in sorted(leaders, key=lambda r: r[0] or 999):
                    if queue_focus_context(self,rank,c,scan_at,standby=True):
                        break
        # A visible leader can fall""")
    replace("api.targets={};api.witness_ready", "api.targets={};api.prepared_ids=set();api.witness_ready")
    replace("        if not self.pending: return\n        with self.lock:\n            for old in self.context.values():",
            """        if not preparing and not self.pending:
            with self.lock:
                standby_minute(self, leaders, elapsed, scan_at)
        if not self.pending: return
        with self.lock:
            for old in self.context.values():""")
    # Check project binding before the launcher asks for account information.
    replace("        if not args.self_test: return", """        if not args.self_test:
            status = worker_status(os.getenv("MDC7_PROJECT"), RESEARCH_PROFILE)
            for lane, state in status.items():
                print("Ross project", lane, state, flush=True)
            if "VERIFIED" not in status.values():
                print("Standalone capture. Use -ProjectRoot with the trusted checkout.", flush=True)
            return""")
    replace("        print('Market Data Collector (MDC) V7 offline replay tests passed')",
            """        print('Market Data Collector (MDC) V7 offline replay tests passed')
        print('Project float/RSS offline checks', 'PASSED' if linked else 'SKIPPED')""")
    replace("        self.meta['research_imports']=dict(RESEARCH_IMPORTS)",
            """        self.meta['research_imports']=dict(RESEARCH_IMPORTS)
        self.meta['focus_context_revision']=2""")
    # Hash each bridge independently and check its pin again in invoke().
    bridge_start = source.index("def connect_research():")
    source = source[:bridge_start] + PROJECT_CHECK + source[source.index("\nDEPS=", bridge_start):]
    replace("        for lane in ('float','news'):\n            invoke(RESEARCH_PROFILE,lane,",
            "        for lane in RESEARCH_PROFILE['enabled']:\n            invoke(RESEARCH_PROFILE,lane,")
    replace("if not closed and RESEARCH_PROFILE['root'] and",
            "if not closed and 'float' in RESEARCH_PROFILE['enabled'] and")
    replace("'PASSED' if linked else 'SKIPPED'",
            "'PASSED' if len(RESEARCH_PROFILE['enabled']) == 2 else ('PARTIAL' if linked else 'SKIPPED')")
    replace("            self.batch={}; self.leaders=[]; self.active={}; self.errors=set()",
            "            self.batch={}; self.leaders=[]; self.active={}; self.errors=set()\n            self.feed_notices=deque(maxlen=512); self.notice_overflow=0")
    replace("            if code in (2104,2106,2158,2107,2108): return",
            "            record_feed_notice(self,reqId,code,args,kw)\n            if code in (2104,2106,2158,2107,2108): return")
    replace("ib_error_codes=sorted(api.errors))", "ib_error_codes=sorted(api.errors),feed_notices=drain_feed_notices(api))")
    replace("FOCUS_STARTS=deque()", "FOCUS_STARTS=deque()\nBOOK_COOLDOWN={}")
    replace(
        "        def realtimeBar(",
        """        def tickByTickBidAsk(self, reqId, time, bidPrice, askPrice, bidSize, askSize, tickAttribBidAsk):
            self.paired.receive(reqId,time,bidPrice,askPrice,bidSize,askSize,tickAttribBidAsk,now)
        def realtimeBar(""",
    )
    replace(
        "            self.focus.error(reqId,code)",
        """            self.paired.error(reqId)
            self.focus.error(reqId,code)""",
    )
    replace(
        "    api.focus=FocusBars(api,FOCUS_STARTS)",
        """    from src.strategies.ross_momentum.focus_bidask import FocusBidAsk
    api.paired=FocusBidAsk(api,BOOK_COOLDOWN)
    api.focus=FocusBars(api,FOCUS_STARTS,prepare=True)""",
    )
    replace(
        "            streams.step(group,t)",
        """            streams.step(group,t)
            wall=now()
            api.paired.step(group if slot_info(wall)[3] in ('PRE','RTH','AH') else {},streams.ids,t,wall)""",
    )
    replace(
        "    def sample(self,group,at):",
        "    def sample(self,group,at):\n        use_pairs=slot_info(at)[3] in ('PRE','RTH','AH')",
    )
    replace(
        "                rows.append(row)\n                if d:",
        """                if d and use_pairs:
                    row=api.paired.project(row,datetime.fromisoformat(row['time_utc']))
                rows.append(row)
                if d:""",
    )
    replace(
        "        self.meta.update(capture_end_utc=stamp()",
        """        if hasattr(api,'paired'):
            self.meta['paired_totals_since_connect']=dict(api.paired.stats)
        self.meta.update(capture_end_utc=stamp()""",
    )
    replace(
        "      *(k+'_received_utc' for k in FIELDS),",
        """      *(k+'_received_utc' for k in FIELDS),
      'primary_bid','primary_ask','primary_bid_received_utc','primary_ask_received_utc',
      'book_source','book_market_utc','book_request_id','bid_size','ask_size',""",
    )
    replace(
        '("realtimeBar", 10)',
        """("realtimeBar", 10), ("reqTickByTickData", 6),
                            ("cancelTickByTickData", 2), ("tickByTickBidAsk", 8)""",
    )
    replace("collector_version='7.0',", "collector_version='7.0',collector_build='7.3-focus',")
    replace("Market Data Collector (MDC) V7 READ ONLY.", "Market Data Collector (MDC) V7.3 READ ONLY.")
    start = source.index("def trigger_files(results):")
    end = source.index("# Standalone observer subset", start)
    source = (
        source[:start]
        + (ROOT / (PREFIX + "observation_reports.py")).read_text(encoding="utf-8").rstrip()
        + "\n\n"
        + source[end:]
    )
    replace("    def tick(self,at,rows,api):", """    def tick(self,at,rows,api):
        record_focus_health(self.meta, rows)""")
    replace("class Segment:", """def record_focus_health(meta, rows):
    from src.market_data.ross_book_clock import book_rejection
    totals = meta.setdefault('focus_clock_counts',dict(rows=0,live_trade=0,both_recent=0,joint=0,paired=0))
    for row in rows:
        if row.get('rank') not in (1,2,3,4,5):
            continue
        live = row.get('state') == 'LIVE'
        both = not book_rejection(row.get('bid_received_utc'),row.get('ask_received_utc'),row.get('time_utc'))
        totals['rows'] += 1
        totals['live_trade'] += live
        totals['both_recent'] += both
        totals['joint'] += live and both
        totals['paired'] += row.get('book_source') == 'TICK_BID_ASK'

def retry_delay(attempt):
    return (5,10,20,30)[min(3,attempt)]

class Segment:""")
    replace("theme+'_MDC7_'+run", "theme+'_From_'+at.astimezone(UK).strftime('%H%M%S')+'_UK_MDC7_'+run")
    replace("samples=info['recorded_seconds'],status=info['status']", """samples=info['recorded_seconds'],status=info['status'],
                         capture_start=info.get('capture_start_utc'),capture_end=info.get('capture_end_utc'),
                         end_reason=info.get('end_reason'),focus_clock_counts=info.get('focus_clock_counts')""")
    replace("            while now()<end:\n                if stop.exists(): return", """            failures=0
            while now()<end:
                attempt_started=time.monotonic()
                if stop.exists(): return""")
    replace("""                    print(code,'Retrying PAPER verification in 30 seconds.')
                    for _ in range(30):""", """                    if time.monotonic()-attempt_started >= 120:
                        failures=0
                    delay=retry_delay(failures)
                    failures+=1
                    print(code,'Retrying PAPER verification in',delay,'seconds.')
                    for _ in range(delay):""")
    replace("def save_block(target,meta):", HEALTH + DAILY_OUTPUT + "def save_block(target,meta):")
    replace("dest=day.parent.parent/'Uploads_4h'", "dest=day/'Uploads_4h'")
    replace("        tmp.rename(target)", "        tmp.rename(target)\n        daily_reports(target,meta)")
    replace("    for name in ('Engine3_PAPER','SystemHealth'):\n        (ROOT/name).mkdir(exist_ok=True)", "")
    replace("        self.base.mkdir()", """        self.base.mkdir()
        daily_event(folder,run,'START',archive=self.base.with_suffix('.zip').name,
                    phase=phase,capture_start_utc=at.isoformat(),connection_epoch=api.epoch)""")
    replace("        self.counts.update(counts)", """        self.counts.update(counts)
        if self.n == 1 or self.n % 60 == 0:
            daily_event(self.base.parent,self.meta['run'],'HEARTBEAT',sample=at.isoformat(),
                        streams=len(api.active),states=dict(counts),missed=self.missed,
                        focus_clock_counts=self.meta.get('focus_clock_counts'))""")
    replace("""                    with (folder/(run+'_interruptions.csv')).open('a',encoding='utf-8') as f:
                        f.write(stamp()+','+code+'\\n')""", """                    day=capture_folder(folder,now().astimezone(UK).strftime('%Y%m%d'))
                    daily_event(day,run,'INTERRUPTION',reason=code)""")
    # Preserve the independent price and size receipt clocks even on projected rows.
    replace("'book_source','book_market_utc','book_request_id','bid_size','ask_size',",
            """'book_source','book_market_utc','book_request_id','bid_size','ask_size',
      'bid_size_received_utc','ask_size_received_utc','last_size','last_size_received_utc',
      'primary_bid_size','primary_ask_size','primary_bid_size_received_utc','primary_ask_size_received_utc',""")
    replace("at+180,c", "at+300,c")
    replace("    api.paired=FocusBidAsk(api,BOOK_COOLDOWN)", """    from src.strategies.ross_momentum.observation_pulse import decode_print, rejected_print
    api.decode_print=decode_print
    api.rejected_print=rejected_print
    api.paired=FocusBidAsk(api,BOOK_COOLDOWN)""")
    replace("            if tickType==45 and", """            if tickType==48:
                with self.lock:
                    journal=getattr(self,'quote_journal',None)
                    if reqId in self.active and journal is not None:
                        received=now()
                        trade,reason=self.decode_print(value,received)
                        if trade is not None: journal.record(self.active[reqId],'rt_volume',trade,received)
                        else:
                            self.bad_prints+=1
                            journal.record(self.active[reqId],'rt_rejected',self.rejected_print(value,reason),received)
            if tickType==45 and""")
    replace("            self.feed_notices=deque", "            self.bad_prints=0\n            self.feed_notices=deque")
    replace("class Streams:", PROMOTION + "\nclass Streams:")
    replace("        for cid,(rank,c) in group.items():\n            if cid in self.ids",
            """        if refresh_focus(self,group,t): return
        ordered=sorted(group.items(),key=lambda item:item[1][0] not in (1,2,3,4,5))
        for cid,(rank,c) in ordered:
            if cid in self.ids""")
    replace("        self.seq=100000", "        self.rt_disabled=set()\n        self.seq=100000")
    replace("            if cid not in group or err in", """            if err and cid not in self.rt_disabled and api.active[i].get('rt_requested'):
                self.rt_disabled.add(cid)
                if err in (321,10090,354,10089):
                    with api.lock: stream_event(api, api.active[i], 'RT_FALLBACK')
                    api.cancelMktData(i)
                    with api.lock: api.active.pop(i,None)
                    del self.ids[cid]
                    self.next_send=t+.25
                    return
            if cid not in group or err in""")
    replace("            api.reqMktData(i,obj,'',False,False,[])", """            extra='233' if rank in (1,2,3,4,5) and cid not in self.rt_disabled else ''
            with api.lock:
                api.active[i]['rt_requested']=bool(extra)
                stream_event(api, api.active[i], 'REQUEST', rank)
            api.reqMktData(i,obj,extra,False,False,[])""")
    replace("        self.journal=QuoteJournal(api.epoch)", """        from src.strategies.ross_momentum.observation_pulse import Pulse
        self.pulse=Pulse()
        self.journal=QuoteJournal(api.epoch)""")
    replace("        self.callbacks.flush()", "        self.pulse.observe(events)\n        self.callbacks.flush()")
    replace("        self.callbacks.close()", """        self.callbacks.close()
        self.pulse.observe(events)
        self.meta['pulse']=self.pulse.report(self.journal.dropped)
        self.meta['pulse']['invalid_prints_since_connect']=api.bad_prints""")
    replace("collector_build='7.3-focus'", "collector_build='7.6-pulse'")
    replace("V7.3 READ ONLY.", "V7.6 READ ONLY.")
    replace("                api.cancelMktData(i)\n                with api.lock: api.active.pop(i,None)",
            """                with api.lock: stream_event(api, api.active[i], 'ERROR_CANCEL' if err else 'LEFT_GROUP')
                api.cancelMktData(i)
                with api.lock: api.active.pop(i,None)""")
    replace("        self.meta['focus_context_revision']=2", """        self.meta['focus_context_revision']=3
        self.meta['collector_release']='7.6.2'
        self.timing=self.meta['sampling_health']=dict(max_tick_interval_ms=None, free_mib_min=None)
        self.last_tick_ns=None
        with api.lock:
            api.stream_audit=self.meta['stream_audit']=dict(events=[], dropped=0, epoch=api.epoch)
            for row in api.active.values():
                stream_event(api,row,'CARRIED_IN')""")
    replace("        record_focus_health(self.meta, rows)", """        tick_ns=time.monotonic_ns()
        if self.last_tick_ns is not None:
            gap=(tick_ns-self.last_tick_ns)/1000000
            self.timing['max_tick_interval_ms']=max(self.timing['max_tick_interval_ms'] or 0,gap)
        self.last_tick_ns=tick_ns
        free=getattr(api,'free_mib',None)
        if free is not None:
            self.timing['free_mib_min']=min(free,self.timing['free_mib_min'] if self.timing['free_mib_min'] is not None else free)
        record_focus_health(self.meta, rows)""")
    replace("                disk_level, enough = check_space(shutil.disk_usage(ROOT).free,disk_level)",
            """                free_bytes=shutil.disk_usage(ROOT).free
                api.free_mib=free_bytes//(1024**2)
                disk_level, enough = check_space(free_bytes,disk_level)""")
    replace("            if api.quote_journal is self.journal: api.quote_journal=None",
            """            if api.stream_audit is self.meta['stream_audit']: api.stream_audit=None
            self.timing['free_mib_last_check']=getattr(api,'free_mib',None)
            if api.quote_journal is self.journal: api.quote_journal=None""")
    replace("V7.6 READ ONLY.", "V7.6.2 READ ONLY.")
    return source


def updated_bundle(data, focus):
    result = BytesIO()
    with ZipFile(BytesIO(data)) as source, ZipFile(result, "w", ZIP_DEFLATED) as dest:
        replacements = {
            "src/market_data/ross_book_clock.py": ROOT / "src/market_data/ross_book_clock.py"
        }
        for module in (
            "observation_replay",
            "three_engine_replay",
            "observation_management",
            "observation_reports",
            "observation_selection",
            "observation_handoff",
            "observation_structure",
            "sim_family_triggers",
            "observation_stream",
            "observation_feed",
            "observer_enrichment",
            "observer_volume",
            "observation_callbacks",
        ):
            name = PREFIX + module + ".py"
            if name in source.namelist() or not focus:
                replacements[name] = ROOT / name
        for module in ("protective_bid", "focus_bidask", "observation_pulse"):
            replacements[PREFIX + module + ".py"] = ROOT / (PREFIX + module + ".py")
        if focus:
            replacements[PREFIX + "replay_mdc_evidence.py"] = ROOT / "tools/ross/replay_mdc_evidence.py"
        for name in source.namelist():
            if name not in replacements:
                dest.writestr(name, source.read(name))
        for name, path in replacements.items():
            dest.writestr(name, path.read_bytes())
    return result.getvalue()


def build(path, destination):
    data = path.read_bytes()
    if sha256(data).hexdigest() != BASE:
        raise ValueError("Expected original V7 package")
    with ZipFile(BytesIO(data)) as source:
        files = {name: source.read(name) for name in source.namelist()}
    app = "Market_Data_Collector_v7.py"
    launcher = "Start_MDC_V7.ps1"
    code = patch(files[app].decode())
    for name in ("FocusBars.zip", "RossReplay.pyz"):
        old = sha256(files[name]).hexdigest()
        files[name] = updated_bundle(files[name], name == "FocusBars.zip")
        code = code.replace(old, sha256(files[name]).hexdigest())
    compile(code, app, "exec")
    files[app] = code.encode()
    files[launcher] = files[launcher].replace(
        b"param([switch]$CheckOnly)", b"param([switch]$CheckOnly, [string]$ProjectRoot)"
    ).replace(
        b"if ((Split-Path -Leaf $PWD.Path)",
        b"if ($ProjectRoot) { $env:MDC7_PROJECT = (Resolve-Path -LiteralPath $ProjectRoot).Path } elseif ((Split-Path -Leaf $PWD.Path)",
    )
    files[launcher] = files[launcher].replace(
        b"    $checks = @(",
        b"    if (-not $env:MDC7_PROJECT -and $env:VIRTUAL_ENV -and "
        b"(Split-Path -Leaf $env:VIRTUAL_ENV) -eq '.venv') {\r\n"
        b"        $env:MDC7_PROJECT = Split-Path -Parent $env:VIRTUAL_ENV\r\n    }\r\n"
        b"    $checks = @(")
    if files[launcher].count(b"$ProjectRoot") != 3:
        raise ValueError("project launcher mismatch")
    files[launcher], count = re.subn(
        b"expectedHash = '[0-9A-Fa-f]{64}'",
        b"expectedHash = '" + sha256(files[app]).hexdigest().upper().encode() + b"'",
        files[launcher],
    )
    if count != 1:
        raise ValueError("launcher mismatch")
    files[launcher] = files[launcher].replace(b"V7 - Ross", b"V7.6.2 - Ross")
    files["READ_ME_FIRST.txt"] += (
        b"\r\nV7.6 records tick 48 rejection reasons and bounded samples separately. No order authority. V7.6 keeps primary streams for up to 300s after focus when capacity permits. New and promoted top-five streams request RTVolume prints in raw units. Pulse counts are diagnostic only. V7.6 records focus_clock_counts in metadata, labels actual segment starts and retries connection failures after 5/10/20/30 seconds. It adds optional paced BidAsk for up to five focus contracts during PRE/RTH/AH. Subscription errors leave primary collection active. Never run alongside another collector. No orders.\r\n"
    )
    guide = files["READ_ME_FIRST.txt"].decode().replace("\r\n","\n")
    start = guide.index("Output under")
    end = guide.index("Windows use UK")
    guide = guide[:start] + r"""Output under %USERPROFILE%\RossObservationEvidence\P01_Samples\MarketData\YYYYMMDD
The UK date contains original 15-minute ZIPs and these subfolders.
SystemHealth contains per-run JSON lines with segment starts, first and every
60th heartbeat, interruptions and sealed archive summaries.
Engine3_SIM appears only when there are research rows. They include rejected
experiments and open outcomes. These are never broker executions.
Uploads_4h contains convenience bundles with coverage at UK four-hour boundaries.
Send the original ZIPs or their bundles. Previous captures are untouched.

""" + guide[end:]
    files["READ_ME_FIRST.txt"] = guide.replace("after 30 seconds", "after 5/10/20/30 seconds").replace("V7 |","V7.6.2 |").encode()
    files["READ_ME_FIRST.txt"] += b"\r\nV7.6.2 adds idle minute-history preparation at ranks 6 and 7 using V7.6 replay compatibility. Check stream_audit and sampling_health in metadata.json. Subscription intents are not receipts. SIM exports show UK start and end times. Workers are checked individually.\r\n"
    destination.mkdir(exist_ok=False)
    for name, content in files.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


if __name__ == "__main__":
    build(Path(sys.argv[1]), Path(sys.argv[2]))
