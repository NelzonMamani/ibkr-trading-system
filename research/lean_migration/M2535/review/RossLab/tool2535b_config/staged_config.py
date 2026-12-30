"""Offline Python LEAN configuration port for JSON scalar and object settings.
Explicit instance state instead of process-global static host. No broker import or I/O
except caller-designated configuration files. Unsupported CLR conversions fail closed.
"""
from pathlib import Path
from copy import deepcopy
import json
import threading
from enum import Enum
_MISSING=object()
DEFAULTS={
 "algorithm-type-name":"BasicTemplateAlgorithm","live-mode":False,"data-folder":"../../../Data/",
 "messaging-handler":"QuantConnect.Messaging.Messaging","job-queue-handler":"QuantConnect.Queues.JobQueue",
 "api-handler":"QuantConnect.Api.Api","setup-handler":"QuantConnect.Lean.Engine.Setup.ConsoleSetupHandler",
 "result-handler":"QuantConnect.Lean.Engine.Results.BacktestingResultHandler",
 "data-feed-handler":"QuantConnect.Lean.Engine.DataFeeds.FileSystemDataFeed",
 "real-time-handler":"QuantConnect.Lean.Engine.RealTime.BacktestingRealTimeHandler",
 "transaction-handler":"QuantConnect.Lean.Engine.TransactionHandlers.BacktestingTransactionHandler"}
def select(settings,key):
 for part in key.split('.'):
  if not isinstance(settings,dict) or part not in settings:return _MISSING
  settings=settings[part]
 return settings
def dotnet_text(x):
 if isinstance(x,str):return x
 if x is True:return 'True'
 if x is False:return 'False'
 if x is None:return ''
 if isinstance(x,(dict,list)):return json.dumps(x,indent=2,ensure_ascii=False)
 return str(x)
def scalar_text(x):
 return dotnet_text(x)
def token_recursive(settings,key,current=_MISSING):
 if not isinstance(settings,dict):return current
 env=settings.get("environment")
 if isinstance(env,str) and env.strip():
  next_settings=select(settings,"environments."+env)
  if isinstance(next_settings,dict):
   value=select(next_settings,key)
   return token_recursive(next_settings,key,current if value is _MISSING else value)
 return select(settings,key) if current is _MISSING else current
def union_merge(target,updates):
 for k,v in updates.items():
  if k in target and isinstance(target[k],dict) and isinstance(v,dict):union_merge(target[k],v)
  elif k in target and isinstance(target[k],list) and isinstance(v,list):
   for item in v:
    if item not in target[k]:target[k].append(deepcopy(item))
  elif v is not None:target[k]=deepcopy(v)
 return target
class Config:
 def __init__(self,path="config.json"):
  self.path=Path(path);self.lock=threading.RLock();self._settings=_MISSING
 def set_configuration_file(self,path):
  path=Path(path)
  if path.is_file():self.path=path;return True
  return False
 def reset(self):
  with self.lock:self._settings=_MISSING
 def config_factory(self):
  if not self.path.is_file():return deepcopy(DEFAULTS)
  data=json.loads(self.path.read_text(encoding='utf-8-sig'))
  if not isinstance(data,dict):raise ValueError('expected configuration JSON object')
  return data
 @property
 def settings(self):
  with self.lock:
   if self._settings is _MISSING:self._settings=self.config_factory()
   return self._settings
 def get_environment(self):
  values=[];cur=self.settings
  while cur is not None and cur.get('environment') is not None:
   val=cur['environment'];values.append(str(val))
   if cur.get('environments') is None:break
   cur=cur['environments'].get(str(val))
   if cur is None:raise ValueError('missing selected environment')
  return '.'.join(values)
 def _token(self,key):return token_recursive(self.settings,key,select(self.settings,key))
 def get_token(self,key):
  v=self._token(key);return None if v is _MISSING else deepcopy(v)
 def get(self,key,default=''):
  if key=='environment':return self.get_environment()
  v=self._token(key)
  return default if v is _MISSING else dotnet_text(v)
 def get_value(self,key,kind,default):
  if key=='environment' and kind is str:return self.get_environment()
  value=self._token(key)
  if value is _MISSING:return default
  x=scalar_text(value)
  if kind is str:return x
  if kind is bool:
   if x.strip().casefold()=='true':return True
   if x.strip().casefold()=='false':return False
   raise ValueError('invalid Boolean')
  if kind is int:
   n=int(x)
   if not -2**31<=n<2**31:raise OverflowError('Int32')
   return n
  if kind is float:return float(x)
  if isinstance(kind,type) and issubclass(kind,Enum):
   for item in kind:
    if item.name.casefold()==x.casefold():return item
   return kind(int(x))
  raise TypeError('unsupported CLR type conversion')
 def get_bool(self,key,default=False):return self.get_value(key,bool,default)
 def get_int(self,key,default=0):return self.get_value(key,int,default)
 def get_double(self,key,default=0.):return self.get_value(key,float,default)
 def try_get_value(self,key,kind,default=_MISSING):
  if default is _MISSING:default=kind() if kind in (int,float,bool) else None
  try:return True,self.get_value(key,kind,default)
  except (ValueError,TypeError,OverflowError):return False,default
 def set(self,key,value):
  cur=self.settings
  while '.' in key:
   env,key=key.split('.',1);cur=cur.setdefault('environments',{}).get(env)
   if cur is None:raise ValueError('missing selected environment')
  cur[key]=deepcopy(value)
 def merge_cli(self,values):
  if 'config' in values:self.set_configuration_file(values['config']);self.reset()
  union_merge(self.settings,values)
 def write(self,target=None):
  if self._settings is _MISSING:return
  path=self.path if target is None else Path(target)/self.path
  path.write_text(json.dumps(self.settings,ensure_ascii=False,indent=2),encoding='utf-8')
 @staticmethod
 def flatten_explicit(config,override):
  clone=deepcopy(config);clone.pop('environment',None)
  if override:
   fields=override.split('.')
   for i in range(len(fields)):
    settings=select(config.get('environments'),'.environments.'.join(fields[:i+1]))
    if not isinstance(settings,dict):continue
    for k,v in settings.items():clone[k]=dotnet_text(v)
  clone.pop('environments',None)
  return clone
 def flatten(self,override):return self.flatten_explicit(self.settings,override)
