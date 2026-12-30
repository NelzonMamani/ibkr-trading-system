"""Source-contract tests with deterministic fake transports, never actual HTTP."""
from pathlib import Path
import sys,inspect,hashlib,json
from dataclasses import dataclass
from types import SimpleNamespace as N
from collections import Counter
HERE=Path(__file__).resolve().parent
sys.path[:0]=[str(HERE),str(HERE.parents[1]/'port')]
from third_party.lean.structured import runtime as rt
from generate import F,render
import signal_repairs
C=[getattr(signal_repairs,f.__name__) for f in F]
assert (HERE/'signal_repairs.py').read_text()==render()
class FixtureFault(Exception):
    @property
    def Message(self):return str(self)
class Generic:
    def __init__(self,f):self.f=f
    def __getitem__(self,t):return self.f
class Headers:
    def __init__(self): self.values={}
    def Add(self,k,v):self.values[k]=v
class Resource:
    def __init__(self,t,tag,payload=None,owner=None):
        self.t=t;self.tag=tag;self.payload=payload;self.owner=owner
        self.alive=True;self.Headers=Headers();self.children=[]
        t.resources.append(self)
    def __enter__(self):return self
    def __exit__(self,*a):self.Dispose()
    def Dispose(self):
        if not self.alive:return
        self.alive=False;self.t.disposes.append(self.tag)
        for child in self.children:child.Dispose()
        if self.owner is not None:self.owner.Dispose()
        if self.tag=='request' and hasattr(self,'Content'):self.Content.Dispose()
    def Add(self,*a):
        x,*labels=a;self.children.append(x)
        if self.payload is None:self.payload=[]
        self.payload.append((x,tuple(labels)))
    def Write(self,data):assert self.alive;self.owner.payload=data
    def Flush(self):assert self.alive
    def snapshot(self):
        assert self.alive,('use after disposal',self.tag)
        if self.tag=='multipart':return [(labels,x.snapshot()) for x,labels in self.payload]
        if self.tag=='streamcontent':return self.owner.snapshot()
        return self.payload
class Obj(dict):
    @property
    def HasValues(self):return bool(self)
def jobj(x):
    if isinstance(x,dict):return Obj((k,jobj(v)) for k,v in x.items())
    if isinstance(x,list):return [jobj(v) for v in x]
    return x
