"""Offline-only checks for MDC 7.9."""
from types import SimpleNamespace as NS
from pathlib import Path
import tempfile,unittest,sys,json
from collections import Counter
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from research.ross_selection import sessions as collector
from research.ross_selection.review import quote_ready, settings, phase_start, prepare, evidence, stamp, AdvCache
from research.ross_selection.activity import review
from research.ross_selection.rotation import alternative, choose_daily, remember
from research.ross_selection.engine1_news import News,ownership_event,apply_news
from datetime import datetime,timezone,timedelta
from zoneinfo import ZoneInfo
from research.ross_selection.engine1_rvol import evaluate, CumulativeHistory

class Review(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.t=stamp('2026-12-29T16:00:00+00:00')
        self.day='2026-12-29'
        self.dates, self.last, self.core=settings(self.day,collector.prior_sessions,collector.session)
    def test_book_separate_from_volume(self):
        t='2026-12-29T16:00:00+00:00'
        q=dict(bid=1,ask=1.01,market_data_type=1,last_trade_epoch=self.t//1000000,state="LIVE",
               last_trade_epoch_received_utc=t,bid_received_utc=t,ask_received_utc=t)
        self.assertTrue(quote_ready(q,self.t))
        for key,value in (('ask',1),('market_data_type',3),('feed_conflict',True),
                          ('bid_received_utc','2026-12-29T15:59:58+00:00'),
                          ('ask_received_utc','2026-12-29T16:00:00.001+00:00')):
            self.assertFalse(quote_ready(dict(q,**{key:value}),self.t))
    def test_history(self):
        p=self.root/'test.sqlite'
        cache=AdvCache(p)
        ts='2026-12-29T15:00:00+00:00'
        record=dict(kind='daily',symbol='SYN',con_id=42,requested_utc=ts,ended_utc=ts,
            state='COMPLETE',what='TRADES',use_rth=1,bar_size='1 day',
            items=[dict(volume='100',date=d,received_utc=ts) for d in self.dates])
        self.assertTrue(cache.record(record,self.dates,self.last))
        self.assertFalse(cache.record(dict(record,items=record['items'][:-1]),self.dates,self.last))
        cache.close()
        cache=AdvCache(p)
        self.addCleanup(cache.close)
        self.assertEqual(cache.lookup('SYN',42,self.dates,self.t)[1],100)
        self.assertIsNone(cache.lookup('SYN',43,self.dates,self.t))
        self.assertIsNone(cache.lookup('SYN',42,self.dates,stamp(ts)-1))
        api=NS(epoch=123)
        remember(api,self.day,[record],collector.prior_sessions,collector.session)
        self.assertIn(('SYN',42),api.hist79_seen)
        api.epoch=124
        remember(api,self.day,[],collector.prior_sessions,collector.session)
        self.assertFalse(api.hist79_seen)
    def test_volume_is_scoped(self):
        history=CumulativeHistory()
        at='2026-12-29T15:59:45+00:00'
        key=('SYN',42,1,'10')
        history.add(key,stamp(at),500)
        def run(k):
            return evaluate('500',at,self.t,(self.t,100),'STALE_OR_INVALID',True,
                history=history,identity=k,session_start=phase_start(self.day,self.core,self.t))[2]
        self.assertEqual(run(key),5)
        self.assertIsNone(run(('SYN',42,2,'10')))
    def test_rotation(self):
        old=NS(symbol='OLD',conId=4)
        new=NS(symbol='NEW',conId=6)
        api=NS(epoch=111,display_reader=None,display_symbols=set(),prepared_ids={4},
            hist79_scope=(111,self.day,tuple(self.dates)),hist79_seen={('OLD',4)},hist79_heat=Counter({('NEW',6):3}),
            volume_meta=dict(ny_date=self.day),targets={4:'OLD'},hist79_tried=set(),context={},pending=[])
        ts='2026-12-29T15:00:00+00:00'
        folder=self.root/'comparisons'
        def run(rank=7):
            return alternative(api,old,7,[(7,old),(rank,new)],ts,folder,ts)
        self.assertEqual(run(8),(8,new))
        self.assertIsNone(run(4))
        api.pending=[('daily',new,8,ts)]
        self.assertIsNone(run(8))
        api.pending=[]
        folder.mkdir()
        self.assertIsNone(run(8))
    def test_exact_five_bars(self):
        t=self.t//1000000
        def event(i):
            return dict(kind='TRADES_5S',symbol='SYN',con_id=42,connection_epoch=1,request_id=71,
                 start=t+i*5,execution_allowed=False,ohlc=[1,1.15,.99,1.14] if i==9 else [1,1.01,.99,1],
                 volume=40 if i==9 else 10,received_utc=datetime.fromtimestamp(t+(i+1)*5+.2,timezone.utc).isoformat())
        a=[event(i) for i in range(10)]
        def hits(b):
            data=review(1,map(json.dumps,b),[])
            return len(data['expansion79.csv'].splitlines())-1
        self.assertEqual(hits(a),1)
        self.assertFalse(hits(a[1:]))
        self.assertFalse(hits(a[:4]+a[5:]))
        self.assertFalse(hits([dict(row,volume=0) if i<2 else row for i,row in enumerate(a)]))
        self.assertFalse(hits([*a[:-1],dict(a[-1],request_id=82)]))
        self.assertFalse(hits([*a[:-1],dict(a[-1],received_utc=datetime.fromtimestamp(t+53,timezone.utc).isoformat())]))

class Selection(unittest.TestCase):
 def setUp(self):
  self.old=('ALPHA',9);self.new=('BRAVO',8);self.used=('CHARLIE',7)
  self.ranks={self.old:8,self.new:32,self.used:9,('TOP',2):4,('SPY',15):12}
  self.heat=Counter({k:1000 if k!=self.new else 1 for k in self.ranks})
 def choose(self,rank=8,known=None,reserved=None):
  return choose_daily(self.old,rank,self.ranks,self.heat,{self.old} if known is None else known,
       {self.used} if reserved is None else reserved,calibration_reserved=False)
 def test_deny_unconfirmed(self):
  self.assertIsNone(choose_daily(self.old,8,self.ranks,self.heat,{self.old},{self.used}))
 def test_first_request_and_top_five(self):
  self.assertIsNone(self.choose(known=set()))
  for r in (1,5,51,None):self.assertIsNone(self.choose(rank=r))
 def test_uncovered_and_ranked(self):
  self.assertEqual(self.choose(),self.new)
  self.assertEqual(self.choose(reserved=set()),self.used)
 def test_cold_and_reserved(self):
  self.assertIsNone(self.choose(reserved={self.new,self.used}))
  self.heat.clear()
  self.assertIsNone(self.choose())
 def test_contract_identity(self):
  self.assertIsNone(self.choose(known={('ALPHA',92)}))
  self.assertEqual(self.choose(known={self.old,('BRAVO',92)}),self.new)

NY=ZoneInfo('America/New_York')
start=datetime(2026,12,29,13,30,tzinfo=timezone.utc)

def row(title,at=start,received=None):
    ready=(received or at).isoformat()
    return dict(symbol='TST',con_id=42,issuer='Sample Networks Inc-A',
        batch_received=ready,received_utc=ready,ibkr_events=[dict(headline=title,
        article_sha256='example',published_raw=at.isoformat(),received_utc=ready)])

class NewsTests(unittest.TestCase):
    def setUp(self):
        self.base=News()
        self.shadow=News(ownership=True,placement_zone=NY)
        self.wire=row('Sample Networks announces $5 million private placement')
        for n in self.base,self.shadow:n.add(self.wire)
    def test_expiry(self):
        for hours in (6,12):
            t=start+timedelta(hours=hours,microseconds=1)
            self.assertNotEqual(self.base.evaluate('TST',42,t,hours)[0],'RISK_REVIEW')
            self.assertEqual(self.shadow.evaluate('TST',42,t,hours)[0],'RISK_REVIEW')
        # 00:01 UTC is still 19:01 New York on the preceding calendar day.
        self.assertEqual(self.shadow.evaluate('TST',42,start+timedelta(hours=10,minutes=31))[0],'RISK_REVIEW')
        self.assertNotEqual(self.shadow.evaluate('TST',42,start+timedelta(hours=15,minutes=30))[0],'RISK_REVIEW')
    def test_identity(self):
        t=start+timedelta(hours=7)
        for s,c in [('OTH',42),('TST',99)]:
            self.assertEqual(self.shadow.evaluate(s,c,t)[0],'NO_RESULT')
        self.assertEqual(self.shadow.evaluate('TST',42,start-timedelta(microseconds=1))[0],'NO_RESULT')
        other=News(placement_zone=NY)
        other.add(row('Other Laboratories announces private placement via Sample Networks'))
        self.assertNotEqual(other.evaluate('TST',42,t)[0],'RISK_REVIEW')
    def test_late_receipt(self):
        n=News(placement_zone=NY)
        n.add(dict(self.wire,batch_received=(start+timedelta(hours=9)).isoformat()))
        self.assertEqual(n.evaluate('TST',42,start+timedelta(hours=7))[0],'NO_RESULT')
        self.assertEqual(n.evaluate('TST',42,start+timedelta(hours=9))[0],'RISK_REVIEW')
    def test_no_extension_for_positive(self):
        n=News(placement_zone=NY)
        positive=row('Sample Networks launches a new platform')
        n.add(positive)
        self.assertEqual(n.evaluate('TST',42,start)[0],'LEAD')
        self.assertEqual(n.evaluate('TST',42,start+timedelta(hours=7))[0],'EXPIRED_OR_UNTIMED')
        self.shadow.add(row('Sample Networks launches a new platform',start+timedelta(hours=7)))
        r=apply_news(dict(symbol='TST',con_id=42,engine1_news=dict(cache=self.shadow)),start+timedelta(hours=7))
        self.assertIs(r['catalyst'],False)
        self.assertEqual(r['catalyst_status'],'REVIEW_NEGATIVE')
        self.assertEqual(r['catalyst_relevance'],0)
    def test_later_veto_has_its_own_receipt_clock(self):
        title = "Sample Networks launches a new platform"
        at = start + timedelta(minutes=1)
        lead = row(title)
        before = at - timedelta(microseconds=1)
        for flag in ("retained_veto", "dilution_or_offering"):
            risk = row(title.upper() + ".", received=at)
            risk["ibkr_events"][0][flag] = True
            for batch in ((lead, risk, lead), (risk, lead, risk)):
                n = News()
                for event in batch:
                    n.add(event)
                self.assertEqual(n.decision("TST", 42, before), ("LEAD", ["example"]))
                self.assertEqual(n.evaluate("TST", 42, at), ("RISK_REVIEW", ["example"], 0.))
                self.assertEqual(n.decision("TST", 42, at + timedelta(minutes=2))[0], "RISK_REVIEW")
                self.assertEqual(n.decision("TST", 42, start + timedelta(hours=7))[0], "EXPIRED_OR_UNTIMED")

    def test_repeat_without_veto_and_unrelated_risk_stay_separate(self):
        title = "Sample Networks launches a new platform"
        at = start + timedelta(minutes=1)
        n = News()
        n.add(row(title))
        duplicate = row(title, received=at)
        duplicate["ibkr_events"][0]["retained_veto"] = False
        n.add(duplicate)
        other = row(title, received=at)
        other["ibkr_events"][0]["retained_veto"] = True
        n.add(dict(other, con_id=43))
        self.assertEqual(n.decision("TST", 42, at), ("LEAD", ["example"]))
        self.assertEqual(n.decision("TST", 43, at), ("RISK_REVIEW", ["example"]))

    def test_optional_availability_clocks(self):
        title = "Sample Networks launches a new platform"
        visible = start + timedelta(minutes=2)
        for level, field in (("row", "available_utc"), ("row", "batch_available"),
                             ("event", "available_utc")):
            for value in (visible.isoformat(), None, "bad", "2026-12-29T14:00:00",
                          (start - timedelta(seconds=1)).isoformat()):
                item = row(title)
                target = item if level == "row" else item["ibkr_events"][0]
                target[field] = value
                n = News()
                n.add(item)
                self.assertNotEqual(n.decision("TST", 42, visible - timedelta(microseconds=1))[0], "LEAD")
                self.assertEqual(n.decision("TST", 42, visible)[0] == "LEAD", value == visible.isoformat())
        risk = row(title, received=start + timedelta(seconds=30))
        risk["ibkr_events"][0].update(retained_veto=True, available_utc=visible.isoformat())
        risk["batch_available"] = (visible + timedelta(seconds=1)).isoformat()
        n = News()
        n.add(risk)
        n.add(row(title))
        self.assertEqual(n.decision("TST", 42, visible)[0], "LEAD")
        self.assertEqual(n.decision("TST", 42, visible + timedelta(seconds=1))[0], "RISK_REVIEW")

    def test_ownership(self):
        issuer='Sample Networks Inc-A'
        def event(title):return ownership_event('TST',issuer,title)
        self.assertEqual(event('Chmn Smith Buys 15,400 Of Sample Networks Inc >TST'),'INSIDER_BUY')
        self.assertEqual(event('Capital LLC, Affiliates Report Stake In Sample Networks >TST'),'STAKE_DISCLOSURE')
        for title in ['CEO Doe Sells 8,000 Of Sample Networks >TST','CEO Jane Buys 8,000 Of Other Networks >TST',
                      'CEO Jane Buys 8,000 Of Sample Networks >WRONG','CEO Jane Buys 8,000 Of Sample Networks',
                      'CEO Jane Buys 0 Of Sample Networks >TST','Unrelated morning report >TST',
                      'Someone claims stake in Sample Networks >TST']:
            self.assertIsNone(event(title))
    def test_provisional_only(self):
        n=News(ownership=True)
        n.add(row('Dir Taylor Buys 120 Of Sample Networks Inc >TST'))
        self.assertEqual(apply_news(dict(symbol='TST',con_id=42,engine1_news=dict(cache=n)),start)['catalyst_status'],'PROVISIONAL')
        self.assertEqual(n.evaluate('TST',42,start+timedelta(hours=7))[0],'EXPIRED_OR_UNTIMED')



class FloatAvailability(unittest.TestCase):
    def setUp(self):
        from research.ross_selection.engine1_float import FloatReceipts
        self.cache = FloatReceipts()
        self.received = "2026-12-29T14:00:00+00:00"
        self.available = "2026-12-29T16:00:00+00:00"
        self.cut = stamp(self.available)
        self.source = dict(symbol="TEST", con_id=42, shares=10_000_000, provider="FINVIZ",
                           received_utc=self.received, available_utc=self.available, cached=True)

    def resolve(self, at, **kwargs):
        return self.cache.resolve("TEST", 42, at, **kwargs)

    def test_cached_and_summary_cannot_anticipate_receipt(self):
        self.cache.add(self.source)
        early = dict(cached={"FINVIZ":10_000_000}, confirmed=10_000_000)
        self.assertEqual(self.resolve(self.cut - 1, **early), ("UNKNOWN", "NO_SOURCE"))
        self.assertEqual(self.resolve(self.cut), ("STANDARD", "SINGLE"))

    def test_earlier_observation_survives_delayed_update(self):
        self.cache.add(self.source)
        self.cache.add(dict(self.source, shares=30_000_000,
                            received_utc="2026-12-29T13:00:00+00:00",
                            available_utc=self.received))
        self.assertEqual(self.resolve(self.cut - 1), ("FLEXIBLE", "SINGLE"))
        self.assertEqual(self.resolve(self.cut), ("STANDARD", "SINGLE"))

    def test_bad_availability_ignored(self):
        for value in ("2026-12-29T12:00:00+00:00", "2026-12-29T16:00:00", "", "bad", None):
            self.cache.add(dict(self.source, available_utc=value))
        self.assertEqual(self.resolve(self.cut), ("UNKNOWN", "NO_SOURCE"))

    def test_prior_uses_original_day_and_never_resets_age(self):
        self.cache.add(dict(self.source, received_utc="2026-12-22T14:00:00+00:00"))
        self.assertEqual(self.resolve(self.cut - 1)[0], "UNKNOWN")
        self.assertEqual(self.resolve(self.cut), ("STANDARD", "PRIOR_SINGLE"))
        self.assertEqual(self.resolve(self.cut + 86_400_000_000)[0], "UNKNOWN")

    def test_equal_time_conflict_with_repeated_duplicate(self):
        self.cache.add(dict(self.source, available_utc=self.received))
        for _ in range(2):
            self.cache.add(dict(self.source, shares=20_000_000))
        self.assertEqual(self.resolve(self.cut - 1), ("STANDARD", "SINGLE"))
        self.assertEqual(self.resolve(self.cut), ("UNKNOWN", "RECEIPT_CONFLICT"))
        self.assertEqual(self.resolve(self.cut + 86_400_000_000)[1], "RECEIPT_CONFLICT")

    def test_same_day_action_even_if_cache_becomes_visible_later(self):
        self.cache.add(self.source)
        self.cache.add(dict(self.source, provider="STOCKANALYSIS"))
        self.cache.action("TEST", 42, self.cut - 1)
        self.assertEqual(self.resolve(self.cut), ("UNKNOWN", "ACTION_REVIEW"))

    def test_external_batch_uses_latest_clock_and_original_age(self):
        yahoo = dict(self.source, provider="YAHOO", scope="SYMBOL_ONLY", status="OK",
                     received_utc="2026-12-22T14:00:00+00:00")
        self.cache.external(dict(symbol="TEST", con_id=42, observations=[yahoo],
                                 batch_received="2026-12-29T17:00:00+00:00"))
        self.assertEqual(self.resolve(self.cut)[0], "UNKNOWN")
        self.assertEqual(self.resolve(self.cut + 3_600_000_000)[0], "STANDARD")
        self.assertEqual(self.resolve(self.cut + 86_400_000_000)[0], "UNKNOWN")

    def test_persistent_evidence_reloads_earliest_real_batch_and_later_action(self):
        cache = AdvCache(":memory:")
        self.addCleanup(cache.close)
        yahoo = dict(self.source, provider="YAHOO", status="OK", scope="SYMBOL_ONLY")
        row = dict(symbol="TEST", con_id=42, observations=[yahoo])
        delay = "2026-12-29T17:00:00+00:00"
        action = "2026-12-29T19:00:00+00:00"
        batches = [
            dict(lane="float", rows=[row], received_utc="2026-12-29T18:00:00+00:00"),
            dict(lane="float", rows=[row], received_utc=self.available, available_utc=delay),
            dict(lane="news", received_utc=delay, rows=[
                dict(symbol="TEST", con_id=42, received_utc=delay, headlines=[
                    dict(headline="Stock split", received_utc=delay, available_utc=action)])])]
        meta = dict(ny_date="2026-12-29", capture_start_utc=self.received,
                    connection_epoch=12, external_evidence=batches)
        prepare(cache, meta, [], collector.prior_sessions, collector.session)
        self.cache, _, _ = evidence(cache.db, meta["ny_date"], None, {"TEST"})
        self.assertEqual(self.resolve(stamp(delay)-1, cached={"FINVIZ":1_000_000})[0], "UNKNOWN")
        self.assertEqual(self.resolve(stamp(delay)), ("STANDARD", "YAHOO_SINGLE"))
        self.assertEqual(self.resolve(stamp(action)-1)[0], "STANDARD")
        self.assertEqual(self.resolve(stamp(action))[0], "UNKNOWN")


class Incremental(unittest.TestCase):
    def setUp(self):
        import zipfile
        self.zip = zipfile.ZipFile
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "MarketData"
        self.state = Path(self.temp.name) / "Private"
        self.date = "20261229"
        self.day = self.root / self.date
        self.day.mkdir(parents=True)
        self.since = datetime(2026, 12, 29, 16, tzinfo=timezone.utc)

    def source(self, n=0, suffix=".zip", **changes):
        start = self.since + timedelta(minutes=15*n)
        meta = dict(client_id=71, execution_allowed=False, connection_epoch=123,
                    capture_start_utc=start.isoformat(), ny_date="2026-12-29",
                    capture_end_utc=(start + timedelta(minutes=15)).isoformat(),
                    phase="RTH", recorded_seconds=890, private_text="private-test-string")
        meta.update(changes)
        path = self.day / f"{self.date}_{start:%H%M}_UK_MDC7_fake{suffix}"
        with self.zip(path, "w") as archive:
            for name, value in {
                    "metadata.json": json.dumps(meta), "history.json": "[]",
                    "engine1_selection.csv": "symbol,con_id,request_id,decision_uk\n",
                    "p01_evidence.jsonl": "", "seconds.csv": "", "quote_events.csv": "",
                    "focus_bars.jsonl": "", "private-note": "private-test-string"}.items():
                archive.writestr(name, value)
        return path

    def poll(self, **opts):
        from research.ross_selection.incremental import collect
        return collect(self.state, self.since, root=self.root, **opts)

    def test_isolated_results_and_restart(self):
        self.source(-1)
        original = self.source(0)
        dup = original.with_name(original.stem + "_copy.zip")
        dup.write_bytes(original.read_bytes())
        self.source(1)
        self.source(2, ".partial")
        self.source(3, ".writing")
        expected = {"selection79.csv", "selection79_health.json", "expansion79.csv",
                    "expansion79_health.json", "coverage.json"}
        for n in range(2):
            reports = self.poll(limit=1)
            self.assertEqual({name.split("/")[-1] for name in reports}, expected)
            self.assertEqual(len(reports), 5)
            self.assertTrue(all(name.startswith("mdc/20261229T16") for name in reports))
            self.assertNotIn(b"private-test-string", b"".join(reports.values()))
        self.assertEqual(self.poll(), {})
        self.assertEqual(original.read_bytes(), dup.read_bytes())

    def test_reject_input(self):
        self.source(0, execution_allowed=True)
        self.source(1, client_id=73)
        self.source(2, capture_end_utc="2026-12-29T16:30:00")
        self.source(3).write_bytes(b"malformed")
        output = self.poll(limit=10)
        self.assertEqual(len(output), 4)
        self.assertTrue(all(name.startswith("mdc/skipped_") for name in output))
        self.assertTrue(all(json.loads(v)["execution_allowed"] is False for v in output.values()))
        self.assertFalse(self.poll())

    def test_overnight_coverage(self):
        self.source(0, phase="ON_PROBE", overnight_venue_verified=True)
        self.since += timedelta(seconds=5)
        output = self.poll()
        self.assertEqual(len(output), 1)
        status = json.loads(next(iter(output.values())))
        self.assertEqual(status["mode"], "RAW_ONLY")
        self.assertIs(status["overnight_venue_verified"], False)
        self.assertIs(status["overlaps_run_start"], True)
        self.assertEqual(status["recorded_seconds"], 890)
        self.assertNotIn("private_text", status)

    def test_unaware_start(self):
        self.since = self.since.replace(tzinfo=None)
        with self.assertRaises(ValueError):
            self.poll()

    def test_export_filter(self):
        from research.ross_selection.incremental import _check_csv
        for symbol in ("=1+1", "@test", "+4", "a b", "ABC  D", "ABC DD", "ABC D ", "ABC 1", "ABC =",
                       "ABCD\tU", "ABC +", "DU1234.A", "SYMBOL/FILE", "DU" + "0" * 6):
            with self.assertRaises(ValueError):
                _check_csv(f"symbol,con_id,execution_allowed\n{symbol},42,False\n")
        _check_csv("symbol,con_id,execution_allowed\nTEST,42,False\nTEST U,43,False\n")
        with self.assertRaises(ValueError):
            _check_csv("symbol,con_id,note,execution_allowed\nTEST U,43,ABC D,False\n")


if __name__=="__main__":unittest.main()
