from dataclasses import replace
from unittest import TestCase, main
from research.ross_entry.early_watch import Observation, assess

class Tests(TestCase):
    def setUp(self):
        self.kw=dict(now_us=100_000_000,opening_reference_cents=187,avg_daily_volume=25000,float_shares=500000,bid_cents=395,ask_cents=397,prior_bid_high_cents=390,quote_received_us=100_000_000,quote_source_us=99_900_000,quote_stream=7,scanner_fresh=True,recent=Observation(99_500_000,99_000_000,7,900000),ten_seconds_ago=Observation(89_500_000,89_000_000,7,750000),forty_seconds_ago=Observation(59_500_000,59_000_000,7,550000))
    def test_attention_never_permits_order(self):
        a=assess(**self.kw);self.assertTrue(a.active);self.assertFalse(a.allows_order);self.assertAlmostEqual(a.rate_ratio,2.25)
    def test_equal_rates_with_unequal_cutoff_lags(self):
        self.kw.update(forty_seconds_ago=Observation(60_000_000,60_000_000,7,500000),
                       ten_seconds_ago=Observation(80_000_000,80_000_000,7,600000),
                       recent=Observation(100_000_000,100_000_000,7,700000))
        result=assess(**self.kw)
        self.assertFalse(result.active)
        self.assertEqual(result.rate_ratio,1.0)

    def test_source_elapsed_not_receipt_elapsed(self):
        self.kw.update(forty_seconds_ago=Observation(60_000_000,60_000_000,7,500000),
                       ten_seconds_ago=Observation(90_000_000,88_000_000,7,640000),
                       recent=Observation(100_000_000,100_000_000,7,700000))
        result=assess(**self.kw)
        self.assertFalse(result.active)
        self.assertAlmostEqual(result.rate_ratio,1.0)

    def test_source_clock_tie_fails_closed(self):
        self.kw.update(ten_seconds_ago=Observation(90_000_000,90_000_000,7,750000),
                       recent=Observation(91_000_000,90_000_000,7,900000))
        result=assess(**self.kw)
        self.assertFalse(result.active)
        self.assertEqual(result.reason,'RESET_OR_NO_COMPARISON')

    def test_future_receipt(self):
        a=self.kw['recent'];self.kw['recent']=replace(a,receipt_us=101_000_000);self.assertFalse(assess(**self.kw).active)
    def test_reset(self):
        self.kw['recent']=replace(self.kw['recent'],cumulative_shares=5000);self.assertFalse(assess(**self.kw).active)
    def test_stream_change(self):
        self.kw['recent']=replace(self.kw['recent'],stream_id=8);self.assertFalse(assess(**self.kw).active)
    def test_no_float(self):
        self.kw['float_shares']=0;self.assertFalse(assess(**self.kw).active)
    def test_width(self):
        self.kw['ask_cents']=400;self.assertFalse(assess(**self.kw).active)
    def test_rvol(self):
        self.kw['avg_daily_volume']=1_000_000;self.assertFalse(assess(**self.kw).active)
    def test_no_bid_break(self):
        self.kw['prior_bid_high_cents']=395;self.assertFalse(assess(**self.kw).active)
    def test_stale_quote(self):
        self.kw['quote_received_us']-=600_000;self.assertFalse(assess(**self.kw).active)
    def test_low_volume_rate(self):
        self.kw['recent']=replace(self.kw['recent'],cumulative_shares=760000);self.assertFalse(assess(**self.kw).active)
    def test_nan_volume(self):
        self.kw['avg_daily_volume']=float('nan');self.assertFalse(assess(**self.kw).active)
    def test_invalid_threshold(self):
        self.kw['minimum_ratio']=float('nan');self.assertFalse(assess(**self.kw).active)
    def test_no_order_override(self):
        from research.ross_entry.early_watch import Attention
        with self.assertRaises(TypeError): Attention(True, 'TEST', allows_order=True)
if __name__=='__main__': main()
