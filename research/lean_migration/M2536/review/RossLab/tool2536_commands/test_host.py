"""Offline integration checks; synthetic JSON, not native comparison credit."""
from compare import ROOT,FixtureDerived,Command,CallbackHost,AsciiInsensitiveStorage,UnsupportedKey,JArray,JObject
import random,json


def expect_error(exc, callable_):
    try:callable_()
    except exc:return
    raise AssertionError('expected '+exc.__name__)


def audit():
    for ctor in (Command,CallbackHost):
        expect_error(PermissionError,ctor)
    rng=random.Random(2536);rows=0
    for i in range(300):
        c=FixtureDerived(offline=True)
        for j in range(8):
            key='cmd'+str(j);n=rng.randrange(2**31)
            variant=''.join(ch.upper() if rng.randrange(2) else ch for ch in key)
            assert c.SetProperty(variant,n)==n
            assert c.GetProperty(key.upper())==n
            assert c.GetProperty(key)==n
            assert c.SetProperty(key.upper(),n+1)==n+1
            assert c.GetProperty(key)==n+1
            assert c._storage.Keys[-1]==variant
            rows+=1
        c.SetProperty('Custom',JArray([True,None,5]))
        c.SetProperty('Mapping',JObject({'a':'é','z':0}))
        c.SetProperty('Field',9)
        x=json.loads(c.ToString())
        assert x['Custom']==[True,None,5] and x['Mapping']=={'a':'é','z':0}
        assert c.GetProperty('FIELD')==9 and x['Field']==9 and c.Field==42
        assert c.GetProperty('Property')=='property' and c.GetProperty('property') is None
        assert c.GetProperty('undefined') is None
        meta=c.GetMetaObject(object())
        assert meta.Value is c and len(meta.GetDynamicMemberNames())==13
        expect_error(PermissionError,c.Run)
        expect_error(UnsupportedKey,lambda:c.SetProperty('café',0))
        expect_error(UnsupportedKey,lambda:c.SetProperty('co\nntrol',0))
        cb=CallbackHost(offline=True)
        d={'ID':str(i),'$Type':'name', 'id':'override','other':[1,2]}
        p=json.dumps(d)
        result=cb.parse(p)
        assert result.Id=='override' and result.Type=='name' and result.Payload==p and not cb.errors
        expect_error(PermissionError,result.Run)
        for payload in (None,'','{}','{"id":null,"$type":null}'):
            result=cb.parse(payload);assert result.Id==result.Type=='' and result.Payload==payload
        assert cb.parse('invalid') is None and cb.parse('[]') is None
        assert cb.parse('{"é":3}') is None and len(cb.errors)==3
        rows+=8
    c=Command(offline=True)
    c.SetProperty('',0);assert c.GetProperty('')==0
    assert c.GetProperty('Field') is None
    return dict(synthetic_host_cases=rows,execution_allowed=False,native_credit=False,mismatches=0)


if __name__=='__main__':
    print(json.dumps(audit(),sort_keys=True,separators=(',',':')))