class Tape:
    def __init__(self,kind,statuses,fault=None,debug=False,flag=False):
        self.kind=kind;self.statuses=list(statuses);self.fault=fault;self.debug=debug;self.flag=flag
        self.resources=[];self.sent=[];self.disposes=[];self.logs=[]
    def fail(self,step,during):
        if self.fault==(step,during):raise FixtureFault('fault '+str(step)+' '+during)
    def obj(self,x):return self.res('string',x)
    def res(self,tag,payload=None,owner=None):return Resource(self,tag,payload,owner)
    def request(self,method,url):
        r=self.res('request',(method,url));return r
    def send(self,r):
        return self.post(r.payload[1],r.Content,r.payload[0],r.Headers)
    def post(self,url,body,method='POST',headers=None):
        i=len(self.sent); self.sent.append((method,url,body.snapshot(),(headers or body.Headers).values.copy()))
        self.fail(i,'send')
        status=self.statuses[i]
        response=self.res('response')
        response.StatusCode=status
        response.IsSuccessStatusCode=status in ('OK','Empty','GraphError')
        def read():
            self.fail(i,'read')
            return N(Result='body'+str(i))
        def typed():
            read()
            return N(Result=N(ResponseStatus=N(Errors=['err']),
                              Results=rt.Seq([N(NewSignals=[1,2],CanceledSignals=[3])]) if status=='OK' else rt.Seq()))
        response.Content=N(ReadAsStringAsync=read,ReadFromJsonAsync=Generic(typed))
        return N(Result=response)
    def parse(self,body):
        i=int(body[4:]); self.fail(i,'parse')
        s=self.statuses[i]
        if self.kind=='crunch':return {'code':'E','message':'message'}
        if self.kind=='numerai':
            k='submissionUploadSignalsAuth' if i==0 else 'createSignalsSubmission'
            vals=({'filename':'uploaded.csv','url':'offline://put'} if i==0 else {'id':'submitted'}) if s!='GraphError' else {}
            return jobj({'data':{k:vals},'errors':['bad1','bad2']})
        return {}
    def ctx(self):
        alg=N(Error=lambda m:self.logs.append(('error',m)),Debug=lambda m:self.logs.append(('debug',m)))
        return N(_algorithm=alg,C2Response=object,Encoding=N(UTF8='utf8'),
          StringContent=lambda x,*a:self.obj(x),FormUrlEncodedContent=lambda pairs:self.res('form',[(p.Key,p.Value) for p in pairs]),
          KeyValuePair=lambda k,v:N(Key=k,Value=v),MemoryStream=lambda:self.res('stream',''),
          StreamWriter=lambda stream:self.res('writer',owner=stream),StreamContent=lambda stream:self.res('streamcontent',owner=stream),
          MultipartFormDataContent=lambda:self.res('multipart',[]),HttpRequestMessage=self.request,
          System=N(Net=N(HttpStatusCode=N(Locked='Locked',Forbidden='Forbidden'),Headers=N()),
                   Http=N(Headers=N(AuthenticationHeaderValue=lambda k,v:(k,v)))),
          HttpMethod=N(Post='POST',Put='PUT'), AuthenticationHeaderValue=lambda k,v:(k,v),
          HttpClient=N(PostAsync=self.post,SendAsync=self.send,DefaultRequestHeaders=N(Authorization=None)),
          JsonConvert=N(SerializeObject=lambda x:json.dumps(vars(x),sort_keys=True)),JObject=N(Parse=self.parse),
          Logging=N(Log=N(DebuggingEnabled=self.debug)),PrintErrors=lambda es:'error list',_apiKey='fake-key',
          Destination='offline://c2',_destination='offline://endpoint',_model='test-model',_submissionName='label',
          _comment='comment',_collectionCid='cid',_stampApiUrl='offline://vbase',_storeStampedFile=self.flag,_idempotent=not self.flag,
          _fileName='source.csv',_modelId='model-id',_publicId='fake-public',_secretId='fake-secret',Uri=str,
          Exception=Exception)
def do(idx,method,tape):
    ctx=tape.ctx()
    # Exact native full type name is System.Net.Http.Headers.AuthenticationHeaderValue.
    ctx.System.Net.Http=N(Headers=N(AuthenticationHeaderValue=lambda k,v:(k,v)))
    try:return ('return',method(ctx,'FAKE CSV',ctx._algorithm) if idx==3 else method(ctx,'FAKE CSV'))
    except FixtureFault as e:return ('raise',str(e))
    except Exception as e:return ('unexpected',type(e).__name__+':'+str(e))

