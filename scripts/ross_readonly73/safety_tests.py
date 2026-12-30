"""Offline regression checks. Broker and SDK calls are stand-ins in this test process only."""
import os
import sys
import types
import tempfile
import threading
import unittest
import io
import contextlib
from pathlib import Path
from datetime import datetime
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent))
import ross73 as r
import worker as w

def moment(text):
    return datetime.fromisoformat('2026-12-'+text+'+00:00')

def fake_api():
    class SDK:
        def connect(self,host,port,clientId):
            self.calls.append(clientId)
            if self.busy:raise RuntimeError('326 client id in use')
            self.clientId=clientId
            self.up=True
            self.managedAccounts(self.expected)
        def placeOrder(self,*args):self.dispatched=True
        cancelOrder=reqGlobalCancel=exerciseOptions=placeOrderProtoBuf=cancelOrderProtoBuf=reqGlobalCancelProtoBuf=placeOrder
    class Native(SDK):
        calls=[]
        closed=[]
        expected='DUK12345'
        busy=False
        dispatched=False
        def __init__(self,host='127.0.0.1',port=7497,client_id=73,readonly_enabled=True,**kw):
            self.host,self.port,self.client_id=host,port,client_id
            self.readonly_enabled=readonly_enabled
            self.up=False
            self._managed_accounts_event=threading.Event()
        def connect(self):super().connect(self.host,self.port,self.client_id)
        def is_connected(self):return self.up
        def disconnect(self):self.up=False;self.closed.append(self.client_id)
        def managedAccounts(self,accountsList):
            self._managed_accounts=accountsList.split(',')
            self._managed_accounts_event.set()
        def get_primary_account(self,preserve_completed=False):
            if preserve_completed is not True:raise AssertionError()
            return self._managed_accounts[0]
        def tickPrice(self,reqId,tickType,price,attrib):pass
        def marketDataType(self,reqId,marketDataType):pass
    return SDK,Native

