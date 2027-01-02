import unittest
from .mdc_adapter import *
class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.scope=Scope(1,22,3,4);self.r=MdcPairRecorder()
        self.r.bind(self.scope,symbol="AB",request_sent_us=9*M)
    def obs(self,second=10,receipt=10_500_000,mono=500_000_000,seq=1,**kwargs):
        a=dict(scope=self.scope,symbol="AB",source_second=second,clock=CallbackClock(receipt,mono,1000),callback_seq=seq,
               bid="1.20",ask="1.21",bid_size="100",ask_size="300",market_data_live=True,deadline_us=10*M)
        a.update(kwargs);return self.r.observe(**a)
    def test_explicit_live_confirmed(self):
        x=self.obs();self.assertTrue(x["diagnostic"]["strict_witness"]);self.assertEqual(x["capture"]["paired_seq"],1)
        self.assertFalse(x["raw"]["execution_allowed"]);self.assertEqual(x["capture"]["source"]["precision_us"],M)
    def test_read_only(self):
        with self.assertRaises(ValueError):MdcPairRecorder(execution_allowed=True)
    def test_lock_counted_before_legacy_filter(self):
        x=self.obs(ask="1.20");self.assertIn("LOCKED",x["diagnostic"]["reasons"])
        y=self.obs(receipt=10_600_000,mono=600_000_000,seq=5)
        self.assertEqual(y["capture"]["paired_seq"],2);self.assertTrue(y["diagnostic"]["strict_witness"])
    def test_real_callback_gap(self):
        self.obs();x=self.obs(second=13,receipt=13_600_000,mono=3_600_000_000,seq=2)
        self.assertIn("PAIRED_RECEIPT_GAP",x["diagnostic"]["reasons"])
    def test_sequence_omission(self):
        self.obs();x=self.obs(receipt=10_600_000,mono=600_000_000,seq=5,paired_seq=3)
        self.assertIn("PAIR_SEQUENCE_DISCONTINUITY",x["diagnostic"]["reasons"])
    def test_source_interval_no_fill(self):
        x=self.obs(deadline_us=10_250_000);self.assertEqual(x["diagnostic"]["latency_evidence"],"INTERVAL_OVERLAP")
        self.assertFalse(x["diagnostic"]["strict_witness"])
    def test_raw_fractional_sizes(self):
        x=self.obs(ask_size="12.5");self.assertEqual(x["raw"]["raw_ask_size"],"12.5");self.assertIn("INVALID_SIZE",x["diagnostic"]["reasons"])
    def test_no_fake_source(self):
        self.assertIn("NO_ATOMIC_SOURCE_CLOCK",self.obs(second=None)["diagnostic"]["reasons"])
    def test_unknown_scope_and_rebind(self):
        self.r.unbind(self.scope);x=self.obs();self.assertIn("UNKNOWN_OR_MISMATCHED_SUBSCRIPTION",x["diagnostic"]["reasons"])
        self.assertNotIn("capture",x)
        with self.assertRaises(ValueError):self.r.bind(self.scope,symbol="AB",request_sent_us=11*M)
    def test_clock_sample(self):
        it=iter((1000,1200))
        c=CallbackClock.sample(wall=lambda:10_000_123,mono=lambda:next(it))
        self.assertEqual(c,CallbackClock(10_000,1100,200))
    def test_clock_uncertainty(self):
        x=self.obs(clock=CallbackClock(10_500_000,500_000_000,1_000_001))
        self.assertIn("LOCAL_CLOCK_SAMPLE_UNCERTAIN",x["diagnostic"]["reasons"])
    def test_rejected_raw_attributes(self):
        x=self.obs(bid_past_low=True);self.assertIn("DISQUALIFIED_BOOK_ATTRIBUTE",x["diagnostic"]["reasons"])
        self.assertTrue(x["raw"]["bid_past_low"])
    def test_wrong_symbol_no_timing(self):
        x=self.obs(symbol="XX");self.assertFalse(x["diagnostic"]["atomic_source_supported"])
if __name__=="__main__":unittest.main()