def assert_expected(idx,tape,out,statuses,fault,debug,flag):
    s=statuses[0];parsefault=fault is not None and fault[1]=='parse'
    if idx==0:
        # C2 native uses only ReadFromJsonAsync (equivalent to read fixture step).
        expected=('raise','fault '+str(fault[0])+' '+fault[1]) if fault and not parsefault else ('return',s in ('OK','Empty'))
        assert out==expected,(idx,statuses,fault,out,expected)
        assert tape.sent[0][:3]==('POST','offline://c2','FAKE CSV')
        assert tape.sent[0][3]=={'X-AppId':'OPA1N90E71'}
        suffix=' | Message=FAKE CSV' if debug else ''
        expected_logs=[] if expected[0]=='raise' or s=='Empty' else [('debug','Collective2: NewSignals=1,2 | CanceledSignals=3'+suffix)] if s=='OK' else [('error','Collective2 API returned the following errors: error list'+suffix)]
        assert tape.logs==expected_logs
    elif idx==1:
        if fault and (not parsefault or s in ('Locked','Forbidden')):expected=('raise','fault '+str(fault[0])+' '+fault[1])
        else:expected=('return',s=='OK')
        # Non-locked errors and success never read the response.
        if fault and fault[1]=='read' and s not in ('Locked','Forbidden'):expected=('return',s=='OK')
        assert out==expected,(idx,statuses,fault,out,expected)
        assert tape.sent[0][:3]==('POST','offline://endpoint',[(('model',),'test-model'),(('label',),'label'),(('comment',),'comment'),(('file','submission.csv'),'FAKE CSV')])
        expected_logs=[] if expected[0]=='raise' or s=='OK' else [('error','CrunchDAO API returned code: E message:message')] if s in ('Locked','Forbidden') else [('error','CrunchDAO API returned HttpRequestException '+s)]
        assert tape.logs==expected_logs
    elif idx==2:
        # First HTTP and GraphQL checks stop at auth; PUT result intentionally ignored by native.
        stops_auth=s in ('Forbidden','GraphError')
        expected_steps=1 if stops_auth else 3
        reachable_fault=fault and fault[0]<expected_steps and (fault[1]=='send' or fault[0]!=1)
        if reachable_fault and fault[1]=='parse':
            reachable_fault=not (fault[0]==0 and s=='Forbidden' or fault[0]==2 and statuses[2]=='Forbidden')
        if reachable_fault:
            expected=('raise','fault '+str(fault[0])+' '+fault[1]);expected_steps=fault[0]+1
        else:expected=('return',not stops_auth and statuses[2]=='OK')
        assert out==expected,(idx,statuses,fault,out,expected)
        assert len(tape.sent)==expected_steps,(idx,statuses,fault,tape.sent,expected_steps)
        m,u,p,h=tape.sent[0]
        assert (m,u)==('POST','offline://endpoint') and 'submissionUploadSignalsAuth' in p[0][1] and json.loads(p[1][1])=={'filename':'source.csv','modelId':'model-id'}
        assert h=={'Accept':'application/json','Authorization':'Token fake-public$fake-secret'}
        if expected_steps>=2:assert tape.sent[1][:3]==('PUT','offline://put','FAKE CSV')
        if expected_steps==3:
            m,u,p,h=tape.sent[2]
            assert (m,u)==('POST','offline://endpoint') and 'createSignalsSubmission' in p[0][1] and json.loads(p[1][1])=={'filename':'uploaded.csv','modelId':'model-id'}
            assert h=={'Authorization':'Token fake-public$fake-secret'}
        if expected[0]=='raise' or expected[1]:expected_logs=[]
        elif s=='Forbidden':expected_logs=[('error','Numerai API returned HttpRequestException Forbidden')]
        elif stops_auth or statuses[2]=='GraphError':expected_logs=[('error','Numerai API returned the following errors: bad1,bad2')]
        else:expected_logs=[('error','Numerai API returned HttpRequestException body2')]
        assert tape.logs==expected_logs
    else:
        expected=('return',s=='OK' and fault is None)
        if fault and parsefault:expected=('return',s=='OK')
        assert out==expected,(idx,statuses,fault,out,expected)
        assert tape.sent[0][:3]==('POST','offline://vbase',[('collectionCid','cid'),('data','FAKE CSV'),('storeStampedFile',str(flag)),('idempotent',str(not flag))])
        expected_logs=[('error','vBase signal export failed: fault '+str(fault[0])+' '+fault[1])] if fault and not parsefault else [] if s=='OK' else [('error','vBase API returned '+s+'. Body: body0')]
        assert tape.logs==expected_logs
    # Numerai native source lacks using for response variables; preserve that
    # ownership gap and explicitly record it, never claim entire leak closure.
    held=[r.tag for r in tape.resources if r.alive]
    assert held==(['response']*len([r for r in tape.resources if r.tag=='response']) if idx==2 else []),(idx,statuses,fault,held)
    # Owned resources each transition to disposed exactly once.
    assert len(tape.disposes)==sum(not r.alive for r in tape.resources)

