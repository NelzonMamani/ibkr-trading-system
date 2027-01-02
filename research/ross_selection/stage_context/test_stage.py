import unittest
from .stage import Candle, MINUTE, SECOND, features, complete_rollup, causal_anchored_vwap

S = 5*SECOND

def c(t, delay=0, vol=10, notion=20, price=2):
    return Candle(t,t+delay,S,price,price+.02,price-.01,price+.01,vol,notion)


class StageTests(unittest.TestCase):
    def test_candle_not_complete_until_last_receipt(self):
        rows=[c(i*S) for i in range(1,12)]+[c(12*S,1)]
        self.assertEqual(complete_rollup(rows,MINUTE,MINUTE),[])
        self.assertEqual(len(complete_rollup(rows,MINUTE,MINUTE+1)),1)

    def test_missing_bar(self):
        rows=[c(i*S) for i in range(1,13) if i!=6]
        self.assertEqual(complete_rollup(rows,MINUTE,MINUTE),[])
        self.assertIsNone(causal_anchored_vwap(rows,MINUTE,0,S))

    def test_vwap_exact_not_ohlc(self):
        rows=[c(i*S,vol=10,notion=20) for i in range(1,13)]
        self.assertEqual(causal_anchored_vwap(rows,MINUTE,0,S),2)
        self.assertEqual(causal_anchored_vwap(rows+[c(13*S,notion=99999)],MINUTE,0,S),2)

    def test_mid_session_no_vwap(self):
        rows=[c(i*S) for i in range(4,13)]
        self.assertIsNone(causal_anchored_vwap(rows,MINUTE,0,S))

    def test_revision_only_after_availability(self):
        rows=[c(i*S) for i in range(1,13)]
        rows.append(c(12*S,delay=10,notion=140))
        self.assertEqual(causal_anchored_vwap(rows,MINUTE,0,S),2)
        self.assertEqual(causal_anchored_vwap(rows,MINUTE+10,0,S),3)

    def test_unavailable_volume_never_imputed(self):
        rows=[c(i*S) for i in range(1,12)] + [c(12*S,vol=None,notion=None)]
        self.assertEqual(len(complete_rollup(rows,MINUTE,MINUTE)),1)
        self.assertIsNone(causal_anchored_vwap(rows,MINUTE,0,S))

    def test_future_candles_cannot_affect_features(self):
        rows=[c(i*S,price=2+i/1000) for i in range(1,37)]
        future=c(37*S,price=99)
        times=(3*MINUTE, 2.05,2.06,0,10*MINUTE,S,.01)
        self.assertDictEqual(features(rows,*times),features(rows+[future],*times))
        self.assertEqual(features(rows,*times)["one_minute_count"],3)

    def test_gap_cannot_be_covered_as_session_high(self):
        rows=[c(i*S) for i in range(1,37) if i!=2]
        f=features(rows,3*MINUTE,2,2.01,0,10*MINUTE,S,.01)
        self.assertFalse(f["observed_session_high_complete"])
        self.assertIsNone(f["vwap_distance_bps"])
        self.assertEqual(f["one_minute_count"],2)

if __name__=="__main__":
    unittest.main()
