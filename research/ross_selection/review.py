"""Post-window diagnostics. Input is recorded market data only. No account or API access."""
import csv
import gzip
import io
import math
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo
from .engine1_rvol import CumulativeHistory, stamp, evaluate
from .adv_cache import AdvCache
from .engine1_float import FloatReceipts, apply_float
from .engine1_news import News, apply_news
from .action_news import ingest
from .ross_policy import select

UTC = timezone.utc
NY = ZoneInfo("America/New_York")
FIELDS = ("line frozen_utc symbol con_id volume rvol volume_source float_band float_source "
          "yahoo_estimate catalyst_6h catalyst_12h catalyst_24h catalyst_48h catalyst_reason "
          "relevance_6h risk_hold pillar_match exclusions legacy_quote_flag quote_valid scanner_fresh "
          "original_review_ready execution_allowed").split()


def settings(day, prior, session):
    from datetime import date
    d = date.fromisoformat(day)
    dates = prior(d)
    if len(set(dates)) != 20 or len(dates) != 20:
        raise ValueError("invalid prior sessions")
    last = datetime.strptime(max(dates), "%Y%m%d").date()
    if last >= d:
        raise ValueError("incomplete daily window")
    close = session(last)[1]
    core = session(d)
    return dates, stamp(close.isoformat()), core


def phase_start(day, core, t):
    from datetime import time, date
    d = date.fromisoformat(day)
    if not core:
        return None
    start, close, end = core
    opening = datetime.combine(d, time(9, 30), NY)
    times = [stamp(v.isoformat()) for v in (start, opening, close, end)]
    if not times[0] <= t < times[-1]:
        return None
    return max(v for v in times if v <= t)


def core_facts(meta):
    data = {"receipts": meta.get("float_receipts") or [], "ext": [], "news": []}
    for batch in meta.get("external_evidence", []):
        if not batch.get("received_utc") or batch.get("execution_allowed") is True:
            continue
        if batch.get("connection_epoch", meta["connection_epoch"]) != meta["connection_epoch"]:
            continue
        for row in batch.get("rows", []):
            if not row.get("symbol") or not row.get("con_id"):
                continue
            if batch.get("lane") == "news":
                item = {k: row.get(k) for k in ("symbol","con_id","issuer","received_utc")}
                item["batch_received"] = batch["received_utc"]
                for source, key in ((batch, "batch_available"), (row, "available_utc")):
                    if "available_utc" in source:
                        item[key] = source["available_utc"]
                for name in ("headlines","ibkr_events"):
                    item[name] = [{k: h[k] for k in (
                        "received_utc","available_utc","fetched_at","published_at","published_raw","first_seen_at",
                        "article_sha256","evidence_id","headline","retained_veto","dilution_or_offering"
                    ) if k in h} for h in row.get(name) or []]
                data["news"].append(item)
            elif batch.get("lane") == "float":
                item = {k:row[k] for k in ("symbol", "con_id", "received_utc", "available_utc") if k in row}
                item.update(observations=row.get("observations") or [], batch_received=batch["received_utc"])
                if "available_utc" in batch:
                    item["batch_available"] = batch["available_utc"]
                data["ext"].append(item)
    return data


def prepare(cache, meta, context, prior, session):
    """Persist only evidence, never decisions. Original publication and receipt clocks are retained."""
    day = meta["ny_date"]
    dates, last_close, core = settings(day, prior, session)
    for record in context:
        if record.get("kind") == "daily" and record.get("state") == "COMPLETE":
            cache.record(record, dates, last_close)
    db = cache.db
    db.execute("CREATE TABLE IF NOT EXISTS selection79(day TEXT,epoch TEXT,start TEXT,body BLOB,PRIMARY KEY(day,epoch,start))")
    facts = core_facts(meta)
    origin = (day, str(meta["connection_epoch"]), meta["capture_start_utc"])
    with db:
        db.execute("INSERT OR REPLACE INTO selection79 VALUES(?,?,?,?)",
                   (*origin, gzip.compress(json.dumps(facts, separators=(',',':')).encode(), compresslevel=1)))
        older = (datetime.fromisoformat(day) - timedelta(days=8)).date().isoformat()
        db.execute("DELETE FROM selection79 WHERE day<?", (older,))
        db.execute("DELETE FROM adv20_v1 WHERE ready<?", (stamp(older+"T00:00:00+00:00"),))
    return dates, core


def _float_action_row(row):
    """An action cannot suppress a float until its event and batch are visible."""
    ready = max((row[k] for k in ("received_utc", "available_utc", "batch_received",
                                  "batch_available") if k in row), key=stamp)
    result = dict(row, received_utc=ready)
    for group in ("headlines", "ibkr_events"):
        result[group] = []
        for event in row.get(group) or ():
            clocks = [event.get("received_utc") or event.get("fetched_at") or ready]
            if "available_utc" in event:
                clocks.append(event["available_utc"])
            result[group].append(dict(event, received_utc=max(clocks, key=stamp)))
    return result