def run():
    stats=Counter();defects=Counter()
    for idx,method in enumerate(C):
        if idx==0:cases=[([s],f,d,False) for s in ('OK','Empty','Forbidden') for f in (None,(0,'send'),(0,'read')) for d in (False,True)]
        elif idx==1:cases=[([s],f,False,False) for s in ('OK','Locked','Forbidden','ServiceUnavailable') for f in (None,(0,'send'),(0,'read'),(0,'parse'))]
        elif idx==2:cases=[([a,b,c],f,False,False) for a in ('OK','GraphError','Forbidden') for b in ('OK','Forbidden') for c in ('OK','GraphError','Forbidden') for f in (None,*[(i,p) for i in range(3) for p in ('send','read','parse')])]
        else:cases=[([s],f,False,v) for s in ('OK','Forbidden') for f in (None,(0,'send'),(0,'read')) for v in (False,True)]
        for statuses,fault,debug,flag in cases:
            tape=Tape(('c2','crunch','numerai','vbase')[idx],statuses,fault,debug,flag)
            out=do(idx,method,tape);assert_expected(idx,tape,out,statuses,fault,debug,flag)
            original=Tape(tape.kind,statuses,fault,debug,flag);old=do(idx,F[idx],original)
            # Compare observable return/logs, sent payload, and live resource residue.
            if (old,original.logs,original.sent,[r.tag for r in original.resources if r.alive])!=(out,tape.logs,tape.sent,[r.tag for r in tape.resources if r.alive]):defects[method.__name__]+=1
            stats[method.__name__]+=1
    assert set(defects)==set(stats)
    references=['feed2535_signal/Collective2SignalExport.cs.reference','feed2535_signal/CrunchDAOSignalExport.cs.reference','feed2534_signal_csv/NumeraiSignalExport.cs.reference','feed2535_signal/VBaseSignalExport.cs.reference']
    # Verify all pinned native reference blobs against the full audited native source tree.
    inventory=json.loads((HERE.parents[1]/'audit2535/source_inventory.json').read_text())
    assert inventory['source_commit']=='b8e3449b351389bdec58cd12b4c8995c02cef98e'
    expected={r[0].split('/')[-1]:r[1] for r in inventory['source_file_blob_manifest']}
    native_git_blobs={}
    for ref in references:
        b=(HERE.parent/ref).read_bytes()
        blob=hashlib.sha1(('blob '+str(len(b))+'\0').encode()+b).hexdigest()
        assert blob==expected[Path(ref).name.removesuffix('.reference')]
        native_git_blobs[ref]=blob
    return dict(checkpoint='M2536',execution_allowed=False,source_contract_cases=sum(stats.values()),
                native_differential_cases=0,original_parity_credit=0,source_contract_mismatches=0,
                methods={f.__name__:dict(cases=stats[f.__name__],original_disagreements=defects[f.__name__],
                    original_source_sha256=hashlib.sha256(inspect.getsource(f).encode()).hexdigest(),
                    candidate_source_sha256=hashlib.sha256(inspect.getsource(c).encode()).hexdigest(),
                    native_reference=ref,native_git_blob=native_git_blobs[ref],native_reference_sha256=hashlib.sha256((HERE.parent/ref).read_bytes()).hexdigest())
                    for f,c,ref in zip(F,C,references)},
                scope='Four isolated source-derived lifetime repairs; fake response, payload, branch and cleanup oracle, no native execution or live network. Numerai native source does not dispose response variables; retained and explicitly excluded from whole-lifecycle claim. Requires independent native differential before promotion.')
if __name__=='__main__':print(json.dumps(run(),sort_keys=True,indent=2))
