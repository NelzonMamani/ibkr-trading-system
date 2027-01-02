import unittest
from .premarket_rail import PremarketRail
M=1_000_000
START=600*M
STEP=5*M
END=START+3*STEP
def price(t,start,receipt,high=2.,low=1.):
    return t.add(start,receipt,100,opening=1.5,high=high,low=low,close=1.8)
class PremarketTests(unittest.TestCase):
    def setUp(self):self.t=PremarketRail(START,END,STEP)
    def test_late_coverage_and_no_backdating(self):
        price(self.t,START,START+STEP+1)
        price(self.t,START+STEP,START+2*STEP+1,high=3.)
        self.t.add(START+2*STEP,END+2*M,0)
        p=self.t.snapshot(END+M)
        self.assertFalse(p.coverage_complete);self.assertEqual(p.status,'PROVISIONAL')
        self.assertEqual(p.missing_completed,1)
        self.assertFalse(self.t.snapshot(END+2*M).coverage_complete)
        q=self.t.snapshot(END+2*M+1)
        self.assertEqual((q.status,q.observed_high,q.observed_low,q.traded_bars),('COMPLETE',3.,1.,2))
        self.assertEqual(q.knowledge_at_us,END+2*M)
    def test_missing_mid_session_and_partial(self):
        price(self.t,START,START+STEP+1)
        self.assertEqual(self.t.snapshot(START+STEP+2).expected_completed,1)
        price(self.t,START+2*STEP,END+1)
        p=self.t.snapshot(END+2)
        self.assertEqual((p.status,p.missing_completed),('PROVISIONAL',1))
    def test_idle_prices_do_not_define_rail(self):
        self.t.add(START,START+STEP+1,0,high=999,low=.001)
        price(self.t,START+STEP,START+2*STEP+1)
        self.assertEqual((self.t.snapshot(START+2*STEP+2).observed_high,self.t.snapshot(START+2*STEP+2).observed_low),(2.,1.))
    def test_all_idle_coverage_is_no_trade_range(self):
        for n in range(3):self.t.add(START+n*STEP,START+(n+1)*STEP+1,0)
        p=self.t.snapshot(END+2)
        self.assertTrue(p.coverage_complete);self.assertEqual(p.status,'COMPLETE_NO_TRADES')
        self.assertIsNone(p.observed_high)
    def test_nonconflicting_duplicate(self):
        self.assertEqual(price(self.t,START,START+STEP+1),'ACCEPTED')
        self.assertEqual(price(self.t,START,START+STEP+2),'DUPLICATE')
        p=self.t.snapshot(START+STEP+3)
        self.assertEqual(p.covered_completed,1)
        self.assertEqual(p.knowledge_at_us,START+STEP+1)
    def test_conflict_only_from_receipt(self):
        price(self.t,START,START+STEP+1)
        self.assertEqual(price(self.t,START,END+1,high=4.),'CONFLICT')
        self.assertEqual(self.t.snapshot(END).observed_high,2.)
        x=self.t.snapshot(END+2)
        self.assertEqual(x.status,'CONFLICT');self.assertEqual(x.conflicting_completed,1)
        self.assertFalse(x.coverage_complete);self.assertIsNone(x.observed_high)
    def test_reject_future_and_misalignment(self):
        with self.assertRaises(ValueError):price(self.t,START,START+STEP-1)
        with self.assertRaises(ValueError):price(self.t,START+1,END)
        with self.assertRaises(ValueError):price(self.t,END,END+STEP)
    def test_reject_out_of_order_receipt_and_invalid_price(self):
        price(self.t,START,END+1)
        with self.assertRaises(ValueError):price(self.t,START+STEP,END)
        with self.assertRaises(ValueError):price(self.t,START+STEP,END+2,low=2.5)
    def test_minute_bar(self):
        x=PremarketRail(START,START+60*M,60*M)
        price(x,START,START+60*M)
        self.assertFalse(x.snapshot(START+60*M).coverage_complete)
        self.assertTrue(x.snapshot(START+60*M+1).coverage_complete)
if __name__=='__main__':unittest.main()
