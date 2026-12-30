"""Bounded offline compression host based on pinned LEAN source contracts.

This is a staged Python host, not a claim of .NET ZIP byte-for-byte parity.
Actual ZIP content is processed with the Python standard library. Protected
relative paths, bounded memory, no shell commands, no external archives fetched.
"""
import io,re,csv,zipfile,warnings
from pathlib import Path,PurePosixPath
from types import SimpleNamespace as R
from tempfile import NamedTemporaryFile
import os

HERE=Path(__file__).resolve().parent;ROOT=HERE.parents[1]
METHODS={int(r['function'].split('_')[2]):r['function'] for r in csv.DictReader((ROOT/'RossLab/remaining_runtime2535.csv').open()) if r['path']=='Compression/Compression.cs'}
NUMBERS=(1,2,3,4,5,6,7,8,9,10,11,12,13,25,26,27,28,29,39,40)
METHODS={i:METHODS[i] for i in NUMBERS}
IDS={n:i for i,n in METHODS.items()}


def line_list(data):
    # StreamReader detects BOM and recognizes CR, LF, CRLF only.
    if data.startswith((b'\xff\xfe\x00\x00',b'\x00\x00\xfe\xff')):
        text=data.decode('utf-32',errors='replace')
    elif data.startswith((b'\xff\xfe',b'\xfe\xff')):
        text=data.decode('utf-16',errors='replace')
    else:text=data.decode('utf-8-sig',errors='replace')
    if not text:return []
    result=re.split(r'\r\n|\n|\r',text)
    if text.endswith(('\r','\n')):result.pop()
    return result


