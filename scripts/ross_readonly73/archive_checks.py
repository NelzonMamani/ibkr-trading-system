"""Simulate reconnects, cutoffs and interruption without a TWS session."""
import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parent))
import continuous as c
from recording import Capture, digest, publish, public_status


class Archives(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.run = self.base/'run'
        self.run.mkdir()
        self.first = datetime(2026,12,29,23,45,tzinfo=timezone.utc)
        self.capture = Capture(self.base, self.run, self.first, 'fixed')
        self.folder = self.run/'worker'
        self.folder.mkdir()
        self.events = self.folder/'events.jsonl'
        self.capture.track(self.folder)
        self.line = b'{"kind":"quote","phase":"AH","seq":10}\n'
        self.good = dict(status='READ_ONLY_COMPLETED', source='fixed', mode='READ_ONLY',
                         client=73, mdc_client=71, paper_ready=False, blocked_writes=0,
                         cleanup_verified=True, mutations={'place':0, 'modify':0, 'cancel':0},
                         read_only_guards='PASS', paper_account_matched=True,
                         broker_connections_attempted=1, shutdown='HOOKS_COMPLETE_AND_DISCONNECTED')

    def test_partial_record_and_midnight(self):
        self.events.write_bytes(self.line + self.line[:11])
        end = self.first + timedelta(minutes=15)
        self.assertTrue(self.capture.due(end))
        part = self.capture.seal(end, {})
        with zipfile.ZipFile(part) as arc:
            self.assertEqual(len(arc.read('events.jsonl').splitlines()), 1)
            self.assertEqual(json.loads(arc.read('coverage.json'))['events']['incomplete_tail'],1)
        with self.events.open('ab') as stream:
            stream.write(self.line[11:])
        part2 = self.capture.seal(end+timedelta(seconds=45), {}, final=True)
        with zipfile.ZipFile(part2) as arc:
            self.assertEqual(len(arc.read('events.jsonl').splitlines()),1)
        self.assertEqual(len(list(self.capture.out.glob('*.zip'))),2)

    def test_entry_reports_and_native_annotation(self):
        self.capture.native_review = lambda row: "UNKNOWN"
        self.events.write_bytes(b'{"kind":"selection","phase":"AH","seq":1}\n')
        prefix = 'mdc/20261229T234500Z_0123456789abcdef/'
        reports = {prefix+'entry_evidence.csv': b'symbol,execution_allowed\n',
                   prefix+'entry_health.json': b'{"execution_allowed":false}'}
        self.capture.add_review(reports)
        with self.assertRaises(ValueError):
            self.capture.add_review({prefix+'entry_raw.csv': b'private'})
        part = self.capture.seal(self.first+timedelta(seconds=2), {})
        with zipfile.ZipFile(part) as archive:
            row = json.loads(archive.read('events.jsonl'))
            self.assertEqual(row['engine1_review'], 'UNKNOWN')
            self.assertIs(row['execution_allowed'], False)
            for name, data in reports.items():
                self.assertEqual(archive.read(name), data)

    def test_allowlist_and_integrity(self):
        self.events.write_bytes(self.line)
        (self.folder/'runtime.sqlite3').write_bytes(b'private')
        (self.folder/'report.json').write_bytes(b'private')
        (self.folder/'private').mkdir()
        (self.folder/'private'/'logs.txt').write_bytes(b'private')
        name = 'mdc/20261229T234500Z_0123456789abcdef/coverage.json'
        self.capture.add_review({name:b'{}'})
        for bad in ['../bad', 'mdc/bad/coverage.json', 'mdc/../bad', 'private/logs.txt']:
            with self.assertRaises(ValueError):
                self.capture.add_review({bad:b'{}'})
        report = public_status(dict(self.good, sensitive='private',reason='DUK12345'))
        self.assertNotIn('sensitive',report)
        self.assertNotIn('reason',report)
        part = self.capture.seal(self.first+timedelta(seconds=2),{'worker':report}, final=True)
        with zipfile.ZipFile(next(self.capture.out.glob('*.zip'))) as arc:
            self.assertIsNone(arc.testzip())
            self.assertEqual(json.loads(arc.read('manifest.json'))['files'][0]['sha256'],digest(part))
            with zipfile.ZipFile(io.BytesIO(arc.read(part.name))) as inner:
                self.assertEqual(set(inner.namelist()),{'events.jsonl','coverage.json',name})
                self.assertNotIn(b'private',inner.read('coverage.json'))

    def test_storage_failure_is_atomic(self):
        path = self.run/'final.zip'
        path.write_bytes(b'previous')
        def crash(z):
            z.writestr('abc',b'one')
            raise OSError('simulated storage loss')
        with self.assertRaises(OSError):
            publish(path,crash)
        self.assertEqual(path.read_bytes(),b'previous')
        self.assertFalse(path.with_suffix('.partial').exists())

    def test_suspect_record_not_exported(self):
        self.events.write_bytes(b'{"kind":"quote","phase":"AH","symbol":"DUK12345"}\n')
        with self.assertRaises(ValueError):
            self.capture.seal(self.first,{},final=True)
        self.assertFalse(list(self.capture.out.glob('*.zip')))
        self.assertEqual(self.capture.workers[self.folder],0)

    def test_retry_is_narrow(self):
        self.assertEqual(c.disposition(self.good,0,'fixed'),'ROTATE')
        for reason in c.RETRY:
            data = dict(self.good,status='BLOCKED',reason=reason)
            self.assertEqual(c.disposition(data,2,'fixed'),'BACKOFF')
            for key, value in [('client',71),('source','other'),('blocked_writes',1),
                               ('mode','LIVE'),('paper_ready',True),('read_only_guards','FAIL'),
                               ('cleanup_verified',False),('mutations',{}),
                               ('mutations',dict(place=0,modify=1,cancel=0))]:
                self.assertEqual(c.disposition({**data,key:value},2,'fixed'),'BLOCKED')
        for reason in ('IBKR_326','IBKR_162','MONITOR_ERROR','ACCOUNT_MISSING_AMBIGUOUS_OR_WRONG'):
            self.assertEqual(c.disposition(dict(self.good,status='BLOCKED',reason=reason),2,'fixed'),'BLOCKED')
        self.assertEqual(c.disposition({},3,'fixed'),'BLOCKED')

    def test_reconnect_new_worker_then_operator_stop(self):
        stop = threading.Event()
        seen = []
        def launch(root, here, env, folder, request):
            seen.append(folder)
            (folder/'events.jsonl').write_bytes(self.line)
            data = self.good.copy()
            if len(seen)==1:
                data.update(status='BLOCKED', reason='TRANSPORT_LOST')
                code = 2
            else:
                stop.set()
                code = 0
            (folder/'report.json').write_text(json.dumps(data))
            return Mock(poll=lambda:code,returncode=code)
        with patch.object(c,'launch_worker',launch),patch.object(c.shutil,'disk_usage',return_value=Mock(free=2**34)), \
                patch.object(c,'now',return_value=self.first),patch.object(c.time,'monotonic',side_effect=range(0,2000,60)):
            self.assertEqual(c.run_session(self.capture,None,None,lambda _: {},'dummy',stop,Mock()),0)
        self.assertEqual(len(seen),2)
        with zipfile.ZipFile(next(self.capture.parts.glob('*.zip'))) as arc:
            self.assertEqual(len(arc.read('events.jsonl').splitlines()),2)
            self.assertEqual(json.loads(arc.read('coverage.json'))['state'],'STOPPED')


if __name__ == '__main__':
    unittest.main()
