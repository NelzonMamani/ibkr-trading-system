import unittest
try:
    from .runway import assess,assess_at_paid,break_even_bid,criteria
except ImportError:
    from runway import assess,assess_at_paid,break_even_bid,criteria
def fee(n,p):return min(n*p,10000)
def net(n,p,s):return (s-p)*100*n-fee(n,p)-fee(n,s)
def adverse(p,e):return max(1,(p+999)//1000)+e
class RunwayTest(unittest.TestCase):
    def test_minimal_hurdle_including_fee_and_slippage(self):
        for n in (1,5,10,90,400):
            for p in (105,300,995,1000,1001,1900):
                for extra in (0,2):
                    b=break_even_bid(n,p,extra,1,net,adverse)
                    self.assertGreaterEqual(net(n,p,max(1,b-adverse(b,extra))),1)
                    self.assertLess(net(n,p,max(1,b-1-adverse(b-1,extra))),1)
    def test_historical_room_is_not_future_input(self):
        p=assess(10,301,295,299,0,net,adverse,fee)
        self.assertFalse(criteria(p,None,0,net,adverse))
        self.assertFalse(criteria(p,p.minimum_profit_bid-1,0,net,adverse))
        self.assertTrue(criteria(p,p.minimum_profit_bid,0,net,adverse))
    def test_stress_increases_hurdle(self):
        a=assess(40,301,295,299,0,net,adverse,fee)
        b=assess(40,303,295,299,2,net,adverse,fee)
        self.assertGreater(b.minimum_profit_bid,a.minimum_profit_bid)
    def test_cap_is_distinct_from_reserve_only_for_strict_route(self):
        reserve=assess(10,301,295,299,2,net,adverse,fee)
        cap=assess_at_paid(10,301,295,299,2,net,adverse,fee)
        self.assertEqual(cap.paid,301)
        self.assertGreater(reserve.minimum_profit_bid,cap.minimum_profit_bid)
        self.assertLess(cap.loss_at_stop,reserve.loss_at_stop)
    def test_invalid(self):
        with self.assertRaises(ValueError):assess(10,299,299,299,0,net,adverse,fee)
        with self.assertRaises(ValueError):break_even_bid(0,301,0,1,net,adverse)
