"""M2536 opt-in offline runtime session over verified P1 migration replacements.

This module does not open a network connection, select a brokerage, or load a live
configuration. A caller supplies explicit dependency contexts. This is not a
production sandbox (arbitrary caller-owned dependencies may do anything); only
the controlled fixtures in compare.py form the verified integration boundary.
"""
from collections import Counter
from functools import wraps
from pathlib import Path
from threading import RLock
from types import MappingProxyType
import sys
import inspect
import hashlib

ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from RossLab.staged_dispatch2535 import resolve

P1_METHODS=(
    'cs_95040317b6d6_7_GetAccessToken',
    'cs_8cce60ba5600_5_Single',
    'cs_8cce60ba5600_12_GetExportedValues',
    'cs_47b289b76d18_7_Fetch',
    'cs_56fcfd194501_2_HandleAlgorithmError',
    'cs_56fcfd194501_3_TryGetOutOfMemoryErrorDetails',
    'cs_0020bba4e8a6_17_GetUniverseProvider',
    'cs_b4ff5281604f_2_FromConfiguration',
    'cs_6b64ef3eb61d_12_FindOptionContracts',
)
LOCK_ID='cs_95040317b6d6_4__lock'
LOCK_REFERENCE=ROOT/'RossLab/feed2535_auth/LeanOAuthTokenHandler.cs.reference'
LOCK_SOURCE='private readonly Lock _lock = new();'
LOCK_GIT_BLOB='6f4b834c06957d6b5de1087e2cecfa7c87aaec2c'
LOCK_ORIGINAL_SHA='36245ebc12fc7cfcffe65c6c211334d77c87378c666c10f411f8b67d317d70e7'
# Keep the generated callable and pinned native source untouched; the host
# supplies a Python reentrant lock in the explicit per-instance adapter.
def cs_95040317b6d6_4__lock(ctx=None):
    return RLock()

class RuntimeSession:
    """Explicit opt-in, one session's method registry; no global monkeypatches."""
    def __init__(self, *, offline=False, execution_allowed=False):
        if offline is not True or execution_allowed is not False:
            raise PermissionError('P1 runtime session is offline only')
        from third_party.lean.structured import brokerages_9
        original=getattr(brokerages_9,LOCK_ID)
        b=LOCK_REFERENCE.read_bytes()
        if (hashlib.sha256(inspect.getsource(original).encode()).hexdigest()!=LOCK_ORIGINAL_SHA
            or hashlib.sha1(('blob '+str(len(b))+'\0').encode()+b).hexdigest()!=LOCK_GIT_BLOB
            or LOCK_SOURCE not in b.decode()):
            raise ValueError('Lock source drift')
        self._methods={m:resolve(m,offline=True) for m in P1_METHODS}
        self._methods[LOCK_ID]=cs_95040317b6d6_4__lock
        self._methods=MappingProxyType(self._methods)
        self.entries=Counter()
        self.returns=Counter()
        self.rejections=Counter()

    @property
    def execution_allowed(self):
        return False

    def method(self, method_id):
        if method_id not in self._methods:
            raise KeyError('No P1 verified binding: '+method_id)
        fn=self._methods[method_id]
        @wraps(fn)
        def bound(*args, **kwargs):
            self.entries[method_id]+=1
            try:
                result=fn(*args, **kwargs)
            except Exception:
                self.rejections[method_id]+=1
                raise
            self.returns[method_id]+=1
            return result
        return bound

    def invoke(self, method_id, *args, **kwargs):
        return self.method(method_id)(*args, **kwargs)

    def bind(self, ctx, attr, method_id):
        """Attach an explicit per-instance dependency, refusing namespace escape."""
        if not attr.isidentifier() or attr.startswith('_'):
            raise ValueError('Only explicit public method attributes may be bound')
        f=self.method(method_id)
        method_name=method_id.split('_',3)[-1]
        if attr!=method_name:
            raise ValueError('Attribute does not match native method identity')
        def bound(*a, **kw): return f(ctx,*a,**kw)
        setattr(ctx,attr,bound)
        return bound

    def new_lock(self):
        return self.invoke(LOCK_ID)

    def receipt(self):
        return {'entries':dict(sorted(self.entries.items())), 'returns':dict(sorted(self.returns.items())),
                'rejections':dict(sorted(self.rejections.items())),
                'candidate_sha256':{k:hashlib.sha256(inspect.getsource(v).encode()).hexdigest() for k,v in sorted(self._methods.items())}}
