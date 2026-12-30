"""Generate source-contract adapter candidates for explicit offline providers."""
import inspect,sys
from pathlib import Path
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parents[1]/'port'))
from third_party.lean.structured import engine_8,engine_a
F=[engine_8.cs_8d9b92151a27_1_ApiDataProvider,engine_a.cs_adff90c5a355_2_FakeDataQueue,engine_a.cs_adff90c5a355_3_FakeDataQueue]
def sub(s,old,new):
    assert s.count(old)==1
    return s.replace(old,new)
def render():
    api,chain,queue=map(inspect.getsource,F)
    api=sub(api,"rt.render(organization.DataAgreement.SignedTime, ':d')","ctx.FormatDateShort(organization.DataAgreement.SignedTime)")
    queue=sub(queue,"historyManager = rt.cast(ctx, 'IHistoryProvider', ctx.Composer.Instance.GetPart[rt.typeof(ctx, 'HistoryProviderManager')]())","historyManager = ctx.Composer.Instance.GetPart[rt.typeof(ctx, 'HistoryProviderManager')]()\n    if historyManager is not None and not isinstance(historyManager, rt.typeof(ctx, 'IHistoryProvider')):\n        raise TypeError('HistoryProviderManager does not implement IHistoryProvider')")
    queue=sub(queue,"ticksPerSecond = rt.divide(ctx._count - lastCount, elapsed.TotalSeconds)","ticksPerSecond = ratio(ctx._count - lastCount, elapsed.total_seconds() if callable(getattr(elapsed, 'total_seconds', None)) else elapsed.TotalSeconds)")
    queue=sub(queue,"ticksPerSecond.ToStringInvariant('000000.0')","fixed_one(ticksPerSecond)")
    # Constructor chaining itself is faithfully generated; include only as an original dependency.
    header='''"""Isolated M2536 provider and fake data queue source contracts.

No actual API access, data purchases, network timers or broker dependencies.
Independent native comparisons remain pending for these exact identities.
"""
from third_party.lean.structured import runtime as rt
from math import isfinite, isnan, copysign

def ratio(delta, seconds):
    if seconds == 0:
        return float('nan') if delta == 0 else copysign(float('inf'), delta)
    return delta / seconds

def fixed_one(value):
    if isnan(value): return 'NaN'
    if not isfinite(value): return '-Infinity' if value < 0 else 'Infinity'
    return ('-' if value < 0 else '') + format(abs(value), '08.1f')

'''
    return header+api+'\n'+queue
if __name__=='__main__':print(render(),end='')
