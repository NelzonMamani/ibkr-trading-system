"""Bind M2535 configuration replacement to an explicit isolated offline host.

No actual runtime launcher, broker or network is reachable. Configuration file
operations are restricted to the caller's dedicated local sandbox directory.
"""
from pathlib import Path
from copy import deepcopy
import json,csv,sys,importlib.util,threading
from functools import wraps
HERE=Path(__file__).resolve().parent;ROOT=HERE.parents[1]
sys.path.insert(0,str(ROOT/'port'))
from third_party.lean.structured import runtime as rt

spec=importlib.util.spec_from_file_location('_ross_config2535',HERE.parent/'tool2535b_config'/'staged_config.py')
cfg=importlib.util.module_from_spec(spec);spec.loader.exec_module(cfg)
RECEIPT=json.loads((HERE.parent/'tool2535b_config'/'staged_checks.json').read_text())
assert RECEIPT['mismatches']==0
METHOD_IDS={int(n.split('_')[2]):n for n in RECEIPT['staged_methods']}
assert set(METHOD_IDS)==set(range(1,21))
METHOD_NUMBERS={n:i for i,n in METHOD_IDS.items()}
MISSING=object()


class TypedCall:
    def __init__(self,host,method):
        self.host=host
        self.method=method

    def __getitem__(self,kind):
        def get(key,default=MISSING):
            if self.method=='GetValue':
                return self.host.call(METHOD_IDS[13],key,kind,default)
            if default is MISSING:
                return self.host.call(METHOD_IDS[14],key,kind)
            return self.host.call(METHOD_IDS[15],key,kind,default)
        return get

    def __call__(self,key,default=MISSING):
        if default is MISSING:raise TypeError('generic type or default required')
        return self[type(default)](key,default)


class OfflineConfig:
    def __init__(self,root,filename='config.json',*,offline=False):
        if offline is not True:raise PermissionError('offline=True required')
        self._root=Path(root).resolve(strict=True)
        if not self._root.is_dir():raise NotADirectoryError(str(self._root))
        self._rel=self._relative(filename)
        self._config=cfg.Config(self._safe(self._rel))
        self._lock=threading.RLock()
        self.GetValue=TypedCall(self,'GetValue')
        self.TryGetValue=TypedCall(self,'TryGetValue')

    def _relative(self,path):
        p=Path(path)
        if p.is_absolute() or '..' in p.parts:raise PermissionError('path must remain inside offline sandbox')
        return p

    def _safe(self,path):
        path=self._root/self._relative(path)
        resolved=path.resolve()
        if not resolved.is_relative_to(self._root):raise PermissionError('path escapes offline sandbox')
        return resolved

    def _source(self):
        safe=self._safe(self._rel)
        # Reject file path swaps outside root before each staged read.
        self._config.path=safe

    def _token_external(self,settings,key,current=cfg._MISSING):
        value=cfg.token_recursive(settings,key,current)
        return None if value is cfg._MISSING else deepcopy(value)

    def call(self,method_id,*args):
        n=METHOD_NUMBERS[method_id]
        with self._lock:
            self._source()
            c=self._config
            if n==1:
                rel=self._relative(args[0])
                ok=c.set_configuration_file(self._safe(rel))
                if ok:self._rel=rel
                return ok
            if n==2:
                values=deepcopy(args[0])
                if 'config' in values:
                    self.call(METHOD_IDS[1],values['config'])
                    c.reset()
                # Prior host merge_cli would attempt cwd-dependent path for 'config';
                # the root-bound selection is deliberate, while JSON union unchanged.
                cfg.union_merge(c.settings,values)
                return
            if n==3:return c.reset()
            if n==4:return deepcopy(c.settings)
            if n==5:return c.config_factory()
            if n==6:return c.get_environment()
            if n==7:return c.get(*args)
            if n==8:return c.get_token(*args)
            if n==9:return c.set(*args)
            if n==10:return c.get_bool(*args)
            if n==11:return c.get_int(*args)
            if n==12:return c.get_double(*args)
            if n==13:
                key,kind,*rest=args
                if not rest or rest[0] is MISSING:
                    default=kind() if kind in (int,float,bool) else None
                else:default=rest[0]
                return c.get_value(key,kind,default)
            if n==14:return c.try_get_value(args[0],args[1])
            if n==15:return c.try_get_value(*args)
            if n==16:
                target=args[0] if args else None
                if c._settings is cfg._MISSING:return
                # Convert native relative config path plus optional target directory.
                # Keep all writes contained; prior staged write expects a raw path.
                dest=self._safe(self._rel if target in (None,'') else self._relative(target)/self._rel)
                dest.write_text(json.dumps(c.settings,ensure_ascii=False,indent=2),encoding='utf-8')
                return
            if n==17:return c.flatten(*args)
            if n==18:return c.flatten_explicit(*args)
            if n==19:
                settings,key=args
                return self._token_external(settings,key,cfg.select(settings,key))
            if n==20:
                settings,key,current=args
                return self._token_external(settings,key,cfg._MISSING if current is MISSING else current)
            raise AssertionError('unsupported identity')

    def SetConfigurationFile(self,name):return self.call(METHOD_IDS[1],name)
    def MergeCommandLineArgumentsWithConfiguration(self,args):return self.call(METHOD_IDS[2],args)
    def Reset(self):return self.call(METHOD_IDS[3])
    @property
    def Settings(self):return self.call(METHOD_IDS[4])
    def ConfigFactory(self):return self.call(METHOD_IDS[5])
    def GetEnvironment(self):return self.call(METHOD_IDS[6])
    def Get(self,key,default=''):return self.call(METHOD_IDS[7],key,default)
    def GetToken(self,*args):return self.call(METHOD_IDS[{1:8,2:19,3:20}[len(args)]],*args)
    def Set(self,key,value):return self.call(METHOD_IDS[9],key,value)
    def GetBool(self,key,default=False):return self.call(METHOD_IDS[10],key,default)
    def GetInt(self,key,default=0):return self.call(METHOD_IDS[11],key,default)
    def GetDouble(self,key,default=0.):return self.call(METHOD_IDS[12],key,default)
    def Write(self,target=None):return self.call(METHOD_IDS[16],target)
    def Flatten(self,*args):return self.call(METHOD_IDS[{1:17,2:18}[len(args)]],*args)
