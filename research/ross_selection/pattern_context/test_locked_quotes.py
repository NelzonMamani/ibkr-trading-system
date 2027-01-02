"""Standalone tests of quote quarantine, independent of the strategy code."""
import unittest
from dataclasses import dataclass,replace
try:
    from .locked_quotes import classify_locked_quote
except ImportError:
    from locked_quotes import classify_locked_quote

@dataclass(frozen=True)
class Quote:
    receipt:int=1_000_000
    market:int=1_000_000
    stream:int=1
    subscription:int=2
    bid:int=100
    ask:int=101
    bid_size:int=1000
    ask_size:int=1000
    valid:bool=True
    legacy:bool=True

def call(prev,curr,start=None,limit=1000,session=True):
    return classify_locked_quote(prev,curr,98,limit,start,
        same_session=session,previous_valid=prev.valid,current_valid=curr.valid)

class QuarantineTests(unittest.TestCase):
    def setUp(self):
        self.prev=Quote()
        self.lock=replace(self.prev,receipt=1_000_100,ask=100,valid=False)
        self.good=replace(self.prev,receipt=1_000_500)
    def test_wait_and_recovery(self):
        wait=call(self.prev,self.lock)
        self.assertEqual(wait.action,'WAIT')
        self.assertEqual(wait.lock_start_us,self.lock.receipt)
        recover=call(self.lock,self.good,wait.lock_start_us)
        self.assertEqual(recover.action,'RESUME')
        self.assertEqual(recover.recovered_duration_us,400)
        self.assertIsNone(recover.lock_start_us)
    def test_disabled_is_passthrough(self):
        self.assertEqual(call(self.prev,self.lock,limit=0).action,'PASS')
    def test_locked_through_stop_is_not_quarantinable(self):
        bad=replace(self.lock,bid=98,ask=98)
        self.assertEqual(call(self.prev,bad).action,'PASS')
        self.assertEqual(call(self.lock,replace(bad,receipt=1_000_200),self.lock.receipt).action,'REJECT')
    def test_reject_bad_recovery(self):
        for q in (replace(self.good,receipt=1_001_101),
                  replace(self.good,stream=3),replace(self.good,subscription=5),
                  replace(self.good,market=999999),replace(self.good,market=1_001_000),
                  replace(self.good,bid_size=0),replace(self.good,bid=101),
                  replace(self.good,valid=False,legacy=False)):
            self.assertEqual(call(self.lock,q,self.lock.receipt).action,'REJECT')
        self.assertEqual(call(self.lock,self.good,self.lock.receipt,session=False).action,'REJECT')
    def test_pass_other_invalid_book_to_normal_validator(self):
        for q in (replace(self.lock,legacy=False),replace(self.lock,bid=102),
                  replace(self.lock,market=-2_000_000),replace(self.lock,bid_size=0)):
            self.assertEqual(call(self.prev,q).action,'PASS')
    def test_wait_multiple_locks_with_original_deadline(self):
        q=replace(self.lock,receipt=self.lock.receipt+999)
        step=call(self.lock,q,self.lock.receipt)
        self.assertEqual(step.action,'WAIT')
        self.assertEqual(step.lock_start_us,self.lock.receipt)
        late=replace(self.good,receipt=self.lock.receipt+1001)
        self.assertEqual(call(q,late,step.lock_start_us).action,'REJECT')

if __name__=='__main__':unittest.main()
