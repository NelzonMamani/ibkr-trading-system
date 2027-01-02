import unittest
try:
    from .ignition import TapeWindow,M,valid_print,coherent,compare_book,book_valid
except ImportError:
    from ignition import TapeWindow,M,valid_print,coherent,compare_book,book_valid
from copy import deepcopy

def quote(u,b=100,a=101,bs=1200,az=1000,valid=True,s=1,sub=3):
    return [u,u//M*M,s,sub,b,a,bs,az,valid,True]

def trade(u,p,c,sz=100,s=1,ok=True):
    return [u+20000,u,s,p,sz,c,True,ok]

class IgnitionTests(unittest.TestCase):
    def setUp(self):
        self.q=[quote(10*M),quote(10*M+100000),quote(10*M+200000,101,102),quote(10*M+300000,101,102)]
        self.tr=[trade(10*M+50000,100,1000),trade(10*M+150000,101,1100),trade(10*M+350000,102,1200)]
    def test_internal_consistent_impulse(self):
        p=TapeWindow(self.q,self.tr).pulse(2,500000)
        self.assertIsNotNone(p)
        self.assertTrue(p['quote_lift'])
        self.assertTrue(p['touch'])
        self.assertEqual(p['ask_touch_size'],200)
        self.assertEqual(p['volume_delta'],200)
        self.assertLess(p['last_receipt'],p['decision'])
        self.assertLess(p['quote_anchor_receipt'],p['first_market'])
    def test_contaminated_trade_break(self):
        for ix,field,v in [(1,5,1020),(2,2,99),(2,7,False),(2,4,0),(1,1,10*M+400000)]:
            tr=deepcopy(self.tr);tr[ix][field]=v
            self.assertIsNone(TapeWindow(self.q,tr).pulse(2,500000))
    def test_equal_source_time_does_not_imply_lift(self):
        tr=deepcopy(self.tr);tr[1][1]=tr[2][1]=10*M+120000
        self.assertIsNone(TapeWindow(self.q,tr).pulse(2,500000))
    def test_future_prefix_invariant(self):
        p=TapeWindow(self.q,self.tr).pulse(2,500000)
        tq=self.q+[quote(10*M+800000,50,51)]
        tt=self.tr+[trade(10*M+900000,50,1300)]
        self.assertEqual(TapeWindow(tq,tt).pulse(2,500000),p)
    def test_quote_break_and_recovery_remain_explicit(self):
        q=deepcopy(self.q);q.insert(2,quote(10*M+180000,100,100,valid=False))
        p=TapeWindow(q,self.tr).pulse(2,500000)
        self.assertTrue(p['touch'])
        self.assertFalse(p['quote_lift'])
        q[-1][3]=9
        self.assertFalse(TapeWindow(q,self.tr).pulse(2,500000)['touch'])
    def test_trade_anchor_is_strictly_earlier(self):
        q=[quote(10*M,100,101),quote(10*M+50000,101,102)]
        m=compare_book(q,[x[0] for x in q],self.tr[0]);self.assertEqual(m.index,0)
        self.assertEqual(m.side,'bid_touch')
    def test_ambiguous_book_receipt(self):
        q=deepcopy(self.q);q.insert(1,quote(10*M))
        self.assertFalse(book_valid(q,0));self.assertFalse(book_valid(q,1))
    def test_chronological_coherence(self):
        self.assertTrue(coherent(*self.tr[:2]))
        self.assertFalse(coherent(self.tr[1],self.tr[0]))
        self.assertTrue(valid_print(self.tr[-1]))

if __name__=='__main__':unittest.main()
