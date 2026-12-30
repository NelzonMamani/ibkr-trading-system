from inspect import getsource
from hashlib import sha256
from third_party.lean.structured import runtime as rt
def candidate_source(fn):
 s=getsource(fn);old='return data.ToSHA256()';assert fn.__name__=='cs_9b1fa8413aa3_1_Hash' and s.count(old)==1
 return s.replace(old,"return sha256(data.encode('utf-8')).hexdigest()")
def candidate(fn):
 ns={'rt':rt,'sha256':sha256};exec(candidate_source(fn),ns);return ns[fn.__name__]
