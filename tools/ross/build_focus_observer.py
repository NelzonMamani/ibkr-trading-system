"""Build the read-only Market Data Collector (MDC) V6 from the exact extracted V5 package. No TWS launch."""
import hashlib
import inspect
from pathlib import Path
import sys
import zipfile

APPLICATION = "Market_Data_Collector_v6.py"
LAUNCHER_NAME = "Start_Market_Data_Collector_v6.ps1"
BASE = "1965e3a7bfb5ed4813805e8c6accdb98d9eb4244b16c3becd491e3c83903e21a"
LAUNCHER = "779dfe83530d19f45385f9db8c02b0249f5d7344886f4061470e5eee9de66707"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def research_preflight(profile):
    """Check optional imports in the research interpreter without requesting market data."""
    import json
    import subprocess
    names = ("yfinance", "requests", "feedparser")
    probe = """
import contextlib, importlib, json, os, sys
def offline(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.sendto'):
        raise PermissionError('offline import check')
sys.addaudithook(offline)
sys.path.insert(0, sys.argv[1])
result = {}
with open(os.devnull, 'w') as sink, contextlib.redirect_stdout(sink):
    for name in sys.argv[2:]:
        try:
            importlib.import_module(name)
            result[name] = 'IMPORTED'
        except ModuleNotFoundError as exc:
            result[name] = 'MISSING' if exc.name == name else 'IMPORT_ERROR'
        except Exception:
            result[name] = 'IMPORT_ERROR'
print(json.dumps(result))
"""
    try:
        proc = subprocess.run([profile["python"], "-I", "-c", probe, profile["root"], *names],
                              cwd=profile["root"], timeout=12, check=True, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        result = json.loads(proc.stdout)
        if (not isinstance(result, dict) or set(result) != set(names)
                or any(v not in ("IMPORTED", "MISSING", "IMPORT_ERROR") for v in result.values())):
            raise ValueError("unexpected import report")
    except (OSError, ValueError, subprocess.SubprocessError):
        result = dict.fromkeys(names, "CHECK_FAILED")
    degraded = [name for name in names if result[name] != "IMPORTED"]
    print("MDC V6 research imports", "DEGRADED" if degraded else "OK",
          " ".join(name + "=" + result[name] for name in names), flush=True)
    if degraded:
        print("Basic capture remains available. Check optional packages in the Python environment used to build MDC.",
              flush=True)
    return result


def verify_chart_bundle(folder):
    """Exercise the shipped Engine 2 registry without the checkout, broker or web."""
    import subprocess
    probe = """
import sys, zoneinfo
from datetime import datetime, timezone
def offline(event, args):
    if event in ('socket.connect','socket.getaddrinfo','socket.sendto'):
        raise PermissionError('offline chart preflight')
sys.addaudithook(offline)
zoneinfo.reset_tzpath([sys.argv[2]])
sys.path.insert(0, sys.argv[1])
from src.strategies.ross_momentum.observation_stream import ClosedTradeStream
from src.strategies.ross_momentum.observation_replay import usable
stream = ClosedTradeStream('XYZ', 42, 9, 71)
start = int(datetime(2026,12,21,14,40,tzinfo=timezone.utc).timestamp())
def stamp(t):
    return datetime.fromtimestamp(start+t,timezone.utc).isoformat()
for i in range(0,300,5):
    stream.push(9,71,start+i,3,3.2,2.9,3.1,100,stamp(i+5))
report = stream.review(stamp(301))
if report.get('execution_allowed') is not False or report.get('bars') != {'10s':30,'1m':5,'5m':1}:
    raise ValueError('invalid chart review')
"""
    try:
        subprocess.run([sys.executable, "-I", "-c", probe, str((folder/"FocusBars.zip").resolve()),
                        str((folder/"zones").resolve())], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, check=True, timeout=30)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        raise ValueError("isolated Engine 2 chart preflight failed") from None


def verify_stream_sdk(load_sdk):
    """Verify the pinned SDK and MDC's actual call shapes without opening a socket."""
    from inspect import signature
    try:
        feed = load_sdk()
        # Unbound methods include self. Bind placeholders only, never call EClient.
        for name, count in (("reqRealTimeBars", 7), ("cancelRealTimeBars", 2),
                            ("realtimeBar", 10)):
            method = getattr(feed, name)
            if not callable(method):
                raise TypeError(name)
            signature(method).bind(*([None] * count))
    except Exception as exc:
        raise SystemExit("MDC V6 needs verified IB API 10.50.2, protobuf 5.29.5 "
                         "and real-time bar support. No connection made.") from exc
    print("MDC V6 SDK and bar interfaces verified offline.", flush=True)


def prepare_launcher(shell):
    """Allow the same Windows interpreter to be checked before any user input."""
    start = b"    Write-Host 'Ross P01 Observer V5 - READ ONLY'"
    if shell.count(start) != 1 or shell.count(b"& {") != 1:
        raise ValueError("unexpected launcher preflight hook")
    check = b"""    $checks = @('--sdk-self-test')
    if ($CheckOnly) { $checks += '--self-test' }
    & $python -I -u $observer @checks
    if ($LASTEXITCODE -ne 0) { throw 'MDC SDK preflight failed. No connection made.' }
    if ($CheckOnly) { return }
"""
    return shell.replace(b"& {", b"param([switch]$CheckOnly)\r\n& {").replace(
        start, check.replace(b"\n", b"\r\n") + start)


def build(source, output):
    """Accept an extracted collector or its original ZIP without extracting over V5."""
    if source.is_dir():
        return _build(source, output)
    with zipfile.ZipFile(source) as archive:
        names = archive.namelist()
        roots = [n for n in names if n.split("/")[-1] == "Ross_Observer_v5.py"]
        if len(roots) != 1 or len(set(names)) != len(names):
            raise ValueError("expected one unambiguous V5 application package")
        if sum(item.file_size for item in archive.infolist()) > 32 * 1024 * 1024:
            raise ValueError("unexpected V5 package size")
        # The pinned script supplies the exact dependency list. Nothing
        # from this ZIP is executed or used as a destination path.
        root = zipfile.Path(archive, at=roots[0][:-len("Ross_Observer_v5.py")])
        return _build(root, output)


def _build(source, output):
    original = (source / "Ross_Observer_v5.py").read_bytes()
    shell = (source / "Start_Ross_Observer_v5.ps1").read_bytes()
    if digest(original) != BASE or digest(shell) != LAUNCHER:
        raise ValueError("unexpected V5 package")
    code = original.decode()
    import ast
    deps = ast.literal_eval(code.split("DEPS=", 1)[1].splitlines()[0])
    payload = {name: (source / name).read_bytes() for name in deps}
    if any(digest(data) != deps[k] for k, data in payload.items()):
        raise ValueError("unexpected V5 dependency")
    output.mkdir(exist_ok=False)
    for name, data in payload.items():
        dest = output / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    # Keep the V5 input package immutable. The stream worker
    # loads a separate copy with the current chart and trigger implementation.
    root = Path(__file__).resolve().parents[2]
    prefix = "src/strategies/ross_momentum/"
    updated = [prefix + name + ".py" for name in (
        "observer_volume", "observer_float_cache", "observer_enrichment", "observation_float", "observation_stream", "observation_feed", "observation_replay",
        "observation_structure", "observation_management", "observation_selection", "sim_family_triggers", "three_engine_replay")]
    updated.append("src/market_data/ross_book_clock.py")
    updated.append("src/strategies/common/triggers/trigger_abcd_continuation.py")
    updated.append(prefix + "observation_reports.py")
    for unit in ("observation_callbacks", "observation_reports"):
        filename = prefix + unit + ".py"
        if filename not in updated:
            updated.append(filename)
    bundle = output / "FocusBars.zip"
    with zipfile.ZipFile(output / "RossReplay.pyz") as old, zipfile.ZipFile(bundle, "x", zipfile.ZIP_DEFLATED) as new:
        for name in old.namelist():
            if name.startswith("src/") and name not in updated:
                new.writestr(name, old.read(name))
        for name in updated:
            new.write(root / name, name)
        for script in ("audit_abcd_lifecycle.py", "replay_mdc_evidence.py"):
            new.write(root / "tools/ross" / script, prefix + script)
    # Refresh only the packaged selection code, retaining V5's replay driver and tests.
    selection = prefix + "observation_selection.py"
    replay = output / "RossReplay.pyz"
    replacement = output / "updated.pyz"
    with zipfile.ZipFile(replay) as old, zipfile.ZipFile(replacement, "x", zipfile.ZIP_DEFLATED) as new:
        if old.namelist().count(selection) != 1:
            raise ValueError("missing unique selection module")
        for name in old.namelist():
            new.writestr(name, (root / selection).read_bytes() if name == selection else old.read(name))
    replacement.replace(replay)
    deps[replay.name] = digest(replay.read_bytes())
    verify_chart_bundle(output)
    deps[bundle.name] = digest(bundle.read_bytes())

    def replace(old, new):
        nonlocal code
        if code.count(old) != 1:
            raise ValueError("V5 source mismatch " + old)
        code = code.replace(old, new)

    # V5 embeds its own report writer. Refresh the standalone copy as well
    # as the library so archived results carry current exit evidence.
    start = code.index("def trigger_files(results):")
    end = code.index("# Standalone observer subset", start)
    renderer = (root / prefix / "observation_reports.py").read_text(encoding="utf-8")
    replace(code[start:end], renderer.rstrip() + "\n\n")

    # Front-load the existing first minute request for each new leader.
    # Keep already queued work and the display witness priority intact.
    replace("            for rank,c in chosen:", """            first_minutes=[]
            insertion=len(self.pending)
            for rank,c in chosen:""")
    replace("                    self.targets[c.conId]=c.symbol", """                    first_minutes.append((c.symbol,c.conId))
                    self.targets[c.conId]=c.symbol""")
    replace("        # A visible leader can fall outside", """            if first_minutes:
                batch=self.pending[insertion:]
                batch.sort(key=lambda item: not (item[0]=='minute' and
                           (item[1].symbol,item[1].conId) in first_minutes))
                self.pending[insertion:]=batch
        # A visible leader can fall outside""")

    # Keep quote callbacks through segment rotation. No files or analysis
    # on the IBKR callback thread. Archive publication remains atomic.
    replace("api.active[i]=dict(stream_id=i,requested_utc=stamp(),",
            "api.active[i]=dict(stream_id=i,symbol=c.symbol,con_id=cid,requested_utc=stamp(),")
    replace("                    self.active[i][k+'_received_utc']=stamp()",
            """                    received=now()
                    self.active[i][k+'_received_utc']=received.isoformat(timespec='milliseconds')""")
    replace("                    d['quote_updates']=d.get('quote_updates',0)+1",
            """                    d['quote_updates']=d.get('quote_updates',0)+1
                    journal=getattr(self,'quote_journal',None)
                    if journal is not None: journal.record(d,k,v,received)""")
    replace("        def tickSize(self,reqId,tickType,size):", """        def tickSize(self,reqId,tickType,size):
            side={0:'bid_size',3:'ask_size',5:'last_size'}.get(tickType)
            if side: self.update_field(reqId,side,str(size))""")
    replace("        self.beats=(self.base/", """        from src.strategies.ross_momentum.observation_callbacks import QuoteJournal, _FIELDS
        self.callbacks=(self.base/'quote_events.csv').open('x',encoding='utf-8',newline='')
        self.callback_writer=csv.writer(self.callbacks)
        self.callback_writer.writerow(_FIELDS)
        self.journal=QuoteJournal(api.epoch)
        with api.lock:
            api.quote_journal=self.journal
        self.beats=(self.base/""")
    replace("        self.writer.writerows(rows)", """        self.writer.writerows(rows)
        with api.lock:
            events=self.journal.drain()
        self.callback_writer.writerows(events)
        self.callbacks.flush()""")
    replace("        for f in (self.out,self.beats,self.scans): f.close()", """        with api.lock:
            if api.quote_journal is self.journal: api.quote_journal=None
            events=self.journal.drain()
            self.meta.update(self.journal.summary())
        self.callback_writer.writerows(events)
        self.callbacks.close()
        for f in (self.out,self.beats,self.scans): f.close()""")
    replace("        with zipfile.ZipFile(tmp) as z:\n            if z.testzip(): raise RuntimeError('ZIP_CRC')",
            """        from src.strategies.ross_momentum.observation_callbacks import append_review
        append_review(tmp,prior_sessions(day)[0])
        with zipfile.ZipFile(tmp) as z:
            if z.testzip(): raise RuntimeError('ZIP_CRC')""")

    # Keep the original public pages and delegate any missing provider to
    # the canonical float worker. Bind the worker interpreter and checkout.
    profile = {"root": str(root), "python": sys.executable}
    for lane in ("news", "float"):
        profile[lane] = digest((root / prefix / ("observer_" + lane + "_bridge.py")).read_bytes())
    replace("        except Exception as exc: item['issue']=type(exc).__name__", """        except Exception as exc:
            item['issue']=type(exc).__name__
            if type(getattr(exc,'code',None)) is int: item['http_status']=exc.code
            retry=str((getattr(exc,'headers',None) or {}).get('Retry-After',''))
            if retry.isdigit() and len(retry)<=9: item['retry_after_s']=int(retry)
            if type(exc) is ValueError and str(exc) in ('size','identity','ambiguous','number','float'):
                item['parse_failure']=str(exc)""")
    replace("if (len(floats)==2 and set(out['float_sources'])",
            "if (len(floats)==2 and not any(x.get('cached') for x in floats) and set(out['float_sources'])")
    replace("                out['float_status']='SINGLE_SOURCE'",
            """                out['float_status']='SINGLE_SOURCE'
                if any(x.get('cached') for x in floats):
                    out['float_status']='CACHED_REVIEW_ONLY'
                    out['cached_float_by_source']={x['provider']:x['shares'] for x in floats if x.get('cached')}""")
    replace("                    else: out['float_status']='CONFLICT'",
            "                    else: out['float_status']=out['float_pair_review']")
    replace("https://finviz.com/quote.ashx?t=", "https://finviz.com/stock?t=")
    replace("                    if max(values)<=1.02*min(values) and (min(values)>20000000 or max(values)<=20000000):",
            """                    from src.strategies.ross_momentum.observation_float import provider_pair_state
                    out['float_pair_review']=provider_pair_state(floats[0],floats[1],q['symbol'],q['con_id'])
                    if out['float_pair_review']=='AGREE_REVIEW_ONLY':""")
    replace("def public_float(symbol,con_id):", "def public_float(symbol,con_id,only):")
    replace("        item=dict(provider=provider,url=url,requested_utc=stamp(),symbol=symbol,con_id=con_id)",
            """        if provider!=only: continue
        item=dict(provider=provider,url=url,requested_utc=stamp(),symbol=symbol,con_id=con_id)""")
    replace("            items=public_float(symbol,con_id)", """            from src.strategies.ross_momentum.observer_float_cache import lookup
            if not re.fullmatch('[A-Z][A-Z0-9]{0,8}',symbol): return
            items=[]
            for name in ('STOCKANALYSIS','FINVIZ'):
                with api.lock:
                    if api.float_results is not bucket: return
                items.append(lookup(name,symbol,con_id,lambda: public_float(symbol,con_id,name)[0]))""")
    replace("    symbol,con_id=c.symbol,c.conId", """    symbol,con_id=c.symbol,c.conId
    bucket=api.float_results""")
    replace("            with api.lock: api.float_results.extend(items)", """            with api.lock:
                if api.float_results is bucket:
                    bucket.extend(items)""")
    replace("def replay(data=None):", inspect.getsource(research_preflight)
            + "\nRESEARCH_IMPORTS={}\ndef replay(data=None):")
    replace("def replay(data=None):", "RESEARCH_PROFILE="+repr(profile)+"\ndef replay(data=None):")
    replace("def replay(data=None):", "DEPS=" + repr(deps) + "\nFOCUS_STARTS=deque()\ndef replay(data=None):")
    replace("def main():", inspect.getsource(verify_stream_sdk) + "\ndef main():")
    replace("    p.add_argument('--self-test',action='store_true')",
            "    p.add_argument('--self-test',action='store_true')\n"
            "    p.add_argument('--sdk-self-test',action='store_true')")
    replace("    replay()\n    if args.self_test:", """    if args.sdk_self_test:
        verify_stream_sdk(sdk)
        if not args.self_test: return
    replay()
    sys.path.insert(0, str(Path(__file__).resolve().parent/'FocusBars.zip'))
    # Only suppress the registry's verbose pattern traces from this worker.
    class Console:
        def write(self, value):
            if threading.current_thread().name.startswith("RossChart_"):
                return len(value)
            return sys.__stdout__.write(value)
        def __getattr__(self,name):
            return getattr(sys.__stdout__,name)
    sys.stdout=Console()
    global FocusBars, ResearchCapture
    RESEARCH_IMPORTS.update(research_preflight(RESEARCH_PROFILE))
    from src.strategies.ross_momentum.observer_enrichment import ResearchCapture, invoke
    if args.self_test:
        for lane in ('float','news'):
            invoke(RESEARCH_PROFILE,lane,[dict(symbol='XYZ',con_id=42,rank=1,issuer='XYZ Inc')],offline=True)
    from src.strategies.ross_momentum.observation_feed import FocusBars
    if args.self_test:""")
    replace("        def managedAccounts(self,accountsList):", """        def realtimeBar(self,reqId,time,open_,high,low,close,volume,wap,count):
            self.focus.bar(reqId,time,open_,high,low,close,volume,stamp())
        def managedAccounts(self,accountsList):""")
    replace("            with self.lock:\n                if reqId in self.pin_matches:",
            "            self.focus.error(reqId,code)\n            with self.lock:\n                if reqId in self.pin_matches:")
    replace("    segment=reader=display=None", "    api.focus=FocusBars(api,FOCUS_STARTS)\n    api.research=ResearchCapture(RESEARCH_PROFILE,api.epoch)\n    segment=reader=display=None")
    replace("    api.focus=FocusBars(api,FOCUS_STARTS)", """    prep_stop=threading.Event()
    api.focus=FocusBars(api,FOCUS_STARTS)""")
    replace("        streams=Streams(api)", """        streams=Streams(api)
        if not closed and (start-now()).total_seconds()>30:
            from src.strategies.ross_momentum.observer_float_cache import prepare
            from src.strategies.ross_momentum.observer_enrichment import invoke
            def prep_leaders():
                with api.lock:
                    return [(rank,c.symbol,c.conId) for rank,c in api.leaders[:50]]
            threading.Thread(target=prepare, name='RossFloatPrep', daemon=True,
                args=(prep_leaders,public_float,lambda batch: invoke(RESEARCH_PROFILE,'float',batch),
                      start.timestamp(),prep_stop)).start()""")
    replace("            if display: display.close()\n            if segment:", """            prep_stop.set()
            if display: display.close()
            if segment:""")
    replace("                    api.advance_context(", "                    api.focus.step(group,t)\n                    api.advance_context(")
    replace("        self.scans=(self.base/", """        self.focus_file=(self.base/'focus_bars.jsonl').open('x',encoding='utf-8')
        # Identify the producer separately from the compatible V5 archive schema.
        self.meta.update(collector='Market Data Collector',collector_version='6.0',
                         stream_study='V5_FOCUS_TRADES_5S')
        api.research.rotate()
        self.meta['research_imports']=dict(RESEARCH_IMPORTS)
        self.meta['research_modules']={k:RESEARCH_PROFILE[k] for k in ('float','news')}
        self.scans=(self.base/""")
    replace("""            bars=[[b['date'],int(Decimal(b['volume']))] for b in h['items']
                  if Decimal(b['volume']).is_finite() and Decimal(b['volume'])==int(Decimal(b['volume']))]
            if len(bars)!=len(h['items']): continue""",
            """            from src.strategies.ross_momentum.observer_volume import calibration_bars
            bars=calibration_bars(h['items'])""")
    # Volume is independently useful even when no ADV20 denominator is verified.
    replace("    dates=prior_sessions(ny.date())", """    from src.strategies.ross_momentum.observer_volume import whole_live_shares
    dates=prior_sessions(ny.date())""")
    replace("            if cal and out['quote_valid'] and meta['status']=='SAMPLED'",
            """            live_shares=whole_live_shares(q.get('raw_volume'))
            if live_shares is not None and cal and out['quote_valid'] and meta['status']=='SAMPLED'""")
    replace(" and Decimal(q['raw_volume'])==int(Decimal(q['raw_volume']))):",
            "):")
    replace("out.update(volume_status='TWS_CALIBRATED',calibration_id=cal['id'])",
            "out.update(volume_status='TWS_CALIBRATED',calibration_id=cal['id'],volume=live_shares)")
    replace("calibration_id=cal['id'],total_shares=int(total),volume=int(raw))",
            "total_shares=int(total))")
    replace("    scope_ids={}", """    from src.strategies.ross_momentum.observer_volume import calibration_history_valid
    scope_ids={}""")
    replace("        if h['kind']!='daily' or h['state']!='COMPLETE' or h['duration']!='35 D': continue",
            "        if not calibration_history_valid(h,meta['connection_epoch']): continue")
    # The ordinary queue retains its three-second pacing and four-request limit.
    replace("""                elif DISPLAY and self.round==2 and self.targets.get(c.conId)==c.symbol:
                    # One later daily request to allow another independent witness.
                    self.pending.append(('daily',c,rank,scan_at))
""", "")
    replace("        if not self.pending: return", """        if self.display_reader:
            from src.strategies.ross_momentum.observer_volume import prioritize_daily
            with self.lock:
                daily=[dict(r) for r in self.context.values() if r['kind']=='daily']
            prioritize_daily(leaders,self.pending,daily,self.volume_witnesses,
                             self.display_reader.snapshot(),self.volume_meta,now(),scan_at)
        if not self.pending: return""")
    replace("        self.n=0;self.counts=Counter();self.last=None;self.missed=0;self.witness={}",
            """        self.n=0;self.counts=Counter();self.last=None;self.missed=0;self.witness={}
        api.volume_witnesses=self.witness
        api.volume_meta=self.meta""")
    replace("        api.volume_meta=self.meta", """        api.volume_meta=self.meta
        api.daily_queued={}""")
    replace("""            index=next((i for i,(kind,c,_,_) in enumerate(self.pending)
                        if kind!='daily' or c.conId in self.witness_ready or elapsed>=95),None)""",
            """            from src.strategies.ross_momentum.observer_volume import next_context_index
            index=next_context_index(self.pending,self.volume_witnesses,self.witness_ready,
                                     elapsed,now(),self.daily_queued)""")
    replace("            kind,c,rank,scan=self.pending.pop(index)", """            kind,c,rank,scan=self.pending.pop(index)
            if kind=='daily':
                self.daily_queued.pop((c.symbol,c.conId),None)""")
    replace("    scope_ids={}\n    for sample in quotes:", """    scope_ids={}
    by_contract={}
    for sample in quotes:""")
    replace("        if 'symbol' in ident: scope_ids.setdefault(ident['symbol'],set()).add(ident['con_id'])",
            """        if 'symbol' in ident:
            scope_ids.setdefault(ident['symbol'],set()).add(ident['con_id'])
            by_contract.setdefault((ident['symbol'],ident['con_id']),[]).append(sample)""")
    replace("            for row in quotes:\n                q=row.get('first_complete')",
            """            for row in by_contract.get((h['symbol'],h['con_id']),()):
                q=row.get('first_complete')""")
    replace("        self.meta.update(capture_end_utc=stamp()", """        from src.strategies.ross_momentum.observer_volume import record_volume_coverage
        record_volume_coverage(self.meta,history,self.witness,api.display_reader is not None)
        self.meta.update(capture_end_utc=stamp()""")
    replace("    def tick(self,at,rows,api):", """    def flush_focus(self,api):
        for event in api.focus.drain():
            self.focus_file.write(encode(event)+chr(10))
        self.focus_file.flush()
    def tick(self,at,rows,api):
        def complete_sample(row):
            try:
                sample=snapshot(row,at,row['stream_id'])
                q=sample and sample.get('first_complete')
                if not q or not fresh_volume(sample,q): return False
                last=_aware_timestamp(q['last_received_utc'])
                return (_aware_timestamp(q['requested_utc'])<=last
                        and int(q['last_trade_epoch'])<=last.timestamp()
                        and 0<=(_aware_timestamp(q['frozen_utc'])-last).total_seconds()<=2)
            except (KeyError,TypeError,ValueError,ArithmeticError,OverflowError,OSError):
                return False
        api.focus.quotes(rows,at,complete_sample=complete_sample)
        if self.meta['phase']!='CLOSED':
            api.research.tick(api,rows,(self.end-at).total_seconds())
        self.flush_focus(api)""")
    replace("    def seal(self,api,reason,pool):", """    def seal(self,api,reason,pool):
        self.flush_focus(api)
        self.focus_file.close()
        self.meta['external_evidence']=api.research.seal()""")
    replace("        for name in ('seconds.csv','heartbeat.csv'", "        for name in ('quote_events.csv','focus_bars.jsonl','seconds.csv','heartbeat.csv'")
    replace("            if display: display.close()", "            api.research.close()\n            api.focus.close()\n            if display: display.close()")
    replace("RossObserver/5.0 public stock statistics", "MarketDataCollector/6.0 public stock statistics")
    replace("Observer already active. Stop older versions first.",
            "Client 71 is reserved. Wait for the existing collector to finish.")
    replace("Offline replay tests passed", "Market Data Collector (MDC) V6 offline replay tests passed")
    replace("    print('V5 READ ONLY.", "    print('Market Data Collector (MDC) V6 READ ONLY.")
    replace("    from src.strategies.ross_momentum.observer_volume import whole_live_shares",
            """    from src.strategies.ross_momentum.observer_volume import whole_live_shares
    from src.strategies.ross_momentum.observation_selection import fresh_last""")
    replace("            out['quote_valid']=fresh_volume(row,q)", """            out['price_valid']=bool(not row.get('broker_error') and not row.get('feed_conflict') and fresh_last(q,at))
            out['quote_valid']=fresh_volume(row,q)""")
    replace('in ("news","daily","issuer")', 'in ("news","daily","issuer","previous_close")')
    replace("        self.display_symbols=set(); self.display_reader=None", """        self.display_symbols=set(); self.display_reader=None
        self.close_cache={}; self.prep_ids=set()""")
    replace("    def advance_context(self,leaders,elapsed,scan_at):", """    def advance_context(self,leaders,elapsed,scan_at,preparing=False):""")
    replace("        if self.round<4 and elapsed>=", """        if preparing:
            if not self.pending:
                for rank,c in leaders:
                    if len(self.prep_ids)>=5: break
                    if rank is not None and 1<=rank<=5 and c.conId not in self.prep_ids:
                        self.prep_ids.add(c.conId)
                        self.pending.append(('daily',c,rank,scan_at))
                        break
        elif self.round<4 and elapsed>=""")
    replace("        if self.display_reader and len(self.display_symbols)<3:", "        if not preparing and self.display_reader and len(self.display_symbols)<3:")
    replace("        if self.display_reader:\n            from src.strategies", "        if not preparing and self.display_reader:\n            from src.strategies")
    replace("            index=next_context_index(", "            index=0 if preparing else next_context_index(")
    replace("            if kind=='daily':\n                self.daily_queued.pop", "            if kind=='daily' and not preparing:\n                self.daily_queued.pop")
    replace("            streams.step(group,t)", """            streams.step(group,t)
            # Prepare at most five ordinary daily histories in the final minute.
            # Same IBKR pacing and outstanding-request cap as during capture.
            until=(start-now()).total_seconds()
            if not closed and 20<until<=60 and now().astimezone(NY).date()==start.astimezone(NY).date():
                api.advance_context(list(group.values()),60-until,api.scan_at or stamp(),preparing=True)""")
    replace("            api.context={};api.float_results=[]", """            api.float_results=[]
            # Preserve pre-start requests and their original IDs, including in-flight callbacks.
            # A pre-start history cannot certify the timing of a later TWS comparison.
            # Keep the normal daily request when independent comparison is configured.
            if api.display_reader is None:
                api.display_symbols={r['con_id'] for r in api.context.values()
                    if r['kind']=='daily' and r['state']=='COMPLETE'
                    and not (ROOT/'TWS_comparisons'/(str(r['con_id'])+'.json')).is_file()}
            scope=(api.epoch,day.isoformat(),prior_sessions(day)[0])
            for key,record in api.close_cache.items():
                if key[:3]==scope:
                    api.context[record['request_id']]=record""")
    replace("        from src.strategies.ross_momentum.observer_volume import record_volume_coverage", """        from src.strategies.ross_momentum.observation_selection import remember_closes
        closed_at=now()
        remember_closes(api.close_cache,history,prior_sessions(date.fromisoformat(self.meta['ny_date']))[0],
                        closed_at,api.epoch)
        from src.strategies.ross_momentum.observer_volume import record_volume_coverage""")
    compile(code, APPLICATION, "exec")
    data = code.encode()
    (output / APPLICATION).write_bytes(data)
    # Exercise the actual generated collector and packaged Engine 1 in isolation.
    import subprocess
    subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("check_mdc_volume.py").resolve()),
                    str((output / APPLICATION).resolve())], check=True, timeout=30, stdin=subprocess.DEVNULL)
    launcher = shell.replace(BASE.upper().encode(), digest(data).upper().encode())
    if launcher == shell:
        raise ValueError("missing launcher digest")
    (output / LAUNCHER_NAME).write_bytes(
        prepare_launcher(launcher).replace(b"Ross_Observer_v5.py", APPLICATION.encode("ascii"))
        .replace(b"Ross P01 Observer V5", b"Market Data Collector (MDC) V6 - Ross P01")
        .replace(b"Observer file hash mismatch.", b"Collector file hash mismatch.")
        .replace(b"Observer stopped.", b"Collector stopped.")
        .replace(b"Enter skips display checks.", b"Enter skips display checks. Without a valid local comparison, volume and RVOL will remain unverified.")
        .replace(b"Stop older observers first.", b"Use only after the existing observer finishes."))


if __name__ == "__main__":
    build(Path(sys.argv[1]), Path(sys.argv[2]))
