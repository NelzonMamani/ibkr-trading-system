from unittest import TestCase
from dataclasses import replace
from research.ross_entry.partial_runner import Book
from research.ross_entry.risk_normalized_runner import (
    assess, initialize, observe, ContinuationPlan, SECOND
)

class TestRiskNormalizedRunner(TestCase):
    def setUp(self):
        self.history=[Book((100+i)*SECOND,(100+i)*SECOND,'A',1,1,260+i//2,263+i//2,600,1000)for i in range(31)]
        self.args=dict(decision_us=130*SECOND, shares=5, paid_cents=262,
                       stop_cents=257, liquidation_net=3000, existing_exit_reason='EXTEND_DEADLINE')
    def plan(self,history=None,**kwargs):
        return assess(self.history if history is None else history,**(self.args|kwargs))
    def test_odd_half_and_observed_risk_distance(self):
        p=self.plan();self.assertIsNotNone(p)
        self.assertEqual((p.first_quantity,p.runner_quantity,p.trail_cents),(3,2,15))
        self.assertFalse(p.allows_order)
    def test_ignores_unsafe_reasons_or_one_share(self):
        self.assertIsNone(self.plan(existing_exit_reason='STOP'))
        self.assertIsNone(self.plan(shares=1))
    def test_economic_room(self):
        self.assertIsNone(self.plan(liquidation_net=999))
        self.assertIsNone(self.plan(paid_cents=270))
    def test_future_receipt_never_in_prefix(self):
        self.assertIsNone(self.plan(self.history+[replace(self.history[-1],received_us=131*SECOND)]))
    def test_already_seen_micro_lock_recovered(self):
        t=110*SECOND+10_000
        original=self.history[10]
        mid=replace(original,received_us=t,source_us=t,bid_cents=original.ask_cents,valid=False)
        successor=replace(original,received_us=t+1_000,source_us=t+1_000)
        rows=self.history[:11]+[mid,successor]+self.history[11:]
        self.assertIsNotNone(self.plan(rows))
        self.assertIsNone(self.plan(rows[:12]+[replace(successor,received_us=t+11_000)]+rows[13:]))
    def test_gap_or_stream_reset(self):
        self.assertIsNone(self.plan(self.history[:10]+self.history[13:]))
        self.assertIsNone(self.plan(self.history[:-1]+[replace(self.history[-1],subscription=2)]))
    def test_locked_current_never_admitted(self):
        x=self.history[-1];self.assertIsNone(self.plan(self.history[:-1]+[replace(x,ask_cents=x.bid_cents)]))
    def test_ask_pressure(self):
        x=self.history[-1];self.assertIsNone(self.plan(self.history[:-1]+[replace(x,bid_size=100,ask_size=1000)]))
    def test_floor_includes_actual_first_sale_costs(self):
        p=self.plan();s=initialize(p,actual_first_sale_us=p.decision_us+SECOND,actual_first_bid=276,
                                   total_net_for_runner_bid=lambda b:b-264)
        self.assertEqual(s.floor_cents,265);self.assertFalse(s.allows_order)
        self.assertIsNone(initialize(p,actual_first_sale_us=p.decision_us+SECOND,actual_first_bid=260,
                                     total_net_for_runner_bid=lambda b:b-264))
    def test_cannot_initialize_before_fill_delay(self):
        p=self.plan();self.assertIsNone(initialize(p,actual_first_sale_us=p.decision_us+10,actual_first_bid=276,
                                                   total_net_for_runner_bid=lambda b:b-264))
    def test_ratcheting_never_lowers_floor(self):
        p=self.plan();s=initialize(p,actual_first_sale_us=131*SECOND,actual_first_bid=276,
                                   total_net_for_runner_bid=lambda b:b-264)
        book=replace(self.history[-1],received_us=132*SECOND,source_us=132*SECOND,bid_cents=290,ask_cents=291)
        result,new=observe(p,s,book)
        self.assertEqual((result,new.floor_cents),('HOLD',275))
        result,after=observe(p,new,replace(book,received_us=133*SECOND,source_us=133*SECOND,bid_cents=280,ask_cents=281))
        self.assertEqual((result,after.floor_cents),('HOLD',275))
        result,_=observe(p,new,replace(book,received_us=133*SECOND,source_us=133*SECOND,bid_cents=275,ask_cents=276))
        self.assertEqual(result,'EXIT_FLOOR')
    def test_timeout_depth_and_unknown(self):
        p=self.plan();s=initialize(p,actual_first_sale_us=131*SECOND,actual_first_bid=276,
                                   total_net_for_runner_bid=lambda b:b-264)
        book=replace(self.history[-1],received_us=281*SECOND,source_us=281*SECOND,bid_cents=280,ask_cents=281)
        self.assertEqual(observe(p,s,book)[0],'EXIT_TIME')
        self.assertEqual(observe(p,s,replace(book,bid_size=1))[0],'EXIT_DEPTH')
        self.assertEqual(observe(p,s,replace(book,ask_cents=280))[0],'UNKNOWN')
    def test_no_permission_override(self):
        with self.assertRaises(TypeError):ContinuationPlan(3,2,262,257,130*SECOND,15,allows_order=True)
