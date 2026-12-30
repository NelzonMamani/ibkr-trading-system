"""Generate isolated repair candidates from exact generated source, no global edits."""
from pathlib import Path
import inspect,sys,hashlib,json
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parents[1]/'port'))
from third_party.lean.structured import common_3,common_4,common_8
F=[common_8.cs_870ebaccbdfa_11_SendPositions,common_4.cs_4f529739b573_6_SendPositions,
   common_4.cs_4ce46b5674fa_7_SendPositions,common_3.cs_3dc56c40e479_5_Stamp]
def replace(s,a,b):
    assert s.count(a)==1,(a,s)
    return s.replace(a,b)
def wrap_tail(s,start):
    lines=s.splitlines()
    n=next(i for i,x in enumerate(lines) if x.startswith(start))
    indent=len(lines[n])-len(lines[n].lstrip())
    end=next((i for i in range(n+1,len(lines)) if lines[i].strip() and len(lines[i])-len(lines[i].lstrip())<indent),len(lines))
    return '\n'.join(lines[:n]+[' '*indent+'with ExitStack() as lifetime:']+['    '+x if x else x for x in lines[n:end]]+lines[end:])+'\n'
def put_using(s,var):
    lines=s.splitlines();hits=[i for i,x in enumerate(lines) if x.lstrip().startswith(var+' = ')]
    assert len(hits)==1,var
    i=hits[0];prefix,rhs=lines[i].split(' = ',1)
    lines[i]=prefix+' = lifetime.enter_context('+rhs+')'
    return '\n'.join(lines)+'\n'
def candidates():
    a,b,c,d=map(inspect.getsource,F)
    a=wrap_tail(a,'        response =')
    a=put_using(a,'response')
    b=wrap_tail(b,'        file =')
    for var in ('file','model','submissionName','comment','httpMessage','response'):
        b=put_using(b,var)
    c=wrap_tail(c,'        query =')
    for var in ('query','authRequest','writer','putRequest','submissionQuery','submissionVariables','submissionRequest'):
        c=put_using(c,var)
    d=replace(d,'ctx._storeStampedFile.ToString()','str(ctx._storeStampedFile)')
    d=replace(d,'ctx._idempotent.ToString()','str(ctx._idempotent)')
    d=wrap_tail(d,'            request =')
    for var in ('request','response'):d=put_using(d,var)
    return [a,b,c,d]
def render():
    return ('"""M2536 isolated source-contract signal lifetime repairs. No live transport is provided.\n'
            'Native differential is pending for these exact methods; do not activate.\n'
            'Numerai response ownership intentionally follows native source (not declared using).\n"""\n'
            'from contextlib import ExitStack\nfrom third_party.lean.structured import runtime as rt\n\n'
            +'\n'.join(candidates()))
if __name__=='__main__':print(render(),end='')
