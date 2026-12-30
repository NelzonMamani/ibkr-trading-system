"""Explicit Python type registry and fake assembly/MEF catalog contract tests."""
import inspect,hashlib,json,sys
from pathlib import Path
from types import SimpleNamespace as N
from threading import RLock
HERE=Path(__file__).resolve().parent;sys.path[:0]=[str(HERE),str(HERE.parents[1]/'port')]
from generate import F,render
import composer as c
from third_party.lean.structured import common_8, runtime as rt
assert (HERE/'composer.py').read_text()==render()
class Generic:
    def __init__(self,f):self.f=f
    def __getitem__(self,t):return self.f
class CLRType(type):
    def IsAssignableFrom(self,t):return issubclass(t,self)
    def MatchesTypeName(self,n):return n in (self.__name__,'Namespace.'+self.__name__,'Namespace.'+self.__name__+', TestAssembly')
    def GetInterfaces(self):return rt.Seq(x for x in self.__bases__ if getattr(x,'_interface',False))
    @property
    def GetCustomAttribute(self):return Generic(lambda:object() if getattr(self,'_inherited',False) else None)
class Interface(metaclass=CLRType):
    _interface=True;_inherited=True
class Interface2(metaclass=CLRType):
    _interface=True;_inherited=True
class NoExport(metaclass=CLRType):
    _interface=True;_inherited=False
class First(Interface,Interface2,NoExport):
    _interface=False
    def GetType(self):return type(self)
class Second(Interface,Interface2):
    _interface=False
    def GetType(self):return type(self)
class Other(metaclass=CLRType):pass
class Failure(Exception):
    @property
    def Message(self):return str(self)
    def ToString(self):return 'failure:'+str(self)
    def GetType(self):return N(Name=type(self).__name__)
class ReflectionFailure(Failure):
    def __init__(self):super().__init__('reflection');self.LoaderExceptions=[Failure('one'),Failure('two')];self.InnerException=Failure('inner')
class Abort(Failure):pass
class CompPart:
    def __init__(self,t,events):self.t=t;self.events=events;self.ExportDefinitions=rt.Seq([N(ContractName='unrelated'),N(ContractName='Interface')])
    def CreatePart(self):
        self.events.append('part:'+self.t.__name__)
        def v(d):assert d.ContractName=='Interface';self.events.append('export');return self.t()
        return N(GetExportedValue=v)
def resolve_case(seed,fn):
    ev=[];state=seed%8
    ex=rt.Map()
    existing=First()
    if state in (0,1,2):ex[Interface]=rt.Seq([existing])
    if state==2:ex[Interface2]=rt.Seq([existing])
    if state in (3,4):ex[Interface2]=rt.Seq()
    selections=rt.Seq([Other,First,Second]) if state in (0,1,2,3,4) else rt.Seq([Other])
    cat=rt.Seq([CompPart(Other,ev),CompPart(Second,ev)])
    if state==7:cat=rt.Seq()
    def activate(t):
        ev.append('activate:'+t.__name__)
        if seed%11==0: raise ReflectionFailure()
        return t()
    ctx=N(T=Interface,_exportedValues=ex,_exportedValuesLockObject=RLock(),IEnumerable=rt.Seq,IList=rt.Seq,
        Enumerable=N(Empty=Generic(rt.Seq)),_exportedTypes=selections,_composableParts=cat,
        ReflectionModelServices=N(GetPartType=lambda part:N(Value=part.t)),
        AttributedModelServices=N(GetContractName=lambda t:t.__name__),InheritedExportAttribute=object,
        Activator=N(CreateInstance=activate),ReflectionTypeLoadException=ReflectionFailure,Log=N(Error=lambda x:ev.append('log:'+str(x))))
    ctx.GetParts=Generic(lambda:common_8.cs_8cce60ba5600_9_GetParts(ctx))
    name=('First' if state==0 else 'Second' if state in (1,2,3,4,5,6) else 'Missing')
    if seed%3==1:name='Namespace.'+name
    if seed%3==2:name='Namespace.'+name+', TestAssembly'
    force=state!=1
    try:out=fn(ctx,name,force);status='ok'
    except (ReflectionFailure,ValueError) as e:status=type(e).__name__;out=None
    except Exception as e:status='unexpected:'+type(e).__name__;out=None
    return status,out,ctx,ev,existing
def resolve_oracle(seed,fn):
    status,out,ctx,ev,old=resolve_case(seed,fn);state=seed%8
    if state in (0,1):
        assert status=='ok' and out is old and not ev and len(ctx._exportedValues[Interface])==1
    elif state==7:
        assert status=='ValueError' and out is None and not ev
    elif state in (2,3,4) and seed%11==0:
        assert status=='ReflectionFailure' and ev==['activate:Second','log:one','log:failure:one','log:two','log:failure:two','log:inner']
    else:
        assert status=='ok' and type(out) is Second,(seed,status,ev)
        assert ev==(['activate:Second'] if state in (2,3,4) else ['part:Second','export'])
        assert ctx._exportedValues[Interface][-1] is out and ctx._exportedValues[Interface2][-1] is out
        assert NoExport not in ctx._exportedValues
        # Second lookup must reuse the cached instance without constructing twice.
        assert fn(ctx,'Second') is out
    return status,ev,[len(v) for v in ctx._exportedValues.values()]
class FakeType:
    def __init__(self,n,a=False,i=False,e=False):self.Name=n;self.IsAbstract=a;self.IsInterface=i;self.IsEnum=e
