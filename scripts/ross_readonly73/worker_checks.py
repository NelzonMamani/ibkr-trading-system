"""Offline-only checks using a fake SDK and fake Core. No TWS or network access."""
from datetime import datetime, timezone
from decimal import Decimal
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace as NS
import sys
import unittest
from unittest.mock import patch


def _load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


with patch.object(sys, 'path', list(sys.path)):
    # Keep module resolution local when included in the repository suite.
    launcher = _load('ross73')
    with patch.dict(sys.modules, ross73=launcher):
        w = _load('worker')


class WindowsStartup(unittest.TestCase):
    def test_worker_profile_with_no_pwd_backend(self):
        import getpass
        import os
        with tempfile.TemporaryDirectory() as name, patch.dict(sys.modules, {'pwd':None}):
            with patch.dict(os.environ, {'USER':'personal', 'USERNAME':'personal'}, clear=True):
                env = launcher.profile(Path(name), launcher.calendar())
            with patch.dict(os.environ, env, clear=True):
                self.assertEqual(getpass.getuser(), 'RossReadOnly73')
                self.assertNotIn('personal', os.environ.values())

    def test_error_location_drops_message_and_private_path(self):
        try:
            raise OSError(22, 'sensitive message', 'private-file')
        except OSError as exc:
            fields = w.error_site(exc)
        self.assertEqual(fields['errno'], 22)
        self.assertRegex(fields['error_site'], r'^worker_checks[.]py[.]L[0-9]+$')
        self.assertEqual(set(fields), {'error_site','errno'})


def instant(stamp):
    return datetime.fromisoformat(stamp + '+00:00')


def fake_sdk():
    class SDK:
        def connect(self, host, port, clientId):
            self.clientId = clientId
            self.up = True
            self.managedAccounts('DUK12345')

        def placeOrder(self, *args):
            raise AssertionError('Guard must prevent dispatch')

        cancelOrder = reqGlobalCancel = placeOrder

        def reqMktData(self, reqId, contract):
            return reqId

        def reqHistoricalData(self, *args):
            return 42

    class Native(SDK):
        host = '127.0.0.1'
        port = 7497
        client_id = 73
        readonly_enabled = True
        up = False

        def __init__(self):
            self._managed_accounts_event = threading.Event()

        def managedAccounts(self, result):
            self._managed_accounts = result.split(',')
            self._managed_accounts_event.set()

        def is_connected(self):
            return self.up

        def callback(self, *args):
            return None

        scannerData = marketDataType = historicalData = tickPrice = tickSize = callback
        tickString = historicalDataEnd = callback

    return SDK, Native


class ContinuousTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.guard = w.Guard(Path(tmp.name))
        self.guard.expected = 'DUK12345'
        self.days = launcher.calendar()['coverage']['days']
        self.stream = self.guard.observation = w.Observation(self.guard, self.days)
        self.addCleanup(self.stream.stream.close)
        class FixedUTC(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 30, 2, 0, tzinfo=timezone.utc)
        stub = patch.object(w, 'datetime', FixedUTC)
        self.addCleanup(stub.stop)
        stub.start()
        self.sdk, self.native = fake_sdk()
        self.guard.install(self.sdk, self.native)
        self.client = self.native()

    def connect(self):
        self.guard.open = True
        self.client.connect('127.0.0.1', 7497, 73)
        self.guard.audit('socket.connect', (None, ('127.0.0.1', 7497)))
        w.validate_account(self.client, self.guard.expected)
        self.guard.authorized = True

    def rows(self):
        text = (self.guard.run/'events.jsonl').read_text(encoding='utf-8')
        self.assertNotIn('DUK12345', text)
        self.assertNotIn('secret', text)
        return [json.loads(line) for line in text.splitlines()]

    def test_calendar_boundaries(self):
        for stamp, label in [
            ('2026-12-29T21:00', 'AH'), ('2026-12-30T00:59', 'AH'),
            ('2026-12-30T01:00', 'OVERNIGHT_PROBE'), ('2026-12-30T08:49', 'OVERNIGHT_PROBE'),
            ('2026-12-30T08:50', 'CLOSED'), ('2026-12-30T09:00', 'PRE'),
            ('2026-12-30T14:30', 'RTH'), ('2026-12-24T18:00', 'AH'),
            ('2026-12-24T22:00', 'CLOSED'), ('2026-12-25T02:00', 'CLOSED'),
            ('2026-12-26T06:00', 'CLOSED'), ('2026-12-28T01:00', 'OVERNIGHT_PROBE'),
            ('2027-01-30T01:00', 'UNCOVERED')]:
            self.assertEqual(w.observation_phase(instant(stamp), self.days), label, stamp)
        with self.assertRaises(w.Blocked):
            w.active_window(instant('2026-12-30T01:00'))

    def test_expired_calendar_prevents_arming(self):
        self.stream.days = {}
        with self.assertRaisesRegex(w.Blocked, 'CALENDAR_EXPIRED'):
            self.stream.emit('starting')
        self.assertTrue(self.guard.stop.exists())

    def test_raw_market_callbacks_only_after_authorization(self):
        c = self.client
        asset = NS(symbol='XYZ', conId=123, private='secret')
        c.reqMktData(100, asset)
        c.tickPrice(100, 1, 1.21, None)
        self.assertEqual(self.rows(), [])
        self.connect()
        c.scannerData(8, 0, NS(contract=asset), 'secret')
        self.assertEqual(c.reqMktData(1, asset), 1)
        c.marketDataType(1, 1)
        c.tickPrice(1, 1, 1.1, 'secret')
        c.tickPrice(1, 2, 1.2, None)
        c.tickSize(1, 8, Decimal(128))
        self.assertEqual(c.reqHistoricalData(2, asset, '', '2 D', '1 min', 'TRADES'), 42)
        c.historicalData(2, NS(date='20261229', open=1, close=1.5, low=1, high=1.8, volume=400))
        rows = self.rows()
        self.assertEqual([r['seq'] for r in rows], list(range(1, len(rows)+1)))
        self.assertTrue(all(r['phase']=='OVERNIGHT_PROBE' and r['symbol']=='XYZ' for r in rows))
        self.assertEqual(rows[-1]['bar_time'], '20261229')
        self.assertEqual(rows[-3]['value'], 128)
        self.assertEqual(self.guard.counts['live_quote_requests'], 1)
        c.reqMktData(1, NS(symbol='OTHER', conId=77))
        c.tickPrice(1, 1, 3.2, None)
        self.assertIsNone(self.rows()[-1]['symbol'])

    def test_no_untrusted_raw_text(self):
        self.connect()
        c = self.client
        c.scannerData(7, 3, NS(contract=NS(symbol='DUK12345', conId='secret')))
        c.tickPrice(1, 4, float('inf'), None)
        c.historicalData(9, NS(date='secret', open=float('nan')))
        rows = self.rows()
        self.assertIsNone(rows[0]['symbol'])
        self.assertIsNone(rows[1]['value'])
        self.assertIsNone(rows[2]['bar_time'])

    def test_strict_trade_time_and_history_end(self):
        self.connect()
        c = self.client
        c.tickString(7, 45, '1798588801')
        c.tickString(7, 88, '1798588802.25')
        c.tickString(7, 48, '1798588803')
        for bad in ('secret', '1e9', 'inf', '1798588803000', '1798588804x', '9999999999'):
            c.tickString(7, 45, bad)
        c.historicalDataEnd(25, 'secret', 'secret')
        rows = self.rows()
        self.assertEqual([(r['tick'],r['value']) for r in rows[:-1]],
                         [(45,1798588801),(88,1798588802.25)])
        self.assertEqual((rows[-1]['kind'],rows[-1]['request_id']),('history_end',25))

    def test_selection_only_bounded_numeric_and_boolean_fields(self):
        data = dict(symbol='XYZ', con_id=15, last_price=2.15, volume=Decimal(50000), rvol='3.7',
                    halted=1, catalyst_present=True, headline='secret', float_shares=Decimal('NaN'))
        self.assertEqual(w.selection_facts(data), w.selection_facts(NS(**data)))
        measurement = w.selection_facts(data)
        self.assertEqual(measurement['last_price'], 2.15)
        self.assertEqual(measurement['volume'], 50000)
        self.assertIsNone(measurement['rvol'])
        self.assertIsNone(measurement['halted'])
        self.assertIsNone(measurement['float_shares'])
        self.assertTrue(measurement['catalyst_present'])
        self.assertNotIn('headline', measurement)
        self.assertIsNone(w.selection_facts({'symbol':'DUK12345'}))

    def test_wrong_paper_stops(self):
        self.connect()
        with self.assertRaisesRegex(w.Blocked, 'ACCOUNT_MISSING_AMBIGUOUS_OR_WRONG'):
            self.client.managedAccounts('DU123')
        self.assertTrue(self.guard.stop.exists())

    def test_pacing_is_fatal_but_known_empty_history_is_not(self):
        self.client._broker_error_events = [{'code':162, 'message':'HMDS query returned no data: XYZ'}]
        self.guard.check_errors(self.client)
        self.client._broker_error_events.append({'code':162, 'message':'Historical data request pacing violation'})
        with self.assertRaisesRegex(w.Blocked, 'IBKR_162'):
            self.guard.check_errors(self.client)

    def test_continuous_safety_guards(self):
        self.connect()
        for method in ('placeOrder','cancelOrder','reqGlobalCancel'):
            with self.assertRaisesRegex(w.Blocked, 'ORDER_OR_MUTATION_ATTEMPT'):
                getattr(self.client, method)()
        self.assertEqual(self.guard.attempts, 3)
        with self.assertRaises(w.Blocked):
            self.native().connect('127.0.0.1', 7497, 73)

    def test_disconnect_refuses_in_process_reconnect_and_preserves_safety_priority(self):
        self.connect()
        self.client.up = False
        newcomer = self.native()
        with self.assertRaisesRegex(w.Blocked, 'TRANSPORT_LOST'):
            newcomer.connect('127.0.0.1', 7497, 73)
        self.assertFalse(newcomer.up)
        self.assertEqual(self.guard.native_count, 1)
        self.client._broker_error_events = [{'code':1100}, {'code':326}]
        with self.assertRaisesRegex(w.Blocked, 'IBKR_326'):
            self.guard.check_errors(self.client)
        self.assertEqual(self.guard.failed, 'IBKR_326')

    def test_after_stop_no_network_and_no_reclassification_of_cancelled_http(self):
        self.connect()
        self.guard.stop.touch()
        with self.assertRaises(ConnectionAbortedError):
            self.guard.audit('socket.connect', (None, ('192.0.2.1',443)))
        self.assertFalse(self.guard.failed)
        with self.assertRaisesRegex(w.Blocked, 'NETWORK_AFTER_STOP'):
            self.guard.audit('socket.connect', (None, ('127.0.0.1',7497)))

    def test_heartbeat_and_transport_loss(self):
        self.connect()
        c = self.client
        class TwoChecks:
            polls = 0

            def wait(self, delay):
                self.polls += 1
                if self.polls == 2:
                    c.up = False
                return self.polls > 2
        self.guard.monitor(TwoChecks())
        self.assertEqual(self.rows()[0]['kind'], 'heartbeat')
        self.assertEqual(self.guard.failed, 'TRANSPORT_LOST')
        self.assertTrue(self.guard.stop.exists())

    def test_transport_cleanup_verified_before_retry(self):
        self._simulate('transport')

    def test_transport_cannot_mask_mutation(self):
        self._simulate('mutation')

    def test_full_worker_path_without_quotes(self):
        self._simulate('normal')

    def _simulate(self, mode):
        c, g = self.client, self.guard
        def connect():
            self.connect()
            if mode != 'normal':
                g.fail('TRANSPORT_LOST')
            return c

        def disconnect(**kwargs):
            c.up = False

        manager = NS(connect=connect, is_connected=c.is_connected, existing_client=c,
                     disconnect=disconnect, connection_metadata=lambda:{'connection_generation':1})

        class Core:
            run_mode = NS(value='READ_ONLY')
            execution_enabled = ibkr_api_write_allowed = False
            market_data_hub = object()
            _paper_release = None
            _enabled_strategy_keys = staticmethod(lambda:['ross_momentum'])
            _pipeline_runtime_counts = {'cycles_run':0, 'secret':7}
            _strategy_cadence_state = {'ross_momentum': NS(focus=NS(symbols=['XYZ', 'DUK12345'],
                rows=[NS(symbol='XYZ', con_id=123, rvol=4, catalyst_present=True, news='secret')]))}

            def _trace_event(self, stage, payload):
                pass

            def run_once(self):
                self._pipeline_runtime_counts['cycles_run'] += 1
                self._trace_event('NO_SETUP', {'symbol':'XYZ', 'reason':'secret'})
                self._trace_event('SECRET', {'symbol':'U12345'})
                return True

            def run_forever(self):
                for _ in range(5):
                    self.run_once()
                g.stop.touch()
                self._shutdown_finished = True
                self.shutdown_evidence = NS(hooks=[{'hook':'close', 'completed':True}], events=[])
                disconnect()

        def verify(snapshot):
            if snapshot['place']:
                raise RuntimeError('mutation')

        fake = {
            'src.ibkr.mutation_audit': NS(snapshot=lambda:{'place':int(mode=='mutation' and g.authorized)},
                                          require_zero_attempts=verify),
            'src.ibkr.shutdown_evidence': NS(REQUIRED_HOOKS=('close',)),
            'scripts.certification.pr1090_terminal_observation_supervisor': NS(
                runtime_inventory=lambda **kw:{'completed':True, 'runtimes':[]})
        }
        report = {}
        with patch.dict(sys.modules, fake), patch.object(w, 'check_policy'):
            if mode != 'normal':
                reason = 'TRANSPORT_LOST' if mode=='transport' else 'CLEANUP_OR_MUTATION_FAILURE'
                with self.assertRaisesRegex(w.Blocked, reason):
                    w.launch_core(manager, g, Core, report)
                self.assertEqual(g.failed, reason)
                self.assertFalse(c.is_connected())
                self.assertEqual(report['cleanup_verified'], mode=='transport')
                return
            w.launch_core(manager, g, Core, report)
        self.assertTrue(report['cleanup_verified'])
        self.assertEqual(report['status'], 'READ_ONLY_COMPLETED')
        self.assertEqual(report['data_coverage'], 'NO_SCANNER_ROWS')
        self.assertEqual(report['pipeline'], {'cycles_run':5})
        self.assertFalse(c.is_connected())
        rows = self.rows()
        self.assertEqual(sum(r['kind']=='cycle' for r in rows), 5)
        self.assertEqual(sum(r['kind']=='decision' for r in rows), 5)
        points = [r for r in rows if r['kind']=='selection']
        self.assertEqual(len(points), 1)
        self.assertEqual((points[0]['bucket'], points[0]['rvol']), ('focus', 4))
        self.assertEqual(rows[-1]['kind'], 'stopped')
        self.assertEqual([r for r in rows if r['kind']=='cycle'][0]['focus']['symbols'], ['XYZ'])


if __name__ == '__main__':
    unittest.main()
