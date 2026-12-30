from pathlib import Path
import inspect,sys
HERE=Path(__file__).resolve().parent;sys.path.insert(0,str(HERE.parents[1]/'port'))
from third_party.lean.structured import common_8
F=[common_8.cs_8cce60ba5600_11_GetExportedValueByTypeName,common_8.cs_8cce60ba5600_14_LoadPartsSafely]
def sub(s,a,b):
    assert s.count(a)==1,a
    return s.replace(a,b)
def render():
    a,b=map(inspect.getsource,F)
    a=sub(a,"ctx._exportedValues.SingleOrDefault(lambda kvp: kvp.Key == export).Value","ctx._exportedValues.get(export)")
    a=sub(a,"rt.cast(ctx, 'IList', ctx.Activator.CreateInstance(rt.typeof(ctx, 'List<>').MakeGenericType(export)))","TypedExportList(export)")
    b=sub(b,"ctx.Path.GetFileName(file).StartsWith(rt.render('QuantConnect', '') + '.', ctx.StringComparison.InvariantCulture)","str(ctx.Path.GetFileName(file)).startswith('QuantConnect.')")
    b=sub(b,"if parts.Length > 0:","if len(parts) > 0:")
    b=sub(b,"if not file.Contains('quickfix.fix', ctx.StringComparison.InvariantCultureIgnoreCase):","if 'quickfix.fix' not in str(file).lower():")
    return '''"""Scoped off-line Composer repairs; no actual assembly loading or MEF runtime."""
from third_party.lean.structured import runtime as rt
class TypedExportList(rt.Seq):
    def __init__(self,interface):super().__init__();self.interface=interface
    def Add(self,instance):
        if not isinstance(instance,self.interface):raise TypeError('Export must implement interface')
        super().Add(instance)

'''+a+'\n'+b
if __name__=='__main__':print(render(),end='')
