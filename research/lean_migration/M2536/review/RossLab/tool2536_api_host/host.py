"""M2536 explicit API migration host. In-memory typed replies only; no HTTP or broker."""
from collections import Counter, defaultdict, deque
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace as NS
from pathlib import Path
import sys, json
ROOT=Path(__file__).resolve().parents[2]
for p in (ROOT,ROOT/'port'):
    if str(p) not in sys.path:sys.path.insert(0,str(p))
from RossLab.staged_dispatch2535 import resolve
from third_party.lean.structured import runtime as rt, api_7, common_9

IDS={
 'read_backtest':'cs_7251df38d0d3_25_ReadBacktest',
 'secure_hash':'cs_7251df38d0d3_60_CreateSecureHash',
 'estimate':'cs_7251df38d0d3_63_EstimateOptimization',
 'create_optimization':'cs_7251df38d0d3_64_CreateOptimization',
 'auth_hash':'cs_9b1fa8413aa3_1_Hash',
 'method_name':'cs_2a9f29328919_3_GetMethodName',
}
DEPENDENT='cs_9b1fa8413aa3_0_Hash'
CHART='cs_7251df38d0d3_27_ReadBacktestChart'
ENDPOINTS=frozenset(('backtests/read','backtests/chart/read','optimizations/estimate','optimizations/create'))

class MissingReply(LookupError):pass
class Integer(int):
    def ToStringInvariant(self):return str(self)
class Text(str):
    def IndexOfInvariant(self,x):return self.find(x)
    def IndexOf(self,x,start=0):return self.find(x,start)
    def Substring(self,start,length=None):return Text(self[start:] if length is None else self[start:start+length])
    def Trim(self):return Text(self.strip())
class VirtualTime(int):
    def AddMinutes(self,n):return VirtualTime(self+60_000*n)
class Clock:
    def __init__(self):self.elapsed_ms=0
    @property
    def UtcNow(self):return VirtualTime(self.elapsed_ms)
    def Sleep(self,ms):
        if not isinstance(ms,int) or ms<=0:raise ValueError('invalid sleep')
        self.elapsed_ms+=ms

def _json_value(value):
    if isinstance(value,NS):return vars(value)
    if isinstance(value,Decimal):return str(value)
    if isinstance(value,set):return sorted(value,key=str)
    raise TypeError(type(value).__name__)

def serialize(value):
    return json.dumps(value,default=_json_value,sort_keys=True,separators=(',',':'),ensure_ascii=False)

class OfflineApiHost:
    def __init__(self,*,offline=False):
        if offline is not True:raise PermissionError('offline=True required')
        self._methods={n:resolve(mid,offline=True) for n,mid in IDS.items()}
        self._replies=defaultdict(deque);self.calls=[];self.entries=Counter()
        self.SerializerSettings=object()
        self.clock=Clock()
        self.DateTime=self.clock
        self.Thread=self.clock
        self.JsonConvert=NS(SerializeObject=serialize)
        self.Globals=NS(UserToken=None)

    @property
    def execution_allowed(self):return False
    def Backtest(self):return NS(BacktestId=None,Completed=False,Charts=rt.Map(),Success=False,Errors=None,Debugging=False)
    def queue(self,endpoint,*replies):
        if endpoint not in ENDPOINTS:raise PermissionError('endpoint outside offline fixture contract')
        for r in replies:
            if not isinstance(r,tuple) or len(r)!=2 or type(r[0]) is not bool:raise ValueError('reply must be (bool,value)')
            self._replies[endpoint].append(deepcopy(r))
    def TryJsonPost(self,endpoint,payload,*,jsonSerializerSettings=None):
        if endpoint not in ENDPOINTS:raise PermissionError('endpoint outside offline fixture contract')
        if jsonSerializerSettings is not None and jsonSerializerSettings is not self.SerializerSettings:
            raise ValueError('unknown settings')
        body=payload if isinstance(payload,str) else serialize(payload)
        self.calls.append((endpoint,body,jsonSerializerSettings is not None))
        if not self._replies[endpoint]:raise MissingReply(endpoint)
        return self._replies[endpoint].popleft()
    def _invoke(self,n,*args):
        self.entries[IDS[n]]+=1
        return self._methods[n](self,*args)
    def read_backtest(self,project,backtest,charts=True):return self._invoke('read_backtest',project,backtest,charts)
    def secure_hash(self,timestamp,token):return self._invoke('secure_hash',Integer(timestamp),token)
    def Hash(self,timestamp,token):return self._invoke('auth_hash',Integer(timestamp),token)
    def hash_default(self,timestamp,synthetic_token):
        self.Globals.UserToken=synthetic_token
        try:
            self.entries[DEPENDENT]+=1
            return common_9.cs_9b1fa8413aa3_0_Hash(self,Integer(timestamp))
        finally:self.Globals.UserToken=None
    def estimate(self,*args):return self._invoke('estimate',*args)
    def create_optimization(self,*args):return self._invoke('create_optimization',*args)
    def method_name(self,message):return self._invoke('method_name',Text(message))
    def read_chart(self,*args):
        self.entries[CHART]+=1
        return api_7.cs_7251df38d0d3_27_ReadBacktestChart(self,*args)
