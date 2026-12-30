"""Reconcile native M2535 receipts that were previously unverified in Python."""
from pathlib import Path
from types import SimpleNamespace as R
from collections import Counter
from zipfile import ZipFile
import sys, json, hashlib, inspect, re, csv
HERE=Path(__file__).resolve().parent;ROOT=HERE.parents[1];sys.path.insert(0,str(ROOT/'port'))
from third_party.lean.structured import runtime as rt
from third_party.lean.structured import common_5 as cm
from third_party.lean.structured import common_a as ca
from third_party.lean.structured import common_e as ce
from host import Command,JArray,JObject,CallbackHost,AsciiInsensitiveStorage,UnsupportedKey
import staged
P=HERE.parent/'tool2535a_commands';D=HERE.parent/'tool2535a_dto'
F={n:getattr(cm,'cs_502eee25324a_'+str(n)+'_'+name) for n,name in enumerate(('SetPropertyMethodInfo','GetPropertyMethodInfo','_storage','GetMetaObject','SetProperty','GetProperty','Run','ToString','SerializableDynamicMetaObject','GetDynamicMemberNames'))}
S0=ce.cs_e028a3b7e60e_0_StatisticsIndices
S1=ce.cs_e028a3b7e60e_1_StatisticNames
CB=ca.cs_a5581e774ad9_5_TryGetCallbackCommand
orig={f.__name__:f for n,f in F.items() if n!=6}
orig.update({f.__name__:f for f in (S1,CB)})
stages={n:getattr(staged,n) for n in (F[2].__name__,S1.__name__,CB.__name__)}
normal={n:f for n,f in orig.items() if n not in stages}

def source_integrity(directory):
    p=directory/'sources.zip';blobs=json.loads((directory/'source_blobs.json').read_text())
    assert blobs['commit']=='b8e3449b351389bdec58cd12b4c8995c02cef98e'
    with ZipFile(p) as z:
        assert set(z.namelist())==set(blobs['git_blobs'])
        for n,sha in blobs['git_blobs'].items():
            b=z.read(n);assert hashlib.sha1(b'blob '+str(len(b)).encode()+b'\0'+b).hexdigest()==sha,n
    return {name:hashlib.sha256((directory/name).read_bytes()).hexdigest()
            for name in ('golden.txt','sources.zip','source_blobs.json')}

class FixtureDerived(Command):
    _public_fields=('Field',)
    _public_properties=('Property',)

    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.Field=42
    @property
    def Property(self):return 'property'


class FixtureParser(JObject):
    @classmethod
    def Parse(cls,payload):
        if payload=='callback':return cls({'ID':'callback-id','$TYPE':'type'})
        if payload=='empty':return cls({})
        raise ValueError('bad payload')


def fmt(v):
    if v is None:return '~'
    if isinstance(v,bool):return '1' if v else '0'
    if isinstance(v,dict):return '{'+','.join(k+'='+fmt(x) for k,x in sorted(v.items()))+'}'
    if isinstance(v,(tuple,list)):return '['+','.join(map(fmt,v))+']'
    return str(v)


def fixture_command(i):
    return (FixtureDerived if i%2==0 else Command)('provided' if i%3==0 else None,offline=True,serializer=lambda x:'serialized')


def run():
    source_hash={p.name:source_integrity(p) for p in (P,D)}
    calls=Counter();code={f.__code__:n for n,f in dict(normal,**stages).items()}
    def profile(frame,event,value):
        if event=='call' and frame.f_code in code: calls[code[frame.f_code]]+=1
    def E(expected,observed,line):assert expected==[fmt(v) for v in observed],(line,expected,observed)
    sys.setprofile(profile)
    states=0
    try:
        for l in (P/'golden.txt').read_text().splitlines():
            q=l.split('|');tag=q[0]
            if tag=='reflection':
                c=fixture_command(0)
                E(q[1:],[c.SetPropertyMethodInfo.Name,c.GetPropertyMethodInfo.Name],l)
            elif tag=='command':
                i=int(q[1]);c=fixture_command(i)
                val=(None if i%4==0 else i if i%4==1 else JArray([i,'test']) if i%4==2 else JObject({'x':i}))
                result=c.SetProperty('name',val)
                E(q[2:],[result,c.GetProperty('NAME'),c.GetProperty('Property'),c.GetProperty('Field'),c.GetProperty('field'),c.ToString(),c._storage.Keys],l)
            elif tag=='meta':
                i=int(q[1]);c=fixture_command(i);c.SetProperty('name',i)
                obj=object();meta=c.GetMetaObject(obj)
                assert meta.Expression is obj
                E(q[2:],[meta.Value is c,meta.Set.Name,meta.Get.Name,sorted(meta.GetDynamicMemberNames())],l)
            elif tag=='callback':
                i=int(q[1]);p=[None,'','callback','empty','bad'][i%5];c=CallbackHost(offline=True,parser=FixtureParser)
                r=c.parse(p)
                E(q[2:],[r.Id,r.Type,r.Payload,c.errors] if r is not None else [None,None,None,c.errors],l)
            else:continue
            states+=1
        with ZipFile(D/'sources.zip') as z:src=z.read('Common/Statistics/PerformanceMetrics.cs').decode('utf-8-sig')
        perf=R(**dict(re.findall(r'public const string (\w+)\s*=\s*"([^"]*)";',src)))
        stats=S0(R(PerformanceMetrics=perf))
        for l in (D/'golden.txt').read_text().splitlines():
            q=l.split('|')
            if q[0]=='statistics':
                E([q[2]],[','.join(stages[S1.__name__](R(StatisticsIndices=stats)))],l)
                states+=1
    finally:sys.setprofile(None)
    assert states==58 and set(calls)==set(orig),(states,calls)
    backlog={r['function'] for r in csv.DictReader((ROOT/'RossLab/remaining_runtime2535.csv').open()) if r['priority'].startswith('P2')}
    assert set(orig)<=backlog
    scope='Original generated command metadata, passive property set/get, declared derived field/property fallback, object wrapper conversion, metaobject construction/member enumeration and string rendering matched saved exact pinned native fixture. Actual domain host limited to printable ASCII dictionary keys, explicit registered fields/properties and controlled fixture JSON serialization. Three staged repairs (case comparer, callback token conversion, statistics ordering) scoped replay only. No execution, integration into production, Unicode CLR equality or dynamic binder parity.'
    return ({'scope':scope,'states':states,'calls':{n:calls[n] for n in sorted(normal)},'mismatches':0,
             'native_reference_hashes':source_hash,'execution_allowed':False},
            {'scope':scope,'states':states,'mismatches':0,'execution_allowed':False,
             'methods':{n:{'calls':calls[n], 'normal_returns':calls[n], 'module':orig[n].__module__.split('.')[-1],
                         'source_sha256':hashlib.sha256(inspect.getsource(orig[n]).encode()).hexdigest(),
                         'staged_sha256':hashlib.sha256(inspect.getsource(stages[n]).encode()).hexdigest()}
                        for n in sorted(stages)}})


if __name__=='__main__':
    a,b=run()
    print(json.dumps(b if '--staged' in sys.argv else a,sort_keys=True,separators=(',',':')))