class Bag(rt.Seq):pass
def load_case(seed,fn):
    ev=[];logged=[]
    def asm(file):
        i=int(file[-5]);ev.append('loaded:'+file)
        return N(ExportedTypes=rt.Seq([FakeType('valid'+str(i)),FakeType('abstract',a=True),FakeType('iface',i=True),FakeType('enum',e=True)]),Parts=rt.Seq([N(Name='p'+str(i))]) if i%2==0 else rt.Seq())
    files=['QuantConnect.One0.dll','QuantConnect.One1.dll','Other2.dll','quickFIX.fix3.dll','QuantConnect.Bad4.dll','QuantConnect.One5.dll']
    def name(file):ev.append('name:'+file);return file
    def load(file):
        ev.append('load:'+file)
        if file in (files[1],files[3],files[4]):raise Failure('primary')
        return asm(file)
    def fallback(file):
        ev.append('fallback:'+file)
        if file in (files[3],files[4]):raise Failure('fallback')
        return asm(file)
    def compose(cat):
        if seed%9==0:raise Abort('shutdown')
        if seed%7==0:raise Failure('container')
        return N(Catalog=N(Parts=rt.Seq(x for y in cat for x in y.Parts)))
    ctx=N(ConcurrentBag=Bag,AssemblyName=N(GetAssemblyName=name),Assembly=N(Load=load,LoadFrom=fallback),
          AssemblyCatalog=lambda a:a,Path=N(GetFileName=lambda p:p),AggregateCatalog=lambda cats:tuple(cats),
          CompositionContainer=compose,Parallel=N(ForEach=lambda fs,f:[f(x) for x in fs]),
          ThreadAbortException=Abort,Log=N(Trace=lambda x:logged.append(('trace',x)),Error=lambda x:logged.append(('error',str(x)))),
          StringComparison=N(InvariantCulture=0,InvariantCultureIgnoreCase=1))
    try:fn(ctx,files);status='ok'
    except BaseException as e:status=type(e).__name__
    return status,ev,logged,ctx
def load_oracle(s,fn):
    status,ev,log,ctx=load_case(s,fn)
    assert status=='ok'
    assert [t.Name for t in ctx._exportedTypes]==['valid0','valid1','valid5']
    expected=['name:QuantConnect.One0.dll','load:QuantConnect.One0.dll','loaded:QuantConnect.One0.dll',
      'name:QuantConnect.One1.dll','load:QuantConnect.One1.dll','fallback:QuantConnect.One1.dll','loaded:QuantConnect.One1.dll',
      'name:Other2.dll','load:Other2.dll','loaded:Other2.dll',
      'name:quickFIX.fix3.dll','load:quickFIX.fix3.dll','fallback:quickFIX.fix3.dll',
      'name:QuantConnect.Bad4.dll','load:QuantConnect.Bad4.dll','fallback:QuantConnect.Bad4.dll',
      'name:QuantConnect.One5.dll','load:QuantConnect.One5.dll','loaded:QuantConnect.One5.dll']
    assert ev==expected
    expected_log=[('trace','Composer.LoadPartsSafely(QuantConnect.Bad4.dll): Skipping Failure: fallback')]
    if s%9==0:assert not hasattr(ctx,'_composableParts')
    elif s%7==0:
        expected_log.append(('error','container'));assert not hasattr(ctx,'_composableParts')
    else:assert [p.Name for p in ctx._composableParts]==['p0','p2']
    assert log==expected_log
def run():
    bad=[0,0]
    for s in range(96):
        x=resolve_oracle(s,c.cs_8cce60ba5600_11_GetExportedValueByTypeName)
        try:y=resolve_oracle(s,F[0])
        except (AssertionError,AttributeError):bad[0]+=1
        else:assert y==x
    for s in range(64):
        load_oracle(s,c.cs_8cce60ba5600_14_LoadPartsSafely)
        try:load_oracle(s,F[1])
        except (AssertionError,AttributeError):bad[1]+=1
    ref=(HERE.parent/'feed2533_composer/Composer.cs.reference').read_bytes()
    blob=hashlib.sha1(('blob '+str(len(ref))+'\0').encode()+ref).hexdigest()
    inventory=json.loads((HERE.parents[1]/'audit2535/source_inventory.json').read_text())
    assert blob==next(r[1] for r in inventory['source_file_blob_manifest'] if r[0]=='Common/Util/Composer.cs')
    return dict(checkpoint='M2536',execution_allowed=False,native_differential_cases=0,source_contract_cases=160,
        source_contract_mismatches=0,original_parity_credit=0,methods={
            f.__name__:dict(cases=n,original_disagreements=bad[i],native_git_blob=blob,
            original_source_sha256=hashlib.sha256(inspect.getsource(f).encode()).hexdigest(),
            candidate_source_sha256=hashlib.sha256(inspect.getsource(getattr(c,f.__name__)).encode()).hexdigest())
            for i,(f,n) in enumerate(zip(F,(96,64)))},
        scope='Source contracts only. Existing cache selection, forced type matching, name variants, reflection errors, explicit typed registration of inherited exports, cache re-use, fallback MEF part selection. Assembly load/fallback, exported type filters, skipped logs, catalog creation, shutdown abort. Fake reflection registry, no actual MEF/CLR loading or arbitrary plugin imports; controlled serial execution, no native differential.')
if __name__=='__main__':print(json.dumps(run(),sort_keys=True,indent=2))
