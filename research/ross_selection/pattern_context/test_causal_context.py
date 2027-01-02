import unittest
from .causal_context import TradeHalf,CausalTradeContext,SECOND

T=1000
def row(i,*,volume=100,p=2.0,phase='RTH',delay=100_000):
    start=T+5*i
    return TradeHalf(start,(start+5)*SECOND+delay,p,p+.02,p-.01,p+.01,volume,phase)

class ContextTests(unittest.TestCase):
    def test_future_or_stale_context_blocked(self):
        c=CausalTradeContext();r=row(0);self.assertTrue(c.push(r))
        self.assertIsNone(c.features(r.received-1,r.end))
        self.assertIsNone(c.features(r.received,r.end-5*SECOND))
        self.assertIsNone(c.features(r.end+10*SECOND,r.end))
        self.assertIsNotNone(c.features(r.received,r.end))

    def test_known_slots_and_idle_volume(self):
        c=CausalTradeContext()
        for i in range(12): c.push(row(i,volume=0 if i==11 else 100))
        f=c.features(c.last.received,c.last.end)
        self.assertEqual(f['covered_slots'],12)
        self.assertEqual(f['volume_10'],100)
        self.assertEqual(f['volume_ratio_10_to_50'],.5)
        self.assertTrue(f['last_slot_idle'])
        self.assertIsNone(f['volume_120'])

    def test_gap_and_phase_reset(self):
        c=CausalTradeContext()
        for i in range(12):c.push(row(i))
        c.push(row(13))
        self.assertEqual(c.features(c.last.received,c.last.end)['covered_slots'],1)
        c.push(row(14,phase='AH'))
        self.assertEqual(c.features(c.last.received,c.last.end)['covered_slots'],1)

    def test_duplicate_and_revision(self):
        c=CausalTradeContext();r=row(0)
        self.assertTrue(c.push(r));self.assertFalse(c.push(r))
        self.assertFalse(c.conflict)
        self.assertFalse(c.push(row(0,p=2.1,delay=200_000)))
        self.assertTrue(c.conflict)
        self.assertIsNone(c.features(r.received,r.end))

    def test_predefined_high_excludes_current_bar(self):
        c=CausalTradeContext()
        for i in range(10):c.push(row(i,p=2.))
        c.push(row(10,p=2.04));c.push(row(11,p=2.05))
        f=c.features(c.last.received,c.last.end)
        self.assertGreater(f['prior_high_distance_bps'],0)
        self.assertGreater(f['return_bps_60'],0)

    def test_bad_receipt_and_price(self):
        c=CausalTradeContext()
        self.assertFalse(c.push(row(0,delay=-1)))
        self.assertFalse(c.push(row(0,p=-1)))
        self.assertFalse(c.push(row(0,volume=-5)))
        self.assertTrue(c.push(row(1)))
        self.assertFalse(c.push(row(2,delay=10*SECOND)))

if __name__=='__main__':unittest.main()
