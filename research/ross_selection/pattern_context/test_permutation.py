import unittest
from .permutation import Rule,gate,passes,summary,compare,search

def mock(day,uid,ret,cents,status='closed',ctx=None):
    return dict(day=day,uid=uid,event={'families':['SF_MICRO_PULLBACK']},ctx={'return_bps_30':ret} if ctx is None else ctx,
                normal={'strict':{'status':status,'cents':cents,'filled':uid,'end':uid+1 if status=='closed' else None}})

class ParameterTests(unittest.TestCase):
    def test_unknown_is_not_positive(self):
        r=mock('2026-12-22',1,None,100)
        self.assertFalse(passes(Rule(return30=0),r))
        self.assertTrue(passes(Rule(),r))
        self.assertFalse(passes(Rule(macd=0),r))

    def test_training_choice_does_not_depend_on_holdout(self):
        train=[mock('2026-12-22' if i%2 else '2026-12-23',i,40 if i<12 else -40,40 if i<12 else -100) for i in range(24)]
        hold1=[mock('2026-12-28',100,40,-100)]
        hold2=[mock('2026-12-28',100,40,10000)]
        a=compare(train,hold1,min_closed=10);b=compare(train,hold2,min_closed=10)
        self.assertEqual(a['rule'],b['rule']);self.assertNotEqual(a['holdout'],b['holdout'])
        self.assertEqual(a['train']['wins'],12)

    def test_no_positive_rule_if_unresolved(self):
        train=[mock('2026-12-22' if i%2 else '2026-12-23',i,40,1) for i in range(12)]
        train.append(mock('2026-12-23',20,40,None,status='open'))
        a=search(train);self.assertIsNone(a['rule'])
        self.assertEqual(summary(train)['unresolved'],1)

    def test_no_chronological_overlap(self):
        r=mock('2026-12-22',1,0,1)
        with self.assertRaises(ValueError): compare([r],[r])

    def test_tiny_win_sample_not_selected(self):
        r=mock('2026-12-22',1,40,100000)
        a=search([r]);self.assertIsNone(a['rule'])

if __name__=='__main__':unittest.main()
