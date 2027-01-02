"""Synthetic interruption, recovery and causal evidence tests."""
import unittest
import csv
import io
import json
from datetime import datetime, UTC
from zipfile import ZipFile
from research.ross_entry.observer import _channels
from dataclasses import replace
from research.ross_entry.momentum_recovery import evidence, most_recent_reset, attention_candidate, M


def quote(t,bid,ask,valid=True,stream=7,sub=11,source=None):
    return [t*M,(source if source is not None else t)*M,stream,sub,bid,ask,100,100,valid,True]


def trade(t,volume,stream=7):
    return [t*M,t*M,stream,350,100,volume,True,True]


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.quotes=[quote(100,340,342),quote(105,340,340,False)]+[quote(t, 340+t-110,343+t-110)for t in range(110,127)]
        self.quotes[-1][5]=self.quotes[-1][4]+2
        self.trades=[trade(t,10000+(t-110)*100)for t in range(110,127)]
    def assess(self):return evidence(self.quotes,self.trades,now_us=126*M)
    def test_recovery(self):
        x=self.assess();self.assertIsNotNone(x);self.assertEqual(x.reset_us,110*M);self.assertEqual(x.recent_rise,5);self.assertEqual(x.volume_rate_ratio,1);self.assertFalse(x.allows_order)
    def test_unequal_sampling_intervals(self):
        self.trades=[trade(118,10800),trade(120,11000),trade(126,11200)]
        x=self.assess()
        self.assertIsNotNone(x)
        self.assertAlmostEqual(x.volume_rate_ratio,1/3)
        self.assertFalse(attention_candidate(replace(x,recent_rise=8)))

    def test_source_elapsed_not_receipt_elapsed(self):
        self.trades=[trade(118,10000),trade(122,10400),trade(126,11000)]
        self.trades[1][1]=120*M
        x=self.assess()
        self.assertIsNotNone(x)
        self.assertAlmostEqual(x.volume_rate_ratio,0.5)
        self.assertFalse(attention_candidate(replace(x,recent_rise=8)))

    def test_duplicate_source_snapshot(self):
        self.trades=[trade(118,10000),trade(122,10400),trade(124,11000)]
        # Receipt cutoff freshness allows latest record at t=124, but
        # its source is identical to the preceding snapshot.
        self.trades[2][1]=122*M
        self.assertIsNone(self.assess())

    def test_profile_rejects_wide_spread(self):
        x=self.assess();good=replace(x,recent_rise=8)
        self.assertTrue(attention_candidate(good));self.assertFalse(attention_candidate(replace(good,ask=good.bid+4)))
        self.assertFalse(attention_candidate(None));self.assertFalse(good.allows_order)
    def test_after_cutoff_is_ignored(self):
        x=self.assess();self.quotes.append(quote(127,100,102));self.trades.append(trade(127,2000));self.assertEqual(x,self.assess())
    def test_no_interruption(self):
        self.quotes=self.quotes[2:];self.assertIsNone(self.assess())
    def test_no_current_book(self):
        self.quotes.pop();self.assertIsNone(self.assess())
    def test_locked_book(self):
        self.quotes[-1][5]=self.quotes[-1][4];self.assertIsNone(self.assess())
    def test_counter_reset(self):
        self.trades[-3][5]=100;self.assertIsNone(self.assess())
    def test_zero_counter_reset(self):
        self.trades[-3][5]=0
        self.assertIsNone(self.assess())

    def test_invalid_counter_in_raw_interval(self):
        self.trades[-3][7]=False
        self.assertIsNone(self.assess())

    def test_invalid_latest_counter_after_selected_snapshot(self):
        self.trades[-1][5]=0
        self.assertIsNone(self.assess())

    def test_zero_counter_before_comparison_is_ignored(self):
        x=self.assess()
        self.trades[0][5]=0
        self.assertEqual(x,self.assess())

    def test_normalized_float_counters(self):
        old=self.assess()
        for row in self.trades:
            row[5]=float(row[5])
        result=self.assess()
        self.assertEqual(old,result)
        self.assertIs(type(result.cumulative_shares),int)
        self.assertIs(type(result.recent_volume),int)

    def test_invalid_numeric_counters_fail_closed(self):
        old=self.trades[-3][5]
        for value in (1.5, float('nan'), float('inf'), True, 0.0, -1.0, 2**53*1.0):
            with self.subTest(value=value):
                self.trades[-3][5]=value
                self.assertIsNone(self.assess())
        self.trades[-3][5]=old
        self.assertIsNotNone(self.assess())

    def normalized_recordings(self, *, fault=None, retain=False):
        def stamp(t):
            return datetime.fromtimestamp(t/M, UTC).isoformat()
        rows=[]
        for q in self.quotes:
            body=dict(epoch=1,stream=q[2],symbol='SYN',con_id=10,second=q[1]//M,
                      sent=stamp(M),received=stamp(q[0]),bid=q[4]/100,ask=q[5]/100,
                      bid_size=q[6],ask_size=q[7],id=q[3])
            rows.append((q[0],q[2],'paired_book',body))
        for t,mt,stream,price,size,total,single,valid in self.trades:
            fresh=True
            if t==124*M:
                if fault=='zero':
                    total=0
                if fault=='stale':
                    fresh=False
            rows.append((t,stream,'rt_volume',dict(fresh=fresh,market_ms=mt//1000,
                         price=price/100,size_raw=size,volume_raw=total,single=single)))
        if fault=='replay':
            at,stream,field,body=next(row for row in rows if row[0]==118*M and row[2]=='rt_volume')
            rows.append((119*M+M//2,stream,field,body))
        rows.sort(key=lambda row:row[0])
        tape=io.StringIO()
        writer=csv.writer(tape)
        writer.writerow("sequence received_utc connection_epoch stream_id symbol con_id requested_utc field value market_data_type feed_conflict broker_error".split())
        for i,(t,stream,field,body) in enumerate(rows,1):
            writer.writerow([i,stamp(t),1,stream,'SYN',10,stamp(M),field,json.dumps(body),1,'',''])
        meta=dict(connection_epoch=1,quote_events=len(rows),quote_events_dropped=0)
        z=io.BytesIO()
        with ZipFile(z,'w') as output:
            output.writestr('focus_bars.jsonl','')
            output.writestr('quote_events.csv',tape.getvalue())
        with ZipFile(z) as archive:
            channels,_=_channels(archive,meta,{('SYN',10)},M,127*M,retain_counter_faults=retain)
        return channels['SYN',10]

    def test_observer_compatible_counter_types(self):
        q,_,tr=self.normalized_recordings(retain=True)
        self.assertTrue(all(type(x[5]) is float for x in tr))
        self.assertEqual(self.assess(),evidence(q,tr,now_us=126*M))

    def test_observer_recovery_opt_in_preserves_faults(self):
        for fault in ('zero','stale','replay'):
            with self.subTest(fault=fault):
                q,_,tr=self.normalized_recordings(fault=fault,retain=False)
                self.assertIsNotNone(evidence(q,tr,now_us=126*M))
                q,_,tr=self.normalized_recordings(fault=fault,retain=True)
                self.assertIsNone(evidence(q,tr,now_us=126*M))

    def test_wrong_trade_stream(self):
        self.trades[-4][2]=9;self.assertIsNone(self.assess())
    def test_replaced_subscription(self):
        self.quotes[-1][3]=12;self.assertIsNone(self.assess())
    def test_no_volume_comparison(self):
        self.trades=[self.trades[-1]];self.assertIsNone(self.assess())
    def test_ambiguous_snapshot(self):
        self.quotes.insert(-1,self.quotes[-1].copy());self.assertIsNone(self.assess())
    def test_older_books_not_a_reset(self):
        self.assertIsNone(most_recent_reset([quote(100,340,342)]))
    def test_out_of_order(self):
        self.quotes[-4],self.quotes[-3]=self.quotes[-3],self.quotes[-4];self.assertIsNone(self.assess())

if __name__=='__main__':unittest.main()
