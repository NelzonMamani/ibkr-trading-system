import unittest
from .normalized import bar_row, print_vwap, STEP
from .stage import complete_rollup, MINUTE

class NormalizedTests(unittest.TestCase):
    def test_missing_open_and_wap_not_claimed(self):
        b=bar_row([STEP,STEP+1,50,8,200,210,190],STEP+2)
        self.assertEqual(b.o,200)
        self.assertIsNone(b.trades_notional)
        self.assertFalse(b.trade_evidence())
        self.assertIsNone(bar_row([STEP,STEP+1,50,8,200,210,190],STEP+1))

    def test_zero_volume_stub_does_not_inflate_high(self):
        bars=[bar_row([i*STEP,i*STEP,10,8,200,210,190],MINUTE+1) for i in range(1,13)]
        bars[0]=bar_row([STEP,STEP,0,8,990,999,989],MINUTE+1)
        self.assertEqual(complete_rollup(bars,MINUTE,MINUTE+1)[0].h,210)
        self.assertEqual(complete_rollup(bars,MINUTE,MINUTE+1)[0].o,200)

    def test_print_future_and_duplicate(self):
        w=100
        rows=[[t,t-1,1,px,10,cum,True,True] for t,px,cum in [(5,200,10),(50,220,20),(98,240,30)]]
        rows.append(rows[2])
        rows.append([100,99,1,900,10,40,True,True])
        v,c,n=print_vwap(rows,[z[0] for z in rows],100,1,w)
        self.assertEqual((v,c,n),(220,1,3))

    def test_incoherent_prints_or_low_coverage_fail(self):
        rows=[[t,t-1,1,200,10,cum,True,True] for t,cum in [(5,10),(50,200),(98,300)]]
        self.assertIsNone(print_vwap(rows,[z[0] for z in rows],100,1,100)[0])
        rows=[[t,t-1,1,200,10,cum,True,True] for t,cum in [(80,10),(90,20),(98,30)]]
        self.assertIsNone(print_vwap(rows,[z[0] for z in rows],100,1,100)[0])

if __name__=='__main__':unittest.main()