class Checks(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.g=w.Guard(self.root)
        self.sdk,self.native=fake_api()
        self.g.install(self.sdk,self.native)
        self.g.expected=self.native.expected
        self.g.open=True
    def test_calendar(self):
        self.assertEqual(r.plan(moment('29T21:00:00'),r.calendar()),'2026-12-30T14:35:00+00:00')
        self.assertEqual(r.plan(moment('31T20:00:00'),r.calendar()),'2027-01-04T14:35:00+00:00')
        w.active_window(moment('30T14:30:00'))
        for when in ('24T18:01:00','25T14:30:00','27T14:30:00','30T08:30:00','30T20:58:00'):
            with self.assertRaises(r.Blocked):w.active_window(moment(when))
        f=self.root/'bad.json'
        f.write_bytes(r.CALENDAR.read_bytes()+b' ')
        with patch.object(r,'CALENDAR',f),self.assertRaises(r.Blocked):r.calendar()
    def test_second_launch_refused(self):
        with r.single_worker(self.root):
            with self.assertRaises(r.Blocked),r.single_worker(self.root):pass
        with r.single_worker(self.root):pass
    def test_sanitized_environment(self):
        with patch.dict(os.environ,{'IBKR_PORT':'7496','RUN_MODE':'LIVE','IBKR_CLIENT_ID':'71',
                    'ROSS_PAPER_RELEASE_ENABLED':'1','EXECUTION_ENABLED':'true','IBKR_API_WRITE_ALLOWED':'true',
                    'ROSS_PAPER_EXPECTED_ACCOUNT':'private','PYTHONPATH':'untrusted'}):
            env=r.profile(self.root,r.calendar())
        self.assertEqual((env['RUN_MODE'],env['IBKR_PORT'],env['IBKR_CLIENT_ID']),('READ_ONLY','7497','73'))
        self.assertEqual(env['ROSS_PAPER_RELEASE_ENABLED'],'0')
        self.assertEqual(env['EXECUTION_ENABLED'],'false')
        self.assertEqual(env['IBKR_API_WRITE_ALLOWED'],'false')
        self.assertNotIn('PYTHONPATH',env)
        self.assertNotIn('ROSS_PAPER_EXPECTED_ACCOUNT',env)
    def test_no_sdk_mutations(self):
        c=self.native()
        for name in ('placeOrder','cancelOrder','reqGlobalCancel','exerciseOptions','placeOrderProtoBuf',
                     'cancelOrderProtoBuf','reqGlobalCancelProtoBuf'):
            with self.assertRaises(r.Blocked):getattr(c,name)()
        self.assertFalse(c.dispatched)
        self.assertEqual(self.g.attempts,7)
        self.assertTrue(self.g.stop.exists())
    def test_client_endpoint_refusal(self):
        for kwargs in ({'port':7496},{'client_id':71},{'client_id':72},{'client_id':74},
                       {'host':'localhost'},{'readonly_enabled':False}):
            with self.assertRaises(r.Blocked):self.native(**kwargs).connect()
        self.assertEqual(self.native.calls,[])
    def test_reconnect_refused(self):
        c=self.native()
        c.connect()
        w.validate_account(c,self.g.expected)
        with self.assertRaises(r.Blocked):self.native().connect()
        self.assertEqual(c.calls,[73])
    def test_missing_multiple_live_or_wrong_account(self):
        c=self.native()
        c.connect()
        for accounts in ('','DU12345,DUK12345','U12345','DUK54321'):
            with self.assertRaises(r.Blocked):c.managedAccounts(accounts)
            with self.assertRaises(r.Blocked):w.validate_account(c,self.g.expected)
        with self.assertRaises(r.Blocked):w.validate_account(c,'U12345')
    def test_account_evidence_loss_stops_worker(self):
        c=self.native()
        c.connect()
        self.g.authorized=True
        c._managed_accounts_event.clear()
        class SinglePass:
            ticks=0
            def wait(self,delay):
                self.ticks+=1
                return self.ticks>1
        self.g.monitor(SinglePass())
        self.assertEqual(self.g.failed,'ACCOUNT_MISSING_AMBIGUOUS_OR_WRONG')
        self.assertTrue(self.g.stop.exists())
        self.assertFalse(c.dispatched)
    def test_socket_gate(self):
        self.native().connect()
        self.g.audit('socket.connect',(None,('127.0.0.1',7497)))
        self.assertEqual(self.g.native_count,1)
        with self.assertRaises(r.Blocked):self.g.audit('socket.connect',(None,('127.0.0.1',7497)))
        for endpoint in [('127.0.0.1',7496),('127.0.0.1',4001),('192.0.2.1',7497),('192.0.2.1',443)]:
            guard=w.Guard(self.root/str(endpoint[1]))
            guard.run.mkdir(exist_ok=True)
            guard.open=True
            with self.assertRaises(r.Blocked):guard.audit('socket.connect',(None,endpoint))
    def test_callback_evidence(self):
        c=self.native()
        c.connect()
        self.g.authorized=True
        c.tickPrice(4,1,1.1,None)
        c.tickPrice(4,2,1.2,None)
        c.marketDataType(5,1)
        self.assertEqual(self.g.counts['live_quote_requests'],0)
        c.marketDataType(4,1)
        self.assertEqual(self.g.counts['live_quote_requests'],1)
        with self.assertRaises(r.Blocked):c.marketDataType(8,3)
    def test_capacity_loss_and_pacing(self):
        self.assertIsNone(w.fatal_code({'code':162,'message':'API scanner subscription cancelled'}))
        for code in (100,101,326,1100,162,10197):
            self.assertEqual(w.fatal_code({'code':code}),code)
    def test_settled_cash_status(self):
        for cash,label in ((100,'POSITIVE'),(0,'NONPOSITIVE'),(-1,'NONPOSITIVE'),
                           (None,'UNKNOWN'),(float('nan'),'UNKNOWN')):
            self.assertEqual(w.cash_label(None,{'settled_cash':cash}),label)
        self.assertEqual(w.cash_label('PAPER_CAPITAL_STALE',{'settled_cash':2000}),'PAPER_CAPITAL_STALE')
        self.assertEqual(w.cash_label('private detail',{}),'UNKNOWN')
    def simulate(self,*,quotes=True,shutdown=True,scanner=True):
        from src.adapters.brokers.ibkr import ibkr_connection_manager as mgr
        from src.ibkr.shutdown_evidence import REQUIRED_HOOKS
        from src.core.capital_management_authority import PaperEntryCapital
        from scripts.certification import pr1090_terminal_observation_supervisor as sup
        g=self.g
        report={'status':'BLOCKED','paper_ready':False}
        ns=types.SimpleNamespace
        m=mgr.IbkrConnectionManager(mgr.IbkrConnectionConfig('127.0.0.1',7497,73,4,'LIVE',True))
        w.pin(m)
        raw=self.native.connect
        def fake_connect(c):
            raw(c)
            g.audit('socket.connect',(None,('127.0.0.1',7497)))
        self.native.connect=fake_connect
        self.native.position_snapshot=lambda c,**kw:ns(rows=(),status='COMPLETE',scope_identity=(73,1,1),account=c.expected)
        self.native.account_capital_scope=lambda c,acct:(73,1,1)
        self.native.account_capital_snapshot=lambda c,**kw:object()
        class FakeCore:
            run_mode=ns(value='READ_ONLY')
            execution_enabled=False
            ibkr_api_write_allowed=False
            _paper_release=None
            market_data_hub=object()
            _enabled_strategy_keys=lambda self:['ross_momentum']
            def run_forever(self,max_cycles):
                if scanner:g.record('scannerData',(3,0))
                if quotes:
                    c=m.get_client()
                    c.marketDataType(3,1)
                    c.tickPrice(3,1,4.0,None)
                    c.tickPrice(3,2,4.1,None)
                self._pipeline_runtime_counts={'cycles_run':max_cycles,'watchlist_count':0}
                self.shutdown_evidence=ns(hooks=[{'hook':n,'completed':shutdown} for n in REQUIRED_HOOKS],events=[])
                self._shutdown_finished=True
                m.disconnect()
        with patch.object(mgr,'IbkrClient',self.native),patch.object(w,'active_window'),patch.object(
                sup,'runtime_inventory',return_value={'completed':True,'runtimes':[]}),patch.object(
                PaperEntryCapital,'inspect',return_value=(None,{'settled_cash':0})):
            try:w.launch_core(m,g,FakeCore,report)
            finally:
                self.assertFalse(m.is_connected())
                self.assertEqual(self.native.calls,[73])
                self.assertEqual(report.get('mutations'),{'place':0,'modify':0,'cancel':0})
        return report
    def test_simulated_lifecycle(self):
        with contextlib.redirect_stdout(io.StringIO()):report=self.simulate()
        self.assertEqual(report['status'],'READ_ONLY_COMPLETED')
        self.assertFalse(report['paper_ready'])
        self.assertEqual(report['settled_usd'],'NONPOSITIVE')
        self.assertEqual(report['position_snapshot'],'NO_ROWS')
        self.assertNotIn(self.g.expected,str(report))
    def test_missing_quote_fails(self):
        with contextlib.redirect_stdout(io.StringIO()),self.assertRaisesRegex(r.Blocked,'NO_SCANNER'):
            self.simulate(quotes=False)
    def test_missing_scan_fails(self):
        with contextlib.redirect_stdout(io.StringIO()),self.assertRaisesRegex(r.Blocked,'NO_SCANNER'):
            self.simulate(scanner=False)
    def test_incomplete_shutdown_fails(self):
        with contextlib.redirect_stdout(io.StringIO()),self.assertRaisesRegex(r.Blocked,'INCOMPLETE_SHUTDOWN'):
            self.simulate(shutdown=False)
    def test_original_connection_manager(self):
        from src.adapters.brokers.ibkr import ibkr_connection_manager as mgr
        with patch.object(mgr,'IbkrClient',self.native),contextlib.redirect_stdout(io.StringIO()):
            for busy in (True,False):
                self.native.busy=busy
                self.native.calls.clear()
                self.native.closed.clear()
                m=mgr.IbkrConnectionManager(mgr.IbkrConnectionConfig('127.0.0.1',7497,73,4,'LIVE',True))
                w.pin(m)
                if busy:
                    with self.assertRaisesRegex(RuntimeError,'326'):m.connect()
                    self.assertIsNone(m.existing_client)
                    # A second scenario gets a fresh SDK and local guard.
                    self.assertEqual(self.native.calls,[73])
                    self.assertEqual(self.native.closed,[73])
                    self.g=w.Guard(self.root)
                    self.sdk,self.native=fake_api()
                    self.g.install(self.sdk,self.native)
                    self.g.open=True
                    self.g.expected=self.native.expected
                    mgr.IbkrClient=self.native
                else:
                    c=m.connect()
                    self.assertIs(m.get_client(),c)
                    w.validate_account(c,self.g.expected)
                    self.assertEqual(m.connection_metadata()['connection_generation'],1)
                    m.disconnect()
                    self.assertFalse(m.is_connected())
                    self.assertEqual(self.native.calls,[73])
                    self.assertEqual(self.native.closed,[73])
    def test_original_paper_terms(self):
        from src.core.paper_release import _paper_entry_terms as terms
        ns=types.SimpleNamespace
        req=ns(setup_family_id='ABCD',relationship_context=None,quantity=1,
               stop_loss_price=2.90,limit_price=3.0,take_profit_price=None)
        asset=ns(secType='STK',conId=1,symbol='EXAMPLE')
        order=ns(action='BUY',account=self.g.expected,orderType='LMT',totalQuantity=1,lmtPrice=3.0)
        def evaluate():return terms(req,asset,order,self.g.expected)
        self.assertIsNotNone(evaluate())
        for obj,key,bad in [(req,'quantity',2),(req,'setup_family_id','BULL_FLAG'),(req,'stop_loss_price',3.1),
                            (req,'take_profit_price',3.2),(order,'orderType','MKT'),(order,'account','U123'),
                            (order,'totalQuantity',2),(order,'lmtPrice',3.01),(order,'action','SELL')]:
            with patch.object(obj,key,bad):self.assertIsNone(evaluate())
    def test_original_configuration(self):
        with contextlib.redirect_stdout(io.StringIO()):
            w.check_policy()
    def test_original_operator_offline_only(self):
        report=r.preflight(REPO,r.calendar(),planned='2026-12-30T14:35:00+00:00')
        self.assertEqual(report['checks']['calendar'],'HASH_AND_FORMAT_VERIFIED')
        self.assertFalse(report['paper_ready'])
        self.assertEqual(report['native_acceptance'],'PENDING')
        for label in ('state_files','account_format','entry_fee','current_volume_witness'):
            self.assertIn(label,report['blocked_checks'])
        if r.datetime.now(r.UTC)<moment('30T14:35:00'):
            self.assertEqual(report['checks']['opening_envelope'],'VERIFIED_FOR_PLAN')
            closed=r.preflight(REPO,r.calendar(),planned='2026-12-30T18:00:00+00:00')
            self.assertIn('opening_envelope',closed['blocked_checks'])

def run(root):
    global REPO
    REPO=root.resolve()
    sys.path[0:0]=[str(REPO),str(REPO/'src')]
    with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,r.profile(Path(d),r.calendar()),clear=True):
        # No real IBKR client can be imported in this process.
        key='src.adapters.brokers.ibkr.ibkr_client'
        stub=types.ModuleType(key)
        stub.IbkrClient=fake_api()[1]
        sys.modules[key]=stub
        with contextlib.redirect_stdout(io.StringIO()):
            from scripts.certification import pr1040_real_readonly_runtime_observation_adapter as a
            a.apply_readonly_runtime_overrides(a.build_safe_readonly_env())
        result=unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Checks))
        return 0 if result.wasSuccessful() else 2

if __name__=='__main__':
    with r.source(Path.cwd()) as repo:
        raise SystemExit(run(repo))
