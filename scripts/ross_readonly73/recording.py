"""Private collection journal -> verified 15-minute ZIPs -> four-hour upload ZIPs."""
from collections import Counter
from datetime import datetime, timezone
from pathlib import PurePosixPath
import hashlib
import json
import os
import re
import zipfile

UTC = timezone.utc
TOKEN = re.compile(r"[A-Za-z0-9._-]{1,90}")
RESERVED = re.compile(rb'(?i)\b(?:DUK?|U|F|I)\d{4,}\b')
SIDECAR = re.compile(r"mdc/(?:skipped_[a-f0-9]{16}\.json|[0-9]{8}T[0-9]{6}Z_[a-f0-9]{16}/(?:coverage\.json|entry_evidence\.csv|entry_health\.json|(?:selection|expansion)79(?:\.csv|_health\.json)))")


def public_status(report):
    """No positions, account, cash, exception text or user paths in upload metadata."""
    fields = {}
    for key in ('status', 'reason', 'stage', 'sdk', 'storage', 'error_site', 'shutdown', 'data_coverage'):
        value = report.get(key)
        if isinstance(value, str) and TOKEN.fullmatch(value) and not RESERVED.search(value.encode()):
            fields[key] = value
    for key in ('blocked_writes', 'broker_connections_attempted', 'errno', 'winerror'):
        if type(report.get(key)) is int:
            fields[key] = report[key]
    if 'cleanup_verified' in report:
        fields['cleanup_verified'] = report['cleanup_verified'] is True
    return fields


def as_json(item):
    return json.dumps(item, sort_keys=True, allow_nan=False, indent=2).encode('utf-8')


def digest(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def publish(path, writer, compression=zipfile.ZIP_DEFLATED):
    """Leave a completed archive untouched if building its replacement fails."""
    temp = path.with_suffix('.partial')
    try:
        with zipfile.ZipFile(temp, 'x', compression=compression, allowZip64=True) as archive:
            writer(archive)
        with zipfile.ZipFile(temp) as checked:
            if checked.testzip() is not None:
                raise ValueError('ZIP_CRC')
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


class Capture:
    def __init__(self, base, run, start, revision, *, native_review=None):
        self.native_review = native_review
        self.base = base
        self.run = run
        self.parts = run / 'segments'
        self.out = base / 'Uploads_4h'
        for folder in (self.parts, self.out):
            if folder.is_symlink() or getattr(folder, 'is_junction', lambda: False)():
                raise ValueError("UNSAFE_OUTPUT_DIRECTORY")
            folder.mkdir(exist_ok=True)
        self.start = start
        self.revision = revision
        self.since = start
        self.group = []
        self.pending = {}
        self.workers = {}
        self.index = 0

    def track(self, worker):
        self.workers[worker] = 0

    def add_review(self, outputs):
        for name, payload in outputs.items():
            if (not SIDECAR.fullmatch(name) or not isinstance(payload, bytes)
                    or RESERVED.search(payload) or len(payload) > 32*1024*1024):
                raise ValueError('UNSAFE_REVIEW')
        self.pending.update(outputs)

    def due(self, now):
        return now.timestamp() // 900 > self.since.timestamp() // 900

    def seal(self, now, reports, *, final=False, state='RUNNING'):
        """One writer. Never advance offsets until commit. Retain a split line for the next part."""
        number = self.index + 1
        path = self.parts / f'{number:05d}_{self.since:%Y%m%dT%H%M%SZ}.zip'
        metrics = Counter()
        phases = Counter()
        offsets = {}
        manifest = dict(schema='ross73.v1', source=self.revision, client=73, mdc_client=71,
                        mode='READ_ONLY', execution_allowed=False, overnight_venue_verified=False,
                        opened=self.since.isoformat(), sealed=now.isoformat(), final=final,
                        state=state, finished_workers=reports, mdc_files=len(self.pending))

        def write(z):
            with z.open('events.jsonl', 'w', force_zip64=True) as dest:
                for folder, offset in self.workers.items():
                    file = folder / 'events.jsonl'
                    if not file.exists():
                        if offset:
                            raise ValueError('MISSING_JOURNAL')
                        continue
                    if file.is_symlink():
                        raise ValueError('UNSAFE_JOURNAL')
                    with file.open('rb') as stream:
                        limit = os.fstat(stream.fileno()).st_size
                        if limit < offset:
                            raise ValueError('SHORT_JOURNAL')
                        stream.seek(offset)
                        while stream.tell() < limit:
                            line = stream.readline(min(limit-stream.tell(), 131072))
                            if not line.endswith(b'\n'):
                                if len(line) >= 131072:
                                    raise ValueError('OVERSIZE_EVENT')
                                metrics['incomplete_tail'] += 1
                                break
                            event = json.loads(line)
                            if RESERVED.search(line) or not isinstance(event, dict):
                                raise ValueError('UNSAFE_EVENT')
                            metrics[event['kind']] += 1
                            phases[event['phase']] += 1
                            if event['kind'] == 'selection' and self.native_review is not None:
                                event['engine1_review'] = self.native_review(event)
                                event['execution_allowed'] = False
                            event['worker'] = folder.name
                            dest.write(json.dumps(event, allow_nan=False, separators=(',', ':')).encode() + b'\n')
                            offset = stream.tell()
                        offsets[folder] = offset
            for name, data in self.pending.items():
                z.writestr(str(PurePosixPath(name)), data)
            manifest.update(events=dict(metrics), phases=dict(phases))
            z.writestr('coverage.json', as_json(manifest))

        publish(path, write)
        self.workers.update(offsets)
        self.pending.clear()
        self.index = number
        self.group.append(path)
        crossed = int(now.timestamp()//14400) != int(self.since.timestamp()//14400)
        self.since = now
        if crossed or final:
            self.bundle(final)
        print('Saved', path.name, 'events', dict(metrics), 'MDC files', manifest['mdc_files'], flush=True)
        return path

    def bundle(self, final):
        files = list(self.group)
        if not files:
            return
        path = self.out / f'Ross73_{self.run.name}_{files[0].name[:-4]}_{self.since:%Y%m%dT%H%M%SZ}.zip'
        def write(z):
            index = []
            for part in files:
                index.append(dict(name=part.name, sha256=digest(part)))
                z.write(part, part.name)
            z.writestr('manifest.json', as_json(dict(files=index, final=final, execution_allowed=False)))
        publish(path, write, zipfile.ZIP_STORED)
        self.group.clear()
        print('Upload ZIP', path, flush=True)
        return path
