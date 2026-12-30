"""Replay prior pinned Newtonsoft native config corpus through bound offline host."""
from pathlib import Path
from tempfile import TemporaryDirectory
from collections import Counter
from types import SimpleNamespace as R
from copy import deepcopy
import hashlib,json,csv,sys
from host import OfflineConfig,METHOD_IDS,MISSING,ROOT,cfg
HERE=Path(__file__).resolve().parent;PRIOR=HERE.parent/'tool2535b_config'
initial={"environment":"paper","n":3,"bool":False,"float":1.5,"wrong":"abc","arr":[1,2],"nest":{"x":5},"environments":{"paper":{"environment":"us","n":5,"only":"paper","environments":{"us":{"n":7,"bool":True}}},"live":{"n":11}}}
calls=Counter()
class Traced(OfflineConfig):
    def call(self,n,*args):
        result=super().call(n,*args)
        calls[n]+=1
        return result


def observe():
    with TemporaryDirectory() as tmp:
        p=Path(tmp);(p/'sample.json').write_text(json.dumps(initial))
        c=Traced(p,offline=True)
        c.SetConfigurationFile('sample.json');c.Reset()
        assert c.ConfigFactory()==initial and c.Settings==initial
        yield 'env',c.GetEnvironment()
        for k in ['n','bool','float','wrong','missing','only','environment','nest.x']:
            yield 'get:'+k,c.Get(k,'fallback')
            token=c.GetToken(k)
            yield 'token:'+k,token
            # Internal overloads are indirect native scope: public native token receipt
            # compared independently through all three bound retrieval overloads.
            current=cfg.select(initial,k)
            assert token==c.GetToken(initial,k)==c.GetToken(initial,k,MISSING if current is cfg._MISSING else current)
            for label,fn,default in [('int',c.GetInt,42),('bool',c.GetBool,False),('double',c.GetDouble,2.25)]:
                try:v=fn(k,default)
                except (ValueError,TypeError,OverflowError):v='ERR'
                yield label+':'+k,v
            yield 'try:'+k,list(c.TryGetValue[int](k,9));yield 'try-default:'+k,list(c.TryGetValue[int](k))
            yield 'value-string:'+k,c.GetValue[str](k,'NONE')
        for e in ['','paper','paper.us','live','absent']:
            yield 'flatten:'+e,c.Flatten(e);yield 'flatten-explicit:'+e,c.Flatten(initial,e)
        c.Set('paper.us.n',14);c.Set('bool',False);yield 'set',[c.GetInt('n'),c.GetBool('bool')]
        c.MergeCommandLineArgumentsWithConfiguration({'n':19,'arr':[2,3],'new':True})
        yield 'merge',[c.GetToken('arr'),c.GetInt('n'),c.GetBool('new')]
        (p/'dest').mkdir();c.Write('dest');yield 'write',json.loads((p/'dest/sample.json').read_text())
        c.SetConfigurationFile('absent.json');c.Reset();yield 'reset',c.GetInt('n')
        c.SetConfigurationFile('sample.json');c.Reset();(p/'sample.json').unlink()
        yield 'factory-default',c.Get('algorithm-type-name');yield 'factory-bool',c.GetBool('live-mode')


def compare():
    b=(PRIOR/'Config.cs.reference').read_bytes()
    assert hashlib.sha1(b'blob '+str(len(b)).encode()+b'\0'+b).hexdigest()==(PRIOR/'source_sha.txt').read_text().strip()
    expected=[(k,json.loads(v)) for k,v in (r.split('|',1) for r in (PRIOR/'golden.txt').read_text().splitlines())]
    obs=list(observe());assert obs==expected
    assert set(calls)==set(METHOD_IDS.values()),calls
    return dict(scope='All 20 previously staged config identities explicitly bound in contained offline runtime. Reproduced 81 saved pinned native configuration observations plus private-overload/default factory checks via observed values. Not original generated-body credit, not production integration, no new methods.',states=len(obs),mismatches=0,execution_allowed=False,prior_staged_scope=True,original_method_credit=False,host_integrated_calls=dict(calls),native_golden_sha256=hashlib.sha256((PRIOR/'golden.txt').read_bytes()).hexdigest())

if __name__=='__main__':print(json.dumps(compare(),sort_keys=True,separators=(',',':')))
