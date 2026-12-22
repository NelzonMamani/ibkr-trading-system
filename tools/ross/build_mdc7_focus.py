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


def patch(source):
    def replace(old, new):
        nonlocal source
        if source.count(old) != 1:
            raise ValueError("unexpected collector source " + old)
        source = source.replace(old, new)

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
    api.focus=FocusBars(api,FOCUS_STARTS)""",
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
    replace("collector_version='7.0',", "collector_version='7.0',collector_build='7.2-focus',")
    replace("Market Data Collector (MDC) V7 READ ONLY.", "Market Data Collector (MDC) V7.2 READ ONLY.")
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
            "observer_volume",
            "observation_callbacks",
        ):
            name = PREFIX + module + ".py"
            if name in source.namelist() or not focus:
                replacements[name] = ROOT / name
        if focus:
            replacements[PREFIX + "focus_bidask.py"] = ROOT / (PREFIX + "focus_bidask.py")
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
    files[launcher], count = re.subn(
        b"expectedHash = '[0-9A-Fa-f]{64}'",
        b"expectedHash = '" + sha256(files[app]).hexdigest().upper().encode() + b"'",
        files[launcher],
    )
    if count != 1:
        raise ValueError("launcher mismatch")
    files[launcher] = files[launcher].replace(b"V7 - Ross", b"V7.2 - Ross")
    files["READ_ME_FIRST.txt"] += (
        b"\r\nV7.2 records focus_clock_counts in metadata, labels actual segment starts and retries connection failures after 5/10/20/30 seconds. It adds optional paced BidAsk for up to five focus contracts during PRE/RTH/AH. Subscription errors leave primary collection active. Never run alongside another collector. No orders.\r\n"
    )
    destination.mkdir(exist_ok=False)
    for name, content in files.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


if __name__ == "__main__":
    build(Path(sys.argv[1]), Path(sys.argv[2]))
