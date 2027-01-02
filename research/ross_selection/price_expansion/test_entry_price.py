import unittest
from typing import NamedTuple
from types import SimpleNamespace
try:
    from .entry_price import EntryPolicy,first_witness
except ImportError:
    from entry_price import EntryPolicy,first_witness
class Q(NamedTuple):
    receipt:int;market:int;bid:int;ask:int;ask_size:int=100;valid:bool=True;scope:int=1
def q(t,b,a,market=None,size=100,valid=True,scope=1):
    return Q(t,t if market is None else market,b,a,size,valid,scope)
def plan(stop=95,cap=102,n=5,extra=0):
    return SimpleNamespace(stop=stop,cap=cap,n=n,extra=extra)
def invoke(path,p=None,policy=None,clock='strict',qualifies=lambda t:True):
    return first_witness(path,1_000_000,p or plan(),policy or EntryPolicy(),
       clock=clock,eligible=lambda q,t:q.valid and q.receipt<t,
       linked=lambda a,b:b.valid and 0<b.receipt-a.receipt<=2_000_000 and a.scope==b.scope,
       same_session=lambda a,b:True,adverse=lambda price,extra:1+extra,qualifies=qualifies)
class Tests(unittest.TestCase):
    def test_limit_does_not_assume_bid_touch(self):
        z=[q(999_000,100,101),q(1_500_000,99,101),q(1_600_000,99,100)]
        a=invoke(z,policy=EntryPolicy(1));self.assertEqual(a.index,2);self.assertEqual(a.paid,101)
    def test_two_clocks_and_size(self):
        z=[q(999_000,100,101),q(1_500_000,99,100,market=1_000_000),
           q(1_600_000,99,100,size=4),q(2_000_000,99,100)]
        self.assertEqual(invoke(z,policy=EntryPolicy(1)).index,3)
        self.assertEqual(invoke(z,policy=EntryPolicy(1),clock='receipt').index,1)
    def test_broken_and_stop(self):
        for x,why in [(q(1_100_000,95,96),'stop_before_fill'),(q(1_100_000,99,100,valid=False),'broken_book'),
                      (q(1_100_000,99,100,scope=2),'broken_book')]:
            self.assertEqual(invoke([q(999_000,100,101),x,q(1_650_000,98,99)]).status,why)
    def test_retest_new_clock_not_origin(self):
        z=[q(999_000,100,101),q(1_100_000,98,99),q(1_200_000,99,100),
           q(1_350_000,99,100),q(1_500_000,99,100),q(1_850_001,99,100)]
        a=invoke(z,policy=EntryPolicy(1,3_000_000,'retest'))
        self.assertEqual(a.decision_us,1_350_001);self.assertEqual(a.index,5)
        self.assertEqual(invoke(z,policy=EntryPolicy(1,3_000_000,'retest'),qualifies=lambda t:False).status,'end_of_evidence')
    def test_timeout_and_cap(self):
        z=[q(999_000,100,101),q(1_500_000,100,101),q(2_000_000,99,100)]
        self.assertEqual(invoke(z,policy=EntryPolicy(1,700_000)).status,'timeout')
        self.assertEqual(invoke(z,p=plan(cap=100),policy=EntryPolicy(1)).status,'end_of_evidence')
    def test_future_prefix_invariant(self):
        z=[q(999_000,100,101),q(1_500_000,99,100)]
        self.assertEqual(invoke(z,policy=EntryPolicy(1)),invoke(z+[q(1_600_000,98,99)],policy=EntryPolicy(1)))

    def test_same_receipt_is_not_prior_evidence(self):
        a=first_witness([q(1_000_000,100,101),q(1_500_000,99,100)],1_000_000,
            plan(),EntryPolicy(1),eligible=lambda q,t:True,linked=lambda a,b:True,
            same_session=lambda a,b:True,adverse=lambda p,e:1)
        self.assertEqual(a.status,'invalid_decision')
    def test_retest_requires_fresh_qualified_decision(self):
        z=[q(999_000,100,101),q(1_100_000,98,99),q(1_200_000,99,100),
           q(1_350_000,99,100),q(1_850_001,99,100)]
        a=first_witness(z,1_000_000,plan(),EntryPolicy(1,3_000_000,'retest'),
            eligible=lambda q,t:q.receipt<1_100_000,linked=lambda a,b:True,
            same_session=lambda a,b:True,adverse=lambda p,e:1,qualifies=lambda t:True)
        self.assertEqual(a.status,'end_of_evidence')
