from dataclasses import replace
import unittest
from .recorder import *
class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.p=Capture(Scope(1,2,3,4),2_100_000,2_100_000_000,15,1,SourceInterval(2_000_000,M),1_000_000,'2.15','2.16',100,100,True,True)
    def test_source_floor_ambiguous(self):
        c=replace(self.p,receipt_us=2_600_000)
        self.assertEqual(diagnose(c,deadline_us=2_500_000)['latency_evidence'],'INTERVAL_OVERLAP')
        self.assertFalse(diagnose(c,deadline_us=2_500_000)['strict_witness'])
    def test_source_interval_end_exclusive(self):
        self.assertEqual(SourceInterval(2*M,M).against(3*M,3*M),Timing.BEFORE)
    def test_receipt_before_deadline(self):
        self.assertEqual(diagnose(self.p,deadline_us=2_200_000)['latency_evidence'],'BEFORE')
    def test_source_future_never_shifted(self):
        c=replace(self.p,source=SourceInterval(3*M,M))
        self.assertFalse(diagnose(c)['atomic_source_supported'])
    def test_no_trade_or_snapshot_source_imputation(self):
        c=replace(self.p,atomic_pair=False,source=None)
        self.assertIn('NO_ATOMIC_SOURCE_CLOCK',diagnose(c)['reasons']); self.assertFalse(diagnose(c)['strict_witness'])
    def test_subscription_boundary_overlap(self):
        c=replace(self.p,request_sent_us=2_001_000)
        self.assertIn('REQUEST_BOUNDARY_INTERVAL_OVERLAP',diagnose(c)['reasons'])
    def test_locked_and_off_grid(self):
        self.assertIn('LOCKED',diagnose(replace(self.p,ask='2.15'))['reasons'])
        self.assertIn('INVALID_OR_OFF_GRID_PRICE',diagnose(replace(self.p,ask='2.155'))['reasons'])
    def test_gap_sequence_scope_independent(self):
        c=replace(self.p,receipt_us=5_100_000,monotonic_ns=5_100_000_000,callback_seq=55,paired_seq=3,source=SourceInterval(5*M,M))
        x=diagnose(c,self.p);self.assertIn('PAIR_SEQUENCE_DISCONTINUITY',x['reasons']);self.assertIn('PAIRED_RECEIPT_GAP',x['reasons']);self.assertNotIn('GLOBAL_CALLBACK_SEQUENCE_REGRESSION',x['reasons'])
        d=replace(c,scope=Scope(1,2,3,10));self.assertIn('SCOPE_CHANGE',diagnose(d,self.p)['reasons'])
    def test_wall_clock_disagreement(self):
        c=replace(self.p,receipt_us=2_600_000,monotonic_ns=2_200_000_000,callback_seq=20,paired_seq=2)
        self.assertIn('WALL_MONOTONIC_DISAGREEMENT',diagnose(c,self.p)['reasons'])
    def test_unknown_diagnostic_metadata_no_fabrication(self):
        c=replace(self.p,monotonic_ns=None,paired_seq=None)
        x=diagnose(c,deadline_us=2*M);self.assertTrue(x['strict_witness']);self.assertIn('MISSING_MONOTONIC_CLOCK',x['warnings']);self.assertIn('MISSING_PAIRED_SEQUENCE',x['warnings'])
    def test_source_precision_checked(self):
        with self.assertRaises(ValueError):SourceInterval(2_000_001,M)
if __name__=='__main__':unittest.main()