def evidence(db, day, zone, symbols):
    floats = FloatReceipts(require_receipts=True)
    news = News(zone, placement_zone=NY)
    older = (datetime.fromisoformat(day) - timedelta(days=8)).date().isoformat()
    recent = (datetime.fromisoformat(day) - timedelta(days=3)).date().isoformat()
    missing = Counter()
    for when, blob in db.execute("SELECT day,body FROM selection79 WHERE day BETWEEN ? AND ? ORDER BY day,start",
                                 (older, day)):
        data = json.loads(gzip.decompress(blob))
        for r in data["receipts"]:
            if r.get("symbol") in symbols:
                floats.add(r)
        for group in data["ext"]:
            if group["symbol"] not in symbols:
                continue
            floats.external(group)
        for row in data["news"]:
            if row["symbol"] not in symbols or not row.get("received_utc"):
                continue
            try:
                ingest(floats, {"batch":[_float_action_row(row)]})
                if when >= recent:
                    news.add(row)
            except (KeyError,ValueError,TypeError):
                missing["malformed_news"] += 1
    return floats, news, missing


def _clear_flag(value):
    """An empty collector field or an explicit false is clean. Unknown tokens block."""
    return (value is None or value is False or type(value) is int and value == 0
            or type(value) is str and value.strip().casefold() in ("", "false", "0"))


def _clean_feed(kind, conflict, error):
    return str(kind) == "1" and _clear_flag(conflict) and _clear_flag(error)


def _live_sample(q):
    return _clean_feed(q.get("market_data_type"), q.get("feed_conflict"), q.get("broker_error"))


def events(lines, epoch, symbols):
    history = CumulativeHistory()
    for line in lines:
        if b',raw_volume,' not in line and b',rt_volume,' not in line:
            continue
        r = next(csv.reader([line.decode("utf-8")]))
        if (len(r)!=12 or r[4] not in symbols or not _clean_feed(r[9], r[10], r[11])
                or not r[8] or r[2]!=str(epoch) or not r[5] or not r[3]):
            continue
        k = r[4], int(r[5]), epoch, r[3]
        try:
            if r[7]=="raw_volume":
                history.add(k,stamp(r[1]),r[8])
            elif r[7]=="rt_volume":
                event = json.loads(r[8])
                if event.get("fresh") is True and event.get("volume_raw") and event.get("market_ms"):
                    history.add_rt(k,stamp(r[1]),int(event["market_ms"])*1000,event["volume_raw"])
        except (ValueError,TypeError,InvalidOperation):
            continue
    return history


def build_index(records):
    out = {}
    for item in records:
        k = (item["symbol"], int(item["con_id"]), int(item["request_id"]))
        out[k] = item if k not in out else None
    return out


def quote_ready(q,t):
    """Check independent quote receipts and trade clock. Never infer freshness from volume."""
    try:
        b,a=float(q["bid"]),float(q["ask"])
        trade=int(q["last_trade_epoch"])*1000000
        return bool(q["state"]=="LIVE" and _live_sample(q) and
            math.isfinite(a) and 0<b<a and 0<=t-trade<=2000000 and
            trade<=stamp(q["last_trade_epoch_received_utc"])<=t and
            all(0<=t-stamp(q[k])<=1000000 for k in ("bid_received_utc","ask_received_utc")))
    except (ValueError,TypeError,KeyError,OverflowError):
        return False


