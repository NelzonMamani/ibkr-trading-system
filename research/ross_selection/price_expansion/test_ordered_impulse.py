import unittest
try:
    from .ordered_impulse import Window
except ImportError:
    from ordered_impulse import Window

def bar(i,c,h,l,v=50,rid=1):return (i*5000000,i*5000000+10000,v,rid,c,h,l)
def fixture():
    return [bar(1,100,101,99),bar(2,105,106,104),bar(3,110,111,109),bar(4,120,121,119),
            bar(5,116,117,114,10),bar(6,111,112,110,10),bar(7,113,114,112,100)]
class StructureTests(unittest.TestCase):
    def test_ordered(self):
        w=Window()
        for b in fixture():self.assertTrue(w.push(b))
        s=w.shape(4,3);self.assertIsNotNone(s);self.assertEqual(s.base_cents,99);self.assertEqual(s.peak_cents,121)
        self.assertAlmostEqual(s.retrace,.5)
        self.assertLess(s.peak_end,s.trough_end)
    def test_reset_on_gap_or_scope(self):
        for x in [bar(9,120,121,119),bar(8,120,121,119,rid=5)]:
            w=Window()
            for b in fixture():w.push(b)
            w.push(x);self.assertIsNone(w.shape(4,3))
    def test_no_lookahead_or_untraded_last(self):
        w=Window()
        for b in fixture()[:-1]:w.push(b)
        self.assertIsNone(w.shape(4,3))
        w.push(bar(7,113,114,112,v=0));self.assertIsNone(w.shape(4,3))
    def test_no_peek_inside_bar(self):
        w=Window()
        for b in [bar(1,100,200,50),*fixture()[1:]]:w.push(b)
        self.assertIsNone(w.shape(4,3))
