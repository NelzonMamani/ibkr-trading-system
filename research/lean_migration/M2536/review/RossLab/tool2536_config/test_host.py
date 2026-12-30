"""Consumer-to-config integration and containment checks (synthetic)."""
from tempfile import TemporaryDirectory
from pathlib import Path
from types import SimpleNamespace as R
from concurrent.futures import ThreadPoolExecutor
import json,sys
from host import OfflineConfig,METHOD_IDS,ROOT
from third_party.lean.structured import algorithm_4, common_1,common_2,common_4,engine_0
CONSUMERS=(
(algorithm_4.cs_42e187b265b8_0_SeedLookbackPeriod,'seed-lookback-period',5,11),
(algorithm_4.cs_42e187b265b8_1_SeedRetryMinuteLookbackPeriod,'seed-retry-minute-lookback-period',1440,1200),
(algorithm_4.cs_42e187b265b8_2_SeedRetryHourLookbackPeriod,'seed-retry-hour-lookback-period',24,48),
(algorithm_4.cs_42e187b265b8_3_SeedRetryDailyLookbackPeriod,'seed-retry-daily-lookback-period',10,21),
(algorithm_4.cs_42e187b265b8_66__cellsWarningThreshold,'history-request-cells-warning-threshold',5000000,2500000),
(common_1.cs_11d8d005d2c2_4_DataUpdatePeriod,'downloader-data-update-period',7,2),
(common_2.cs_221adfcb6969_0_StoreSucceededDataRequests,'data-monitor-store-succeeded-requests',False,True),
(common_4.cs_4411fcf002e5_0_ReservedWordsPrefix,'reserved-words-prefix','@','_'),
(engine_0.cs_0020bba4e8a6_0_MaximumWarmupHistoryDaysLookBack,'maximum-warmup-history-days-look-back',5,9))

def rejected(exc,fn,*a):
    try:fn(*a)
    except exc:return
    raise AssertionError('expected rejection '+exc.__name__)

def audit():
    with TemporaryDirectory() as tmp:
        base=Path(tmp);root=base/'offline';root.mkdir();out=base/'outside.json';out.write_text('{"n":5}')
        rejected(PermissionError,OfflineConfig,root)
        c=OfflineConfig(root,offline=True);ctx=R(Config=c)
        c2=OfflineConfig(root,offline=True)
        for fn,key,default,value in CONSUMERS:
            assert fn(ctx)==default and fn(R(Config=c2))==default
            c.Set(key,value);assert fn(ctx)==value and fn(R(Config=c2))==default
        snap=c.Settings;snap['algorithm-type-name']='ignored'
        assert c.Get('algorithm-type-name')=='BasicTemplateAlgorithm'
        rejected(KeyError,c.call,'not_an_identity')
        rejected(PermissionError,c.SetConfigurationFile,'../outside.json')
        rejected(PermissionError,c.SetConfigurationFile,str(out))
        rejected(PermissionError,c.Write,'..')
        (root/'escape.json').symlink_to(out)
        rejected(PermissionError,c.SetConfigurationFile,'escape.json')
        (root/'escape_dir').symlink_to(base,target_is_directory=True)
        rejected(PermissionError,c.Write,'escape_dir')
        # No writes until explicitly initialized. The other instance has not
        # loaded from disk yet? Its consumer reads initialized its private state.
        c.Write();assert (root/'config.json').is_file()
        assert out.read_text()=='{"n":5}'
        independent=OfflineConfig(root,offline=True)
        for fn,key,default,value in CONSUMERS:assert fn(R(Config=independent))==value
        c2.Reset()
        for fn,key,default,value in CONSUMERS:assert fn(R(Config=c2))==value
        # Root-bound config CLI load/reset and merge, including array union.
        (root/'alternate.json').write_text('{"n":4,"arr":[1,2]}')
        c.MergeCommandLineArgumentsWithConfiguration({'config':'alternate.json','arr':[2,3],'extra':True})
        assert c.GetInt('n')==4 and c.GetToken('arr')==[1,2,3] and c.GetBool('extra')
        assert c.GetValue[int]('missing',5)==5
        assert c.TryGetValue[int]('missing')==(True,0)
        assert c.TryGetValue[int]('extra',5)==(False,5)
        # Serialize config state mutations and verify all distinct worker keys.
        def worker(i):
            c.Set('key'+str(i),i)
            return c.GetInt('key'+str(i))
        with ThreadPoolExecutor(max_workers=8) as pool:
            assert list(pool.map(worker,range(256)))==list(range(256))
        for i in range(256):assert c.GetInt('key'+str(i))==i
        c.Write();x=json.loads((root/'alternate.json').read_text())
        assert all(x['key'+str(i)]==i for i in range(256)) and x['arr']==[1,2,3]
        return dict(execution_allowed=False,native_credit=False,generated_consumers=[fn.__name__ for fn,*_ in CONSUMERS],distinct_worker_keys=256,config_identities=len(METHOD_IDS),mismatches=0)
if __name__=='__main__':print(json.dumps(audit(),sort_keys=True,separators=(',',':')))
