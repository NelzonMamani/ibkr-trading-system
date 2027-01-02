import unittest
from .watch_release import releases,ReleaseRule
def q(t,b=101,a=102,ok=True,scope=1):
    return (t,t//1000000*1000000,scope,1,b,a,100,100,ok,True)
class WatchTest(unittest.TestCase):
    def test_hold_and_no_backdate(self):
        self.assertEqual(list(releases([q(0,100,101),q(100000),q(400000)],0,2000000,100,101,(1,1),ReleaseRule(300000,3))),[2])
    def test_lock_reset(self):
        self.assertEqual(list(releases([q(0),q(100000),q(200000,101,101,False),q(400000)],0,2000000,100,101,(1,1),ReleaseRule(300000,3))),[])
    def test_scope_and_chase(self):
        self.assertEqual(list(releases([q(0),q(100000,105,106),q(200000,scope=2),q(500000)],0,2000000,100,101,(1,1),ReleaseRule(0,3))),[])
    def test_duplicates(self):
        self.assertEqual(list(releases([q(0),q(100000),q(100000),q(400000)],0,2000000,100,101,(1,1),ReleaseRule(300000,3))),[])