class CompressionHost:
    """Offline-only sandbox, regular ZIP entries; caller-owned trusted streams."""
    def __init__(self,root,*,offline=False,max_bytes=32*1024*1024,max_entries=10000):
        if offline is not True:raise PermissionError('offline=True required')
        self.root=Path(root).resolve(strict=True)
        if not self.root.is_dir():raise NotADirectoryError(self.root)
        if type(max_bytes) is not int or max_bytes<1 or type(max_entries) is not int or max_entries<1:raise ValueError('invalid limits')
        self.max_bytes=max_bytes;self.max_entries=max_entries
        self.errors=[]

    def _path(self,path):
        p=Path(path)
        if p.is_absolute() or '..' in p.parts:raise PermissionError('only contained paths')
        q=(self.root/p).resolve()
        if not q.is_relative_to(self.root):raise PermissionError('path escapes root')
        return q

    def _name(self,name):
        if (not isinstance(name,str) or not name or '\x00' in name or '\\' in name
            or name.endswith('/') or PurePosixPath(name).is_absolute() or '..' in PurePosixPath(name).parts
            or ':' in name):raise ValueError('unsupported archive entry name')
        return name

    def _payload(self,data):
        if not isinstance(data,(bytes,bytearray,memoryview)):raise TypeError('byte payload required')
        return bytes(data)

    def _pair(self,r):
        if isinstance(r,tuple) and len(r)==2:return r
        return r.Key,r.Value

    def _pairs(self,rows,reverse=False):
        if hasattr(rows,'items'):rows=rows.items()
        for r in rows:
            k,v=self._pair(r)
            yield (v,k) if reverse else (k,v)

    def _bounded_read(self,stream):
        chunks=[];n=0
        while True:
            b=stream.read(min(65536,self.max_bytes+1-n))
            if not b:break
            if not isinstance(b,bytes):raise TypeError('binary stream required')
            chunks.append(b);n+=len(b)
            if n>self.max_bytes:raise ValueError('stream size limit')
        return b''.join(chunks)

    def _load(self,stream):
        result=[];size=0
        with zipfile.ZipFile(stream,'r') as z:
            infos=z.infolist()
            if len(infos)>self.max_entries or sum(i.file_size for i in infos)>self.max_bytes:raise ValueError('archive expansion limit')
            for info in infos:
                # regular-containing archive scope. No directory/symlink extraction.
                if info.is_dir():raise ValueError('directory archive entries out of scoped host')
                with z.open(info) as entry:
                    data=self._bounded_read(entry)
                size+=len(data)
                if size>self.max_bytes:raise ValueError('archive expansion limit')
                result.append((self._name(info.filename),data))
        return result

    def _build(self,rows,level=None):
        target=io.BytesIO();size=0
        levels={'NoCompression':0,'Fastest':1,'Optimal':6,'SmallestSize':9,None:9}
        if level not in levels:raise ValueError('unknown compression level')
        compression=zipfile.ZIP_STORED if level=='NoCompression' else zipfile.ZIP_DEFLATED
        with zipfile.ZipFile(target,'w',compression=compression,compresslevel=levels[level]) as z:
            for i,(name,raw) in enumerate(rows):
                name=self._name(name);data=self._payload(raw);size+=len(data)
                if size>self.max_bytes or i>=self.max_entries:raise ValueError('archive size limit')
                with warnings.catch_warnings():
                    warnings.filterwarnings('ignore',message='Duplicate name:',category=UserWarning)
                    z.writestr(name,data)
        return target.getvalue()

    def _write_atomic(self,path,payload):
        final=self._path(path)
        with NamedTemporaryFile(dir=final.parent,prefix='.rosszip-',delete=False) as f:
            tmp=Path(f.name)
            try:f.write(payload);f.flush()
            except BaseException:
                tmp.unlink(missing_ok=True);raise
        try:os.replace(tmp,final)
        finally:tmp.unlink(missing_ok=True)

    def _file_rows(self,path):
        with self._path(path).open('rb') as f:return self._load(f)

    def _write_rows(self,path,rows,level):
        self._write_atomic(path,self._build(rows,level))

    def _mode(self,mode):
        if mode not in (None,'Create','Update'):raise ValueError('create/update mode only')
        return mode=='Update'

    def _stream_rows(self,target,update):
        if not update:return []
        target.seek(0,io.SEEK_END);n=target.tell();target.seek(0)
        return self._load(target) if n else []

    def _assign_stream(self,target,payload):
        # Seekable binary stream contract; leave current pointer at end.
        target.seek(0);target.write(payload);target.truncate()

    def _zip_data(self,n,path,*args):
        try:
            if n==1:
                rows=((k,v.encode('utf-8')) for k,v in self._pairs(args[0]));level='NoCompression'
            elif n==2:
                rows=self._pairs(args[0]);level='Optimal'
            else:
                entry,lines=args
                rows=[(entry,''.join(('' if x is None else x)+'\n' for x in lines).encode('utf-8'))];level='Optimal'
            self._write_rows(path,rows,level);return True
        except Exception as e:self.errors.append(type(e).__name__);return False

    def _append(self,path,entry,data,override):
        try:
            p=self._path(path);self._name(entry)
            old=self._file_rows(path) if p.exists() else []
            if any(name==entry for name,_ in old) and not override:return False
            # GetEntry returns first duplicate, which is the one removed by LEAN.
            idx=next((i for i,(name,_) in enumerate(old) if name==entry),None)
            if idx is not None:del old[idx]
            if callable(data):
                target=io.BytesIO();data(target);payload=target.getvalue()
            else:payload=self._payload(data)
            self._write_rows(path,old+[(entry,payload)],'Optimal')
            return True
        except Exception as e:self.errors.append(type(e).__name__);return False

    def _unzip_text(self,stream,codec=None):
        data={}
        try:
            for name,raw in self._load(stream):
                val=raw.decode(codec or 'ascii',errors='replace')
                if codec is None or codec.lower()=='ascii':val=val.replace('\ufffd','?')
                data[name]=val
        except Exception as e:self.errors.append(type(e).__name__)
        finally:stream.close()
        return data

    def _zip_bytes(self,target,rows,mode=None,compressionLevel=None):
        old=self._stream_rows(target,self._mode(mode))
        self._assign_stream(target,self._build(old+list(self._pairs(rows,reverse=True)),compressionLevel))

    def _zip_streams(self,target,rows,mode=None,compressionLevel=None,leaveStreamOpen=False):
        try:
            update=self._mode(mode);old=self._stream_rows(target,update)
            for name,src in self._pairs(rows):
                if update:
                    idx=next((i for i,(key,_) in enumerate(old) if key==name),None)
                    if idx is not None:del old[idx]
                old.append((name,self._bounded_read(src)))
                if len(old)>self.max_entries or sum(len(data) for _,data in old)>self.max_bytes:raise ValueError("archive size limit")
            self._assign_stream(target,self._build(old,compressionLevel))
        finally:
            if not leaveStreamOpen:target.close()

    def _unzip_stream(self,stream):
        try:
            for name,data in self._load(stream):yield R(Key=name,Value=line_list(data))
        finally:stream.close()

    def _read_lines(self,path,firstEntryOnly=False):
        f=self._path(path).open('rb')
        try:
            for name,data in self._load(f):
                yield R(Key=name,Value=line_list(data))
                if firstEntryOnly:return
        finally:f.close()

    def call(self,identity,*args,**kwargs):
        n=IDS[identity]
        if n in (1,2,3):return self._zip_data(n,*args,**kwargs)
        if n in (4,5,6):
            path,entry,data,*rest=args
            override=rest[0] if rest else kwargs.get('overrideEntry',False)
            if n==4:data=data.encode('utf-8')
            return self._append(path,entry,data,override)
        if n==7:
            return self._unzip_text(io.BytesIO(args[0]),*args[1:],**kwargs)
        if n==8:return self._unzip_text(*args,**kwargs)
        if n==9:
            raw,name=args
            target=io.BytesIO();self._zip_bytes(target,[(raw,name)])
            return target.getvalue()
        if n==10:
            target,raw,name,*rest=args
            return self._zip_bytes(target,[(raw,name)],*rest,**kwargs)
        if n==11:return self._zip_bytes(*args,**kwargs)
        if n==12:
            path,rows,*rest=args
            mode=rest[0] if rest else kwargs.get('mode')
            compressionLevel=rest[1] if len(rest)>1 else kwargs.get('compressionLevel')
            p=self._path(path)
            update=self._mode(mode)
            if update and p.exists() and p.stat().st_size>self.max_bytes*2:raise ValueError('compressed size limit')
            data=p.read_bytes() if update and p.exists() else b''
            target=io.BytesIO(data)
            self._zip_streams(target,rows,mode,compressionLevel,True)
            self._write_atomic(path,target.getvalue());target.close()
            return
        if n==13:return self._zip_streams(*args,**kwargs)
        if n==25:
            if not self._path(args[0]).exists():self.errors.append('FileNotFound');return iter(())
            return self._read_lines(args[0])
        if n==26:return self._unzip_stream(*args,**kwargs)
        if n==27:
            if not self._path(args[0]).exists():self.errors.append('FileNotFound');return []
            try:
                g=self._read_lines(args[0],True)
                try:return next(g).Value
                finally:g.close()
            except Exception as e:self.errors.append(type(e).__name__);return []
        if n==28:return self._read_lines(*args,**kwargs)
        if n==29:
            # Explicit host entry boundary; close entry stream even on failure.
            with args[0].Open() as f:return line_list(self._bounded_read(f))
        if n==39:
            with self._path(args[0]).open('rb') as f:
                # ZipFile validates each entry CRC using read; bounded for host.
                try:self._load(f)
                except zipfile.BadZipFile:return False
                return True
        if n==40:
            with zipfile.ZipFile(self._path(args[0]),'r') as z:return z.namelist()
        raise AssertionError(identity)
