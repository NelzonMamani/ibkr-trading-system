from dataclasses import replace
from unittest import TestCase
from research.ross_entry.partial_runner import Book,assess,protected_floor,PartialPlan

class TestPartial(TestCase):
    def setUp(self):
        self.books=[Book(100_000_000+i*1_000_000,100_000_000+i*1_000_000,'A',1,1,440+i//2,441+i//2,500,300)for i in range(21)]
        self.k=dict(shares=7,paid_cents=420,stop_cents=410,cost_floor_bid_cents=431,existing_exit_reason='EXTEND_TIME')
    def plan(self):
        return assess(self.books,**self.k)
    def test_integer_sizing_and_no_permission(self):
        p=self.plan();self.assertIsNotNone(p);self.assertFalse(p.allows_order)
        self.assertEqual((p.first_quantity,p.runner_quantity),(4,3));self.assertEqual(p.protected_stop_cents,410)
    def test_no_partial_one_share(self):
        self.assertIsNone(assess(self.books,**(self.k|dict(shares=1))))
    def test_stop_not_vetoed(self):
        self.assertIsNone(assess(self.books,**(self.k|dict(existing_exit_reason='STOP'))))
    def test_stale_and_gap(self):
        for rows in (self.books[:10]+self.books[13:], self.books[:-1]+[replace(self.books[-1],source_us=self.books[-1].source_us-3_000_000)]):
            self.assertIsNone(assess(rows,**self.k))
    def test_subscription_change(self):
        self.assertIsNone(assess(self.books[:-1]+[replace(self.books[-1],subscription=7)],**self.k))
    def test_locked_book(self):
        x=self.books[-1];self.assertIsNone(assess(self.books[:-1]+[replace(x,ask_cents=x.bid_cents)],**self.k))
    def test_invalid_cost_floor(self):
        self.assertIsNone(assess(self.books,**(self.k|dict(cost_floor_bid_cents=449))))
    def test_protected_floor(self):
        p=self.plan();self.assertEqual(protected_floor(p,paid_cents=420,actual_first_bid=451,total_net_for_runner_bid=lambda b:b-423),424)
        self.assertEqual(protected_floor(p,paid_cents=420,actual_first_bid=451,total_net_for_runner_bid=lambda b:b-411),420)
    def test_conservative_floor_when_no_positive_net(self):
        self.assertIsNone(protected_floor(self.plan(),paid_cents=420,actual_first_bid=451,total_net_for_runner_bid=lambda b:-1))
    def test_abstain_if_paid_floor_above_first_sale(self):
        self.assertIsNone(protected_floor(self.plan(),paid_cents=420,actual_first_bid=419,total_net_for_runner_bid=lambda b:1))
    def test_no_permission_override(self):
        with self.assertRaises(TypeError):PartialPlan(3,2,410,100_000_000,allows_order=True)
