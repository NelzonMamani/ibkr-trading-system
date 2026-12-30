"""Independent source-contract verification. No native execution in M2536."""
from pathlib import Path
from zipfile import ZipFile, ZIP_STORED, ZIP_DEFLATED
from tempfile import TemporaryDirectory
from types import SimpleNamespace as R
from collections import Counter
import hashlib,io,random,json,csv,os
from host import CompressionHost,METHODS,ROOT
H=Path(__file__).resolve().parent;P=H.parent/'core2535_compress'


def read_independent(z):
    with ZipFile(z) as f:
        assert f.testzip() is None
        rows=[]
        for x in f.infolist():
            with f.open(x) as s:rows.append((x.filename,s.read()))
        return rows


def reject(exc,f,*a):
    try:f(*a)
    except exc:return
    raise AssertionError('expected rejection '+exc.__name__)


def run():
    source=(P/'Compression.cs.reference').read_bytes()
    digest=hashlib.sha1(b'blob '+str(len(source)).encode()+b'\0'+source).hexdigest()
    provenance=json.loads((P/'provenance.json').read_text())
    assert provenance['sources']['Compression/Compression.cs']['git_blob_sha1']==digest==provenance['sources']['Compression/Compression.cs']['pinned_tree_blob_sha1']
    rows=list(csv.DictReader((ROOT/'port/third_party/lean/structured/index.csv').open()))
    idx={r['function']:r for r in rows}
    assert set(METHODS.values())<set(idx)
    for n in METHODS.values():assert idx[n]['path']=='Compression/Compression.cs'
    cases=Counter()
    with TemporaryDirectory() as tmp:
        base=Path(tmp);root=base/'sandbox';root.mkdir();outside=base/'outside.zip';outside.write_bytes(b'sentinel')
        reject(PermissionError,CompressionHost,root)
        host=CompressionHost(root,offline=True)
        def C(n,*a,**k):
            result=host.call(METHODS[n],*a,**k);cases[METHODS[n]]+=1;return result
        rng=random.Random(2536)
        for i in range(80):
            s='record '+str(i)+' é\u2603';raw=rng.randbytes((i*539)%18000)
            # Exact bytes, entry name and order validated by independent raw ZIP API.
            path=root/'data.zip'
            assert C(1,'data.zip',{'first.txt':s,'empty':''})
            assert read_independent(path)==[('first.txt',s.encode()),('empty',b'')]
            assert C(2,'data.zip',[('raw',raw),('a/second',b'')])
            assert read_independent(path)==[('raw',raw),('a/second',b'')]
            assert C(3,'data.zip','lines',['a','',s,None])
            assert read_independent(path)==[('lines',('a\n\n'+s+'\n\n').encode())]
            assert C(4,'data.zip','str',s)
            assert C(5,'data.zip','raw',raw)
            assert C(6,'data.zip','writer',lambda f:f.write(b'abc'))
            prior=path.read_bytes()
            assert not C(4,'data.zip','str','must not overwrite')
            assert path.read_bytes()==prior
            assert C(4,'data.zip','str','overwritten',True)
            assert C(5,'data.zip','raw',raw[::-1],True)
            assert read_independent(path)==[('lines',('a\n\n'+s+'\n\n').encode()),('writer',b'abc'),('str',b'overwritten'),('raw',raw[::-1])]
            assert C(39,'data.zip') and C(40,'data.zip')==['lines','writer','str','raw']
            # Text decode, BOM and newline semantics, empty lines.
            p=C(9,s.encode(),'text')
            assert read_independent(io.BytesIO(p))==[('text',s.encode())]
            dt=C(7,p);assert dt=={'text':''.join(chr(x) if x<128 else '?' for x in s.encode())}
            f=io.BytesIO(p);assert C(8,f,'utf-8')=={'text':s} and f.closed
            t=io.BytesIO();C(10,t,raw,'z');assert not t.closed
            assert read_independent(t)==[('z',raw)]
            C(11,t,[(b'abc','z'),(b'', 'b')],'Update','NoCompression')
            assert read_independent(t)==[('z',raw),('z',b'abc'),('b',b'')]
            q=io.BytesIO();input1=io.BytesIO(b'abcX')
            input1.seek(3)
            C(13,q,[('one',input1),('two',io.BytesIO(raw))],None,'Fastest',True)
            assert not q.closed and not input1.closed
            assert read_independent(q)==[('one',b'X'),('two',raw)]
            C(13,q,[('one',io.BytesIO(b'other'))],'Update',None,True)
            assert read_independent(q)==[('two',raw),('one',b'other')]
            C(12,'streams.zip',[('a',io.BytesIO(raw)),('b',io.BytesIO(b'abc'))],None)
            C(12,'streams.zip',[('a',io.BytesIO(b'replace'))],'Update')
            assert read_independent(root/'streams.zip')==[('b',b'abc'),('a',b'replace')]
            assert C(3,'read.zip','uno',['alpha','',s])
            C(5,'read.zip','dos',b'line1\rline2\r\nline3\nlast')
            expected=[('uno',['alpha','',s]),('dos',['line1','line2','line3','last'])]
            assert [(x.Key,x.Value) for x in C(25,'read.zip')]==expected
            st=io.BytesIO((root/'read.zip').read_bytes())
            iterator=C(26,st);assert [(x.Key,x.Value) for x in iterator]==expected and st.closed
            assert C(27,'read.zip')==expected[0][1]
            assert [(x.Key,x.Value) for x in C(28,'read.zip',True)]==expected[:1]
            b=io.BytesIO('alpha\u000cZ\n'.encode('utf-16'))
            assert C(29,R(Open=lambda:b))==['alpha\u000cZ'] and b.closed
        # Ownership and bounds, explicit security exceptions/controlled failure.
        f=io.BytesIO();C(13,f,[('x',io.BytesIO(b'x'))]);assert f.closed
        assert C(27,'missing.zip')==[] and list(C(25,'missing.zip'))==[]
        assert not C(1,'../outside.zip',{'x':'bad'}) and outside.read_bytes()==b'sentinel'
        assert not C(1,'bad.zip',{'../escape':'bad'}) and not (root/'bad.zip').exists()
        (root/'escape.zip').symlink_to(outside)
        assert not C(1,'escape.zip',{'x':'bad'}) and outside.read_bytes()==b'sentinel'
        d=CompressionHost(root,offline=True,max_bytes=4,max_entries=2)
        reject(ValueError,d.call,METHODS[9],b'12345','x')
        d.call(METHODS[1],'limited.zip',{'x':'12'})
        reject(ValueError,d.call,METHODS[11],io.BytesIO(),[(b'12','a'),(b'2','b'),(b'1','c')])
        p=io.BytesIO()
        with ZipFile(p,'w',compression=ZIP_STORED) as z:z.writestr('test','123456')
        p.seek(0)
        assert d.call(METHODS[8],p)=={} and p.closed
        # CRC case: mutate stored payload, not central directory.
        f=root/'crc.zip'
        with ZipFile(f,'w',compression=ZIP_STORED) as z:z.writestr('test','uniquepayload123')
        f.write_bytes(f.read_bytes().replace(b'uniquepayload123',b'uniquepayload456',1))
        assert not C(39,'crc.zip')
    assert set(cases)==set(METHODS.values()) and min(cases.values())>=80
    return dict(scope='Staged bounded offline compression host, independent source-contract tests with real Python ZIP bytes/content/CRC, file ordering, append versus overwrite, stream ownership, newline and BOM handling, missing/limited/corrupt input, containment. Pinned native source validated but native C# methods not rerun; no original or native parity credit.',source_sha=digest,states=sum(cases.values()),source_contract_calls=dict(cases),mismatches=0,native_credit=False,execution_allowed=False)

if __name__=='__main__':print(json.dumps(run(),sort_keys=True,separators=(',',':')))