def evaluate_row(line, row, phase, e, q, meta, dates, core, cache, history, floats, news):
    s, c, t = e["symbol"], int(e["con_id"]), stamp(e["frozen_utc"])
    epoch = meta["connection_epoch"]
    if (t//1000000 != stamp(row["decision_uk"])//1000000 or stamp(q["time_utc"])!=t
            or e.get("connection_epoch")!=epoch or e.get("execution_allowed") is not False):
        raise ValueError("unmatched clock or epoch")
    start = phase_start(meta["ny_date"],core,t)
    good = (_live_sample(q) and start is not None and bool(q.get("stream_id")))
    key = (s,c,epoch,str(q.get("stream_id")))
    vol,_,ratio,why = evaluate(q.get("raw_volume"),q.get("raw_volume_received_utc"),t,None,
        "VERIFIED" if e.get("volume_status")=="TWS_CALIBRATED" else e.get("volume_status"),good,
        "INVALID" if e.get("rvol_status")=="INVALID" else "NO_HISTORY",history=history,identity=key,session_start=start,
        adv_cache=cache,dates=dates)
    def field(name):
        return float(row[name]) if row.get(name) and row.get(name+"_status") in ("PASS","FAIL") else None
    confirmed = float(row["float_shares"]) if e.get("float_status")=="CORROBORATED" and row.get("float_shares") else None
    facts = dict(symbol=s,con_id=c,as_of=t/1e6,session=phase,price=field("price"),gain_pct=field("gain_pct"),
                 volume=float(vol) if vol is not None else None,rvol=float(ratio) if ratio is not None else None,
                 engine1_float=dict(cache=floats,symbol=s,con_id=c,
                     cached_float_by_source=e.get("cached_float_by_source"),confirmed=confirmed))
    facts = apply_float(facts)
    now = datetime.fromisoformat(e["frozen_utc"])
    facts = apply_news(dict(facts,engine1_news=dict(cache=news)),now)
    matched, failures = select(facts)
    current = facts["catalyst_status"]
    statuses = {6:current}
    for h in (12,24,48):
        statuses[h]=apply_news(dict(symbol=s,con_id=c,engine1_news=dict(cache=news,window_hours=h)),now)["catalyst_status"]
    held = False
    if current=="REVIEW_NEGATIVE":
        held = news.evaluate(s,c,now,6,hold=False)[0]!='RISK_REVIEW'
    fresh = bool(q.get("scanner_utc") and 0<=t-stamp(q["scanner_utc"])<=60_000_000
                 and 1<=int(q.get("rank") or 0)<=50)
    return dict(line=line, frozen_utc=e["frozen_utc"], symbol=s, con_id=c, volume=vol,
        rvol=round(ratio,8) if ratio is not None else None,volume_source=why,
        float_band=facts["float_band"],float_source=facts["float_reason"],yahoo_estimate=facts.get("yahoo_float"),
        catalyst_reason=facts["catalyst_reason"], relevance_6h=round(facts["catalyst_relevance"],8),
        risk_hold=held,pillar_match=matched,exclusions="|".join(failures),legacy_quote_flag=e.get("quote_valid") is True,quote_valid=quote_ready(q,t),
        scanner_fresh=fresh, original_review_ready=e.get("review_ready") is True,execution_allowed=False,
        **{"catalyst_"+str(h)+"h":status for h,status in statuses.items()})


def report(meta, context, quotes, selection, pillars, raw_events, path, prior, session, zone=None):
    if meta.get("execution_allowed") is not False:
        raise ValueError("collector must be read only")
    if Path(path).is_symlink():
        raise ValueError("cache symlink")
    cache = AdvCache(path)
    try:
        dates,core = prepare(cache,meta,context,prior,session)
        picks = [(i,r) for i,r in enumerate(csv.DictReader(io.StringIO(selection)),2) if r["symbol"] not in ("SPY","QQQ")]
        symbols = {r["symbol"] for _,r in picks}
        floats,news,counts = evidence(cache.db,meta["ny_date"],zone,symbols)
        history = events(raw_events,meta["connection_epoch"],symbols)
        p = build_index(json.loads(line) for line in pillars.splitlines() if line)
        q = build_index(quotes)
        stream = io.StringIO(newline="")
        writer = csv.DictWriter(stream,fieldnames=FIELDS)
        writer.writeheader()
        counts["rows"] = len(picks)
        for line,r in sorted(picks,key=lambda pair:(stamp(pair[1]["decision_uk"]),int(pair[1]["request_id"]))):
            k = r["symbol"],int(r["con_id"]),int(r["request_id"])
            try:
                item = evaluate_row(line,r,meta["phase"],p[k],q[k],meta,dates,core,cache,history,floats,news)
            except (KeyError,ValueError,TypeError,OverflowError,InvalidOperation):
                counts["unresolved_identity_or_fields"]+=1
                item = dict(line=line,symbol=k[0],con_id=k[1],exclusions="MISSING_OR_AMBIGUOUS",pillar_match=False,execution_allowed=False)
            for name in ("volume","rvol","float_band","catalyst_6h","catalyst_12h","catalyst_24h","catalyst_48h"):
                if item.get(name) in (None,"UNKNOWN"):
                    counts[name+"_unknown"]+=1
            if item.get("quote_valid"):counts["recent_unlocked_quote"]+=1
            if item.get("legacy_quote_flag") and not item.get("quote_valid"):counts["legacy_true_book_not_ready"]+=1
            if item.get("quote_valid") and not item.get("legacy_quote_flag"):counts["book_ready_legacy_false"]+=1
            if item.get("risk_hold"):counts["risk_hold"]+=1
            if item.get("pillar_match"):
                counts["pillar_match"]+=1
                if item["quote_valid"] and item["scanner_fresh"]:counts["with_quote_and_scanner"]+=1
            writer.writerow(item)
        health = dict(counts=dict(counts), execution_allowed=False, broker_clearance=False,
            raw_selection_preserved=True, volume_unit_assumption="x1 both series",
            unzoned_ibkr_time="UTC research assumption" if zone==UTC else "excluded",
            cache_scope="daily sessions, float, news; volume callbacks within this window",
            mode="POST_WINDOW_RESEARCH", unique_symbols=len(symbols))
        return {"selection79.csv":stream.getvalue(),"selection79_health.json":json.dumps(health,sort_keys=True)}
    finally:
        cache.close()
