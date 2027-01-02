import unittest
try:
    from .quote_health import QuoteHealth,Book
except ImportError:
    from quote_health import QuoteHealth,Book
def b(t,bid=100,ask=101,*,source=None,scope=(1,2),size=100,verified=True):
    return Book(t,t if source is None else source,scope,bid,ask,size,size,verified)
class Tests(unittest.TestCase):
    def test_heartbeat_does_not_refresh_book(self):
        q=QuoteHealth();q.observe(b(1_000_000));q.note_heartbeat(2_100_000)
        a=q.at(2_100_000);self.assertEqual(a.state,'STALE_PAIR');self.assertEqual(a.last_pair_receipt_us,1_000_000)
        self.assertEqual(a.last_heartbeat_us,2_100_000)
    def test_silence_recovery_breaks_continuity(self):
        q=QuoteHealth();q.observe(b(1_000_000));q.observe(b(4_000_000))
        a=q.at(4_000_000);self.assertEqual(a.state,'VALID');self.assertEqual(a.chain_start_us,4_000_000)
        self.assertEqual(a.discontinuity,'PAIR_SILENCE')
    def test_lock_never_valid_and_recovery_fresh(self):
        q=QuoteHealth();q.observe(b(1_000_000));q.observe(b(1_000_400,100,100))
        self.assertEqual(q.at(1_000_400).state,'LOCKED')
        q.observe(b(1_000_800))
        self.assertEqual(q.at(1_000_800).chain_start_us,1_000_800)
    def test_invalid_shapes(self):
        for x,w in [(b(1_000_000,102,101),'CROSSED'),(b(1_000_000,size=0),'MISSING_SIZE'),
                    (b(1_000_000,source=1_000_001),'SOURCE_FUTURE'),(b(3_000_001,source=0),'SOURCE_STALE'),
                    (b(1_000_000,verified=False),'UNVERIFIED')]:
            q=QuoteHealth();self.assertEqual(q.observe(x),w);self.assertIsNone(q.at(x.receipt_us).last_usable_receipt_us)
    def test_scope_change_forgets_old_chain(self):
        q=QuoteHealth();q.observe(b(1_000_000));q.observe(b(1_100_000,scope=(2,1),verified=False))
        self.assertIsNone(q.at(1_100_000).last_usable_receipt_us)
        q.observe(b(1_200_000,scope=(2,1)))
        self.assertEqual(q.at(1_200_000).chain_start_us,1_200_000)
    def test_receipt_tie_not_valid(self):
        q=QuoteHealth();q.observe(b(1_000_000));self.assertEqual(q.observe(b(1_000_000)),'RECEIPT_AMBIGUOUS')
        self.assertEqual(q.at(1_000_100).state,'RECEIPT_AMBIGUOUS')
    def test_no_backdating(self):
        q=QuoteHealth();q.observe(b(1_000_000))
        with self.assertRaises(ValueError):q.at(999_999)
    def test_source_regression(self):
        q=QuoteHealth();q.observe(b(1_000_000));self.assertEqual(q.observe(b(1_200_000,source=999_000)),'SOURCE_REGRESSION')
    def test_no_future_heartbeat(self):
        q=QuoteHealth();q.note_heartbeat(1_000_000)
        with self.assertRaises(ValueError):q.at(999_999)
if __name__=='__main__':unittest.main()
