"""Isolated candidate functions; assert exact original generated source before replacement.
No production import/monkey patch. Verified only on controlled fixture.
"""
from inspect import getsource
from hashlib import sha256
from types import SimpleNamespace
from third_party.lean.structured import runtime as rt
def candidate_source(fn):
 s=getsource(fn)
 edits={
 'cs_7251df38d0d3_25_ReadBacktest':[
 ('for chart in result.Backtest.Charts:', 'for chart in (SimpleNamespace(Key=k,Value=v) for k,v in result.Backtest.Charts.items()):'),
 ('for updatedChart in updatedCharts:', 'for updatedChart in (SimpleNamespace(Key=k,Value=v) for k,v in updatedCharts.items()):'),
 ('if not chart.Value.Series.IsNullOrEmpty():','if chart.Value.Series is not None and len(chart.Value.Series)>0:')],
 'cs_7251df38d0d3_60_CreateSecureHash':[("return data.ToSHA256()","return sha256(data.encode('utf-8')).hexdigest()")],
 'cs_7251df38d0d3_63_EstimateOptimization': [('ctx.SerializerSettings)),','jsonSerializerSettings=ctx.SerializerSettings)),')],
 'cs_7251df38d0d3_64_CreateOptimization': [('ctx.SerializerSettings)),','jsonSerializerSettings=ctx.SerializerSettings)),')],
 }
 for old,new in edits[fn.__name__]:
  assert s.count(old)==1,(fn.__name__,old)
  s=s.replace(old,new)
 return s
def candidate(fn):
 s=candidate_source(fn)
 ns={'rt':rt,'sha256':sha256,'SimpleNamespace':SimpleNamespace};exec(s,ns)
 return ns[fn.__name__]
